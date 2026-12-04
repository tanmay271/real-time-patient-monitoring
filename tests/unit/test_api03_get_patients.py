"""Acceptance tests for API-03: GET /patients incl. derived connection state.

Derived from docs/architecture.md sections 2.3, 2.5, 3, 5, 8 (API-03) and 13,
docs/api.md ("connection_state", "GET /patients") and docs/table-design.md.
DynamoDB is mocked with moto; no real AWS calls. sam validate --lint and a real
deploy are run separately. All data here is synthetic.
"""
import ast
import importlib
import json
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import boto3
import pytest
import yaml
from moto import mock_aws

REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATE_PATH = REPO_ROOT / "infra" / "template.yaml"
README_PATH = REPO_ROOT / "infra" / "README.md"
SRC_PATH = REPO_ROOT / "src"
API_PATH = SRC_PATH / "api"

TABLE_NAME = "example-patients"
NOW = datetime(2026, 11, 17, 14, 22, 5, tzinfo=timezone.utc)

RESPONSE_FIELDS = {
    "patient_id",
    "device_id",
    "latest_reading_at",
    "heart_rate",
    "spo2",
    "temperature_c",
    "systolic_bp",
    "diastolic_bp",
    "status",
    "connection_state",
}
STORED_RESPONSE_FIELDS = sorted(RESPONSE_FIELDS - {"patient_id", "connection_state"})
INTEGER_FIELDS = ["heart_rate", "spo2", "systolic_bp", "diastolic_bp"]
SERVER_ERROR = {
    "error": {"code": "INTERNAL_ERROR", "message": "unexpected failure"}
}


def _stamp(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _item(patient_id, age_seconds=2, status="normal", now=NOW):
    return {
        "patient_id": patient_id,
        "device_id": f"DEV-{patient_id}-01",
        "latest_reading_at": _stamp(now - timedelta(seconds=age_seconds)),
        "latest_reading_id": "r-00112233445566778899aabbccddeeff",
        "heart_rate": Decimal("73"),
        "spo2": Decimal("96"),
        "temperature_c": Decimal("36.7"),
        "systolic_bp": Decimal("119"),
        "diastolic_bp": Decimal("77"),
        "status": status,
        "consecutive_abnormal": Decimal("0"),
        "consecutive_normal": Decimal("4"),
    }


def _three_items():
    return [
        _item("P003", age_seconds=45, status="critical"),
        _item("P001", age_seconds=2, status="normal"),
        _item("P002", age_seconds=20, status="warning"),
    ]


def _purge_api_modules():
    for name in [m for m in sys.modules if m == "api" or m.startswith("api.")]:
        sys.modules.pop(name, None)


@pytest.fixture
def api_import(monkeypatch):
    monkeypatch.syspath_prepend(str(SRC_PATH))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    _purge_api_modules()
    yield importlib.import_module
    _purge_api_modules()


@pytest.fixture
def aws(monkeypatch):
    for name in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("PATIENTS_TABLE", TABLE_NAME)
    with mock_aws():
        yield boto3.resource("dynamodb", region_name="us-east-1")


@pytest.fixture
def table(aws):
    created = aws.create_table(
        TableName=TABLE_NAME,
        KeySchema=[{"AttributeName": "patient_id", "KeyType": "HASH"}],
        AttributeDefinitions=[
            {"AttributeName": "patient_id", "AttributeType": "S"}
        ],
        BillingMode="PAY_PER_REQUEST",
    )
    created.wait_until_exists()
    return created


@pytest.fixture
def handler(api_import, monkeypatch):
    module = api_import("api.handler")
    monkeypatch.setattr(module, "_utc_now", lambda: NOW)
    return module


def _seed(table, items):
    for item in items:
        table.put_item(Item=item)


def _event(route_key="GET /patients"):
    return {
        "version": "2.0",
        "routeKey": route_key,
        "requestContext": {"requestId": "gateway-request-1"},
    }


def _context():
    return SimpleNamespace(aws_request_id="lambda-request-1")


def _invoke(handler, event=None):
    return handler.lambda_handler(event or _event(), _context())


def _body(response):
    return json.loads(response["body"])


# connection_state derivation (C2)


@pytest.mark.parametrize(
    "age_seconds, expected",
    [
        (0, "connected"),
        (14, "connected"),
        (14.999, "connected"),
        (15, "delayed"),
        (15.001, "delayed"),
        (29.999, "delayed"),
        (30, "delayed"),
        (30.001, "disconnected"),
        (31, "disconnected"),
        (86400 * 3, "disconnected"),
        (-5, "connected"),
        (-3600, "connected"),
    ],
)
def test_connection_state_thresholds(api_import, age_seconds, expected):
    module = api_import("api.connection_state")
    latest = "2026-11-17T14:00:00Z"
    now = datetime(2026, 11, 17, 14, 0, 0, tzinfo=timezone.utc) + timedelta(
        seconds=age_seconds
    )
    assert module.derive_connection_state(latest, now) == expected


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "not-a-time",
        "2026-11-17T14:00:00",
        "2026-11-17T14:00:00+00:00",
        "2026-11-17T14:00:00+05:00Z",
        "2026-13-17T14:00:00Z",
        "2026-11-17X14:00:00Z",
        "2026-11-17 14:00:00Z",
        "20261117T140000Z",
        "2026-11-17T14Z",
        "2026-11-17T14:00:00.500Z",
        None,
        1794925323,
    ],
)
def test_connection_state_rejects_non_utc_z_timestamps(api_import, bad):
    module = api_import("api.connection_state")
    with pytest.raises(ValueError):
        module.derive_connection_state(bad, NOW)


def test_state_is_derived_at_request_time(handler, table, monkeypatch):
    _seed(table, [_item(p, age_seconds=0) for p in ("P001", "P002", "P003")])
    for age, expected in ((1, "connected"), (20, "delayed"), (60, "disconnected")):
        moment = NOW + timedelta(seconds=age)
        monkeypatch.setattr(handler, "_utc_now", lambda moment=moment: moment)
        states = {p["connection_state"] for p in _body(_invoke(handler))}
        assert states == {expected}


def test_default_clock_is_timezone_aware_utc(api_import):
    module = api_import("api.handler")
    now = module._utc_now()
    assert now.utcoffset() == timedelta(0)
    assert abs((datetime.now(timezone.utc) - now).total_seconds()) < 5


def test_stored_connection_state_is_ignored(handler, table):
    items = _three_items()
    for item in items:
        item["connection_state"] = "stale-stored-value"
    _seed(table, items)
    states = [p["connection_state"] for p in _body(_invoke(handler))]
    assert states == ["connected", "delayed", "disconnected"]


def test_scan_is_strongly_consistent(handler, table, monkeypatch):
    _seed(table, _three_items())
    real = handler._patients_table()
    calls = []

    def scan(**kwargs):
        calls.append(kwargs)
        return real.scan(**kwargs)

    monkeypatch.setattr(handler, "_patients_table", lambda: SimpleNamespace(scan=scan))
    assert _invoke(handler)["statusCode"] == 200
    assert calls == [{"ConsistentRead": True}]


def test_request_does_not_write_to_the_table(handler, table):
    _seed(table, _three_items())
    before = sorted(table.scan()["Items"], key=lambda i: i["patient_id"])
    assert _invoke(handler)["statusCode"] == 200
    after = sorted(table.scan()["Items"], key=lambda i: i["patient_id"])
    assert after == before


# 200 response shape (C1, C3)


def test_returns_all_three_patients_in_order(handler, table):
    _seed(table, _three_items())
    response = _invoke(handler)
    assert response["statusCode"] == 200
    assert response["headers"]["Content-Type"] == "application/json"
    body = _body(response)
    assert isinstance(body, list)
    assert [p["patient_id"] for p in body] == ["P001", "P002", "P003"]
    assert [p["status"] for p in body] == ["normal", "warning", "critical"]
    assert [p["connection_state"] for p in body] == [
        "connected",
        "delayed",
        "disconnected",
    ]


def test_each_patient_has_exactly_the_contract_fields(handler, table):
    _seed(table, _three_items())
    for patient in _body(_invoke(handler)):
        assert set(patient) == RESPONSE_FIELDS


def test_values_and_json_types_match_the_stored_item(handler, table):
    _seed(table, _three_items())
    first = _body(_invoke(handler))[0]
    assert first == {
        "patient_id": "P001",
        "device_id": "DEV-P001-01",
        "latest_reading_at": "2026-11-17T14:22:03Z",
        "heart_rate": 73,
        "spo2": 96,
        "temperature_c": 36.7,
        "systolic_bp": 119,
        "diastolic_bp": 77,
        "status": "normal",
        "connection_state": "connected",
    }
    for field in INTEGER_FIELDS:
        assert type(first[field]) is int
    assert type(first["temperature_c"]) is float


def test_whole_temperature_stays_a_json_number_with_a_decimal_place(handler, table):
    items = _three_items()
    for item in items:
        item["temperature_c"] = Decimal("38")
    _seed(table, items)
    response = _invoke(handler)
    for patient in _body(response):
        assert type(patient["temperature_c"]) is float
        assert patient["temperature_c"] == 38.0


def test_items_outside_the_three_patients_are_not_returned(handler, table):
    _seed(table, _three_items() + [_item("P999")])
    body = _body(_invoke(handler))
    assert [p["patient_id"] for p in body] == ["P001", "P002", "P003"]


# Error envelope (C5)


def _assert_server_error(response):
    assert response["statusCode"] == 500
    assert response["headers"]["Content-Type"] == "application/json"
    assert _body(response) == SERVER_ERROR
    assert TABLE_NAME not in response["body"]


def test_empty_table_is_a_server_error_not_a_partial_list(handler, table):
    _assert_server_error(_invoke(handler))


@pytest.mark.parametrize("missing", ["P001", "P002", "P003"])
def test_missing_patient_item_is_a_server_error(handler, table, missing):
    _seed(table, [i for i in _three_items() if i["patient_id"] != missing])
    _assert_server_error(_invoke(handler))


@pytest.mark.parametrize("field", STORED_RESPONSE_FIELDS)
def test_missing_attribute_is_a_server_error(handler, table, field):
    items = _three_items()
    del items[0][field]
    _seed(table, items)
    _assert_server_error(_invoke(handler))


@pytest.mark.parametrize(
    "field, value",
    [(f, Decimal("96.5")) for f in INTEGER_FIELDS]
    + [(f, "96") for f in INTEGER_FIELDS + ["temperature_c"]]
    + [(f, True) for f in INTEGER_FIELDS + ["temperature_c"]]
    + [
        ("temperature_c", None),
        ("device_id", Decimal("1")),
        ("device_id", None),
        ("status", "unknown"),
        ("status", None),
        ("latest_reading_at", "2026-11-17T14:22:03"),
        ("latest_reading_at", Decimal("1794925323")),
    ],
)
def test_bad_attribute_is_a_server_error(handler, table, field, value):
    items = _three_items()
    items[0][field] = value
    _seed(table, items)
    _assert_server_error(_invoke(handler))


def test_scan_failure_is_a_server_error(handler, aws):
    # No table exists, so DynamoDB rejects the Scan.
    _assert_server_error(_invoke(handler))


def test_missing_table_variable_is_a_server_error(handler, table, monkeypatch):
    monkeypatch.delenv("PATIENTS_TABLE")
    _assert_server_error(_invoke(handler))


@pytest.mark.parametrize(
    "event",
    [
        {"routeKey": "GET /readings"},
        {"routeKey": "POST /patients"},
        {},
    ],
)
def test_unknown_route_is_a_server_error(handler, table, event):
    _seed(table, _three_items())
    _assert_server_error(handler.lambda_handler(event, _context()))


# Logging (C6)


def _log_record(captured):
    assert captured.err == ""
    lines = captured.out.strip().splitlines()
    assert len(lines) == 1, captured.out
    return json.loads(lines[0])


def _assert_no_patient_data(text):
    for fragment in ("P001", "P002", "P003", "DEV-", "36.7", "heart_rate", "spo2"):
        assert fragment not in text


def test_success_logs_one_json_line(handler, table, capsys, caplog):
    _seed(table, _three_items())
    capsys.readouterr()
    _invoke(handler)
    captured = capsys.readouterr()
    record = _log_record(captured)
    assert set(record) == {"request_id", "route", "status_code", "duration_ms"}
    assert record["request_id"] == "lambda-request-1"
    assert record["route"] == "GET /patients"
    assert record["status_code"] == 200
    assert type(record["duration_ms"]) is int and record["duration_ms"] >= 0
    _assert_no_patient_data(captured.out)
    assert not [r for r in caplog.records if r.name.startswith("api")]


def test_failure_logs_one_json_line_with_error_type_only(handler, table, capsys):
    items = _three_items()
    items[0]["latest_reading_at"] = "P001 73 not-a-time"
    _seed(table, items)
    capsys.readouterr()
    _invoke(handler)
    captured = capsys.readouterr()
    record = _log_record(captured)
    assert set(record) == {
        "request_id",
        "route",
        "status_code",
        "duration_ms",
        "error_type",
    }
    assert record["status_code"] == 500
    assert record["error_type"] == "ValueError"
    assert "not-a-time" not in captured.out
    _assert_no_patient_data(captured.out)


def test_log_falls_back_to_gateway_request_id_and_hides_unknown_route(
    handler, table, capsys
):
    handler.lambda_handler(_event("GET /patients/P001"), None)
    record = _log_record(capsys.readouterr())
    assert record["request_id"] == "gateway-request-1"
    assert record["route"] == "unknown"


# Access pattern and source rules (C4, C7)


def test_api_source_reads_only_the_patients_table():
    sources = list(API_PATH.rglob("*.py"))
    assert sources, "no Python source under src/api/"
    for path in sources:
        text = path.read_text(encoding="utf-8")
        assert "patient-monitoring-" not in text
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Attribute):
                assert node.attr not in {
                    "put_item",
                    "delete_item",
                    "batch_writer",
                    "create_table",
                }


def test_api_package_exists():
    assert (API_PATH / "__init__.py").is_file()
    assert (API_PATH / "handler.py").is_file()
    assert (API_PATH / "connection_state.py").is_file()


# Template (C4, C7, C8)


class _CfnTagLoader(yaml.SafeLoader):
    pass


def _construct_cfn_tag(loader, tag_suffix, node):
    key = "Ref" if tag_suffix == "Ref" else f"Fn::{tag_suffix}"
    if isinstance(node, yaml.ScalarNode):
        return {key: loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {key: loader.construct_sequence(node, deep=True)}
    return {key: loader.construct_mapping(node, deep=True)}


_CfnTagLoader.add_multi_constructor("!", _construct_cfn_tag)


def _template():
    text = TEMPLATE_PATH.read_text(encoding="utf-8")
    return yaml.load(text, Loader=_CfnTagLoader)


def _resource(logical_id):
    resources = _template()["Resources"]
    assert logical_id in resources, f"{logical_id} resource is missing"
    return resources[logical_id]


def _as_list(value):
    return value if isinstance(value, list) else [value]


def test_http_api_is_named_from_env():
    api = _resource("HttpApi")
    assert api["Type"] == "AWS::Serverless::HttpApi"
    assert api["Properties"]["Name"] == {
        "Fn::Sub": "patient-monitoring-${Env}-http-api"
    }
    assert "StageName" not in api["Properties"]


def test_http_api_auth_and_cors_are_owned_by_their_tasks():
    # Originally asserted this task added neither block. Both have since landed:
    # AUT-04 added Auth (the IAM authorizer switch for POST /readings, with
    # AUT-03 to add the JWT authorizer to the same block) and API-07 added
    # CorsConfiguration. Neither absence assertion can hold any more, so this
    # asserts both blocks are present instead; each task's own tests own the
    # detail, and this one fails if either block is dropped from the template.
    properties = _resource("HttpApi")["Properties"]
    assert properties.get("Auth")
    assert properties.get("CorsConfiguration")


def test_api_function_wiring():
    function = _resource("ApiFunction")
    assert function["Type"] == "AWS::Serverless::Function"
    properties = function["Properties"]
    assert properties["FunctionName"] == {
        "Fn::Sub": "patient-monitoring-${Env}-api"
    }
    assert properties["CodeUri"] == "../src/"
    assert properties["Handler"] == "api.handler.lambda_handler"
    assert properties["Role"] == {"Fn::GetAtt": "ApiRole.Arn"}
    assert "Policies" not in properties
    for key in ("Runtime", "Timeout", "MemorySize", "ProvisionedConcurrencyConfig"):
        assert key not in properties
    assert properties["Environment"]["Variables"]["PATIENTS_TABLE"] == {
        "Ref": "PatientsTable"
    }


def test_get_patients_route_is_bound_to_the_http_api():
    events = _resource("ApiFunction")["Properties"]["Events"]
    routes = [
        (
            e["Type"],
            e["Properties"]["ApiId"],
            e["Properties"]["Method"].upper(),
            e["Properties"]["Path"],
        )
        for e in events.values()
    ]
    assert ("HttpApi", {"Ref": "HttpApi"}, "GET", "/patients") in routes


def test_api_role_can_only_scan_the_patients_table():
    role = _resource("ApiRole")
    assert role["Type"] == "AWS::IAM::Role"
    properties = role["Properties"]
    assert "RoleName" not in properties
    trust = properties["AssumeRolePolicyDocument"]["Statement"]
    assert len(trust) == 1
    assert trust[0]["Principal"] == {"Service": "lambda.amazonaws.com"}
    assert _as_list(trust[0]["Action"]) == ["sts:AssumeRole"]
    assert properties["ManagedPolicyArns"] == [
        {
            "Fn::Sub": (
                "arn:${AWS::Partition}:iam::aws:policy/service-role/"
                "AWSLambdaBasicExecutionRole"
            )
        }
    ]
    policies = properties["Policies"]
    assert policies[0]["PolicyName"] == {
        "Fn::Sub": "patient-monitoring-${Env}-api-tables"
    }
    statements = policies[0]["PolicyDocument"]["Statement"]
    scans = [s for s in statements if "dynamodb:Scan" in _as_list(s["Action"])]
    assert len(scans) == 1
    assert scans[0]["Effect"] == "Allow"
    assert _as_list(scans[0]["Action"]) == ["dynamodb:Scan"]
    assert _as_list(scans[0]["Resource"]) == [
        {"Fn::GetAtt": "PatientsTable.Arn"}
    ]


def test_base_url_is_a_stack_output_built_from_references():
    output = _template()["Outputs"]["ApiBaseUrl"]
    value = output["Value"]["Fn::Sub"]
    assert value == "https://${HttpApi}.execute-api.${AWS::Region}.${AWS::URLSuffix}"


def test_no_new_tables():
    tables = [
        r
        for r in _template()["Resources"].values()
        if r["Type"] == "AWS::DynamoDB::Table"
    ]
    assert len(tables) == 3


def test_readme_documents_the_api_function():
    text = README_PATH.read_text(encoding="utf-8")
    for fragment in ("API-03", "GET /patients", "ApiBaseUrl", "AUT-03"):
        assert fragment in text
