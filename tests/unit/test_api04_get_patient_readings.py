"""Acceptance tests for API-04: GET /patients/{patient_id}/readings.

Derived from docs/api.md ("GET /patients/{patient_id}/readings"),
docs/table-design.md (`readings`) and docs/architecture.md section 8 (API-04).
DynamoDB is mocked with moto; no real AWS calls. All data here is synthetic.
"""
import importlib
import json
import sys
from decimal import Decimal
from pathlib import Path

import boto3
import pytest
import yaml
from moto import mock_aws

REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATE_PATH = REPO_ROOT / "infra" / "template.yaml"
SRC_PATH = REPO_ROOT / "src"

TABLE_NAME = "example-readings"
ROUTE = "GET /patients/{patient_id}/readings"
WIRE_FIELDS = {
    "reading_id",
    "patient_id",
    "device_id",
    "timestamp",
    "heart_rate",
    "spo2",
    "temperature_c",
    "systolic_bp",
    "diastolic_bp",
}
SERVER_ERROR = {"error": {"code": "INTERNAL_ERROR", "message": "unexpected failure"}}


def _stamp(second):
    """Synthetic timestamp `second` seconds after 14:00:00 on a fixed day."""
    minutes, secs = divmod(second, 60)
    hours, mins = divmod(minutes, 60)
    return f"2026-11-17T{14 + hours:02d}:{mins:02d}:{secs:02d}Z"


def _reading(patient_id, second):
    return {
        "patient_id": patient_id,
        "reading_time": _stamp(second),
        "reading_id": f"r-{second:032x}",
        "device_id": f"DEV-{patient_id}-01",
        "heart_rate": Decimal("72"),
        "spo2": Decimal("98"),
        "temperature_c": Decimal("36.7"),
        "systolic_bp": Decimal("118"),
        "diastolic_bp": Decimal("76"),
        "expires_at": Decimal("1795530123"),
    }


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
    monkeypatch.setenv("READINGS_TABLE", TABLE_NAME)
    monkeypatch.setenv("PATIENTS_TABLE", "example-patients")
    with mock_aws():
        yield boto3.resource("dynamodb", region_name="us-east-1")


@pytest.fixture
def table(aws):
    created = aws.create_table(
        TableName=TABLE_NAME,
        KeySchema=[
            {"AttributeName": "patient_id", "KeyType": "HASH"},
            {"AttributeName": "reading_time", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "patient_id", "AttributeType": "S"},
            {"AttributeName": "reading_time", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )
    created.wait_until_exists()
    return created


@pytest.fixture
def handler(api_import):
    return api_import("api.handler")


def _seed(table, patient_id, seconds):
    for second in seconds:
        table.put_item(Item=_reading(patient_id, second))


def _event(patient_id="P001", query=None, route_key=ROUTE):
    event = {
        "version": "2.0",
        "routeKey": route_key,
        "pathParameters": {"patient_id": patient_id},
        "requestContext": {"requestId": "gateway-request-1"},
    }
    if query is not None:
        event["queryStringParameters"] = query
    return event


def _call(handler, **kwargs):
    response = handler.lambda_handler(_event(**kwargs), None)
    return response["statusCode"], json.loads(response["body"]), response


def _times(body):
    return [item["timestamp"] for item in body]


def _bad_param(handler, query):
    status, body, _ = _call(handler, query=query)
    assert status == 400, query
    assert body["error"]["code"] == "INVALID_QUERY_PARAM", query
    assert set(body) == {"error"}
    assert set(body["error"]) == {"code", "message"}
    return body


# Success shape


def test_returns_nine_fields_newest_first(handler, table):
    _seed(table, "P001", [3, 1, 2])
    status, body, response = _call(handler)
    assert status == 200
    assert response["headers"]["Content-Type"] == "application/json"
    assert _times(body) == [_stamp(3), _stamp(2), _stamp(1)]
    for item in body:
        assert set(item) == WIRE_FIELDS
        assert item["patient_id"] == "P001"
        assert item["device_id"] == "DEV-P001-01"
        assert item["reading_id"].startswith("r-")
        assert item["timestamp"].endswith("Z")


def test_value_types_on_the_wire(handler, table):
    _seed(table, "P001", [1])
    _, body, response = _call(handler)
    item = body[0]
    for field in ("heart_rate", "spo2", "systolic_bp", "diastolic_bp"):
        assert type(item[field]) is int
    assert item["temperature_c"] == 36.7
    assert isinstance(item["temperature_c"], float)
    assert "expires_at" not in item and "reading_time" not in item
    assert "36.7" in response["body"]


def test_only_the_requested_patient_is_returned(handler, table):
    _seed(table, "P001", [1, 2])
    _seed(table, "P002", [3, 4, 5])
    _, body, _ = _call(handler, patient_id="P002")
    assert {item["patient_id"] for item in body} == {"P002"}
    assert len(body) == 3


def test_patient_without_history_returns_empty_array(handler, table):
    _seed(table, "P001", [1])
    status, body, _ = _call(handler, patient_id="P003")
    assert status == 200
    assert body == []


# limit


def test_limit_defaults_to_100(handler, table):
    _seed(table, "P001", range(130))
    _, body, _ = _call(handler)
    assert len(body) == 100
    assert body[0]["timestamp"] == _stamp(129)
    assert body[-1]["timestamp"] == _stamp(30)


def test_limit_keeps_the_newest_readings(handler, table):
    _seed(table, "P001", range(10))
    _, body, _ = _call(handler, query={"limit": "3"})
    assert _times(body) == [_stamp(9), _stamp(8), _stamp(7)]


def test_limit_boundaries_are_accepted(handler, table):
    _seed(table, "P001", range(5))
    _, body, _ = _call(handler, query={"limit": "1"})
    assert _times(body) == [_stamp(4)]
    status, body, _ = _call(handler, query={"limit": "500"})
    assert status == 200
    assert len(body) == 5


def test_limit_500_returns_500_when_available(handler, table):
    _seed(table, "P001", range(520))
    _, body, _ = _call(handler, query={"limit": "500"})
    assert len(body) == 500
    assert body[0]["timestamp"] == _stamp(519)


@pytest.mark.parametrize(
    "value",
    ["0", "-1", "501", "1000", "abc", "", "1.5", "5 ", " 5", "+5", "1,2", "9" * 400],
)
def test_invalid_limit_is_400(handler, table, value):
    body = _bad_param(handler, {"limit": value})
    assert "limit" in body["error"]["message"]


def test_limit_message_matches_contract(handler, table):
    body = _bad_param(handler, {"limit": "501"})
    assert body["error"]["message"] == "limit must be between 1 and 500"


# start / end


def test_start_is_inclusive(handler, table):
    _seed(table, "P001", range(1, 6))
    _, body, _ = _call(handler, query={"start": _stamp(3)})
    assert _times(body) == [_stamp(5), _stamp(4), _stamp(3)]


def test_end_is_inclusive(handler, table):
    _seed(table, "P001", range(1, 6))
    _, body, _ = _call(handler, query={"end": _stamp(3)})
    assert _times(body) == [_stamp(3), _stamp(2), _stamp(1)]


def test_start_and_end_together(handler, table):
    _seed(table, "P001", range(1, 8))
    _, body, _ = _call(handler, query={"start": _stamp(3), "end": _stamp(5)})
    assert _times(body) == [_stamp(5), _stamp(4), _stamp(3)]


def test_equal_start_and_end_returns_that_reading(handler, table):
    _seed(table, "P001", range(1, 6))
    _, body, _ = _call(handler, query={"start": _stamp(3), "end": _stamp(3)})
    assert _times(body) == [_stamp(3)]


def test_range_with_no_readings_is_empty(handler, table):
    _seed(table, "P001", [1, 2])
    status, body, _ = _call(
        handler, query={"start": _stamp(30), "end": _stamp(40)}
    )
    assert status == 200 and body == []


def test_limit_applies_within_the_range(handler, table):
    _seed(table, "P001", range(1, 11))
    _, body, _ = _call(
        handler, query={"start": _stamp(2), "end": _stamp(8), "limit": "2"}
    )
    assert _times(body) == [_stamp(8), _stamp(7)]


def test_range_does_not_cross_patients(handler, table):
    _seed(table, "P001", [1, 2, 3])
    _seed(table, "P002", [2, 3, 4])
    _, body, _ = _call(
        handler, patient_id="P002", query={"start": _stamp(1), "end": _stamp(9)}
    )
    assert {item["patient_id"] for item in body} == {"P002"}
    assert len(body) == 3


@pytest.mark.parametrize("name", ["start", "end"])
@pytest.mark.parametrize(
    "value",
    [
        "",
        "yesterday",
        "2026-11-17",
        "2026-11-17T14:00:00",
        "2026-11-17T14:00:00+00:00",
        "2026-11-17T14:00:00.000Z",
        "2026-11-17 14:00:00Z",
        "2026-11-17t14:00:00z",
        "2026-13-17T14:00:00Z",
        "2026-02-30T14:00:00Z",
        "2026-11-17T25:00:00Z",
        "1794925323",
    ],
)
def test_invalid_start_or_end_is_400(handler, table, name, value):
    _bad_param(handler, {name: value})


def test_start_after_end_is_400(handler, table):
    _bad_param(handler, {"start": _stamp(9), "end": _stamp(3)})


# Unknown patient


@pytest.mark.parametrize("patient_id", ["P004", "p001", "P0", "", "X999", "P001 "])
def test_unknown_patient_is_404(handler, table, patient_id):
    status, body, _ = _call(handler, patient_id=patient_id)
    assert status == 404
    assert body == {"error": {"code": "NOT_FOUND", "message": "patient not found"}}


def test_missing_path_parameter_is_404(handler, table):
    event = _event()
    event.pop("pathParameters")
    response = handler.lambda_handler(event, None)
    assert response["statusCode"] == 404


def test_unknown_patient_is_checked_before_query_params(handler, table):
    status, body, _ = _call(handler, patient_id="P004", query={"limit": "0"})
    assert status == 404


# Access pattern


def test_route_queries_the_readings_table_and_never_scans(
    handler, table, monkeypatch
):
    _seed(table, "P001", range(5))
    seen = []

    class _Table:
        def query(self, **kwargs):
            seen.append(kwargs)
            return table.query(**kwargs)

        def scan(self, **kwargs):
            raise AssertionError("Scan is not allowed on the readings route")

    class _Resource:
        def Table(self, name):
            assert name == TABLE_NAME
            return _Table()

    monkeypatch.setattr(handler, "_dynamodb_resource", _Resource())
    status, body, _ = _call(handler, query={"limit": "2"})
    assert status == 200 and len(body) == 2
    assert seen
    assert all(call.get("ScanIndexForward") is False for call in seen)
    assert all(call.get("Limit") == 2 for call in seen)


# Failures


def test_dynamodb_failure_is_500_with_safe_message(handler, aws):
    # No table created: the Query fails.
    status, body, response = _call(handler)
    assert status == 500
    assert body == SERVER_ERROR
    assert TABLE_NAME not in response["body"]
    assert "arn:" not in response["body"]


def test_malformed_stored_item_is_500(handler, table):
    item = _reading("P001", 1)
    item["heart_rate"] = Decimal("72.5")
    table.put_item(Item=item)
    status, body, _ = _call(handler)
    assert status == 500
    assert body == SERVER_ERROR


def test_stored_timestamp_without_z_is_500(handler, table):
    item = _reading("P001", 1)
    item["reading_time"] = "2026-11-17T14:00:01+00:00"
    table.put_item(Item=item)
    status, body, _ = _call(handler)
    assert status == 500
    assert body == SERVER_ERROR


@pytest.mark.parametrize("value", ["0001", "0500", "000000000000000003"])
def test_zero_padded_limit_in_range_is_accepted(handler, table, value):
    _seed(table, "P001", range(5))
    status, body, _ = _call(handler, query={"limit": value})
    assert status == 200


def test_missing_stored_attribute_is_500(handler, table):
    item = _reading("P001", 1)
    del item["spo2"]
    table.put_item(Item=item)
    status, body, _ = _call(handler)
    assert status == 500
    assert body == SERVER_ERROR


# Logging


def _log_record(captured):
    lines = [line for line in captured.out.splitlines() if line.strip()]
    assert len(lines) == 1
    return json.loads(lines[0])


def test_one_json_log_line_without_patient_or_vitals(handler, table, capsys):
    _seed(table, "P001", [1, 2])
    capsys.readouterr()
    _call(handler, query={"limit": "1"})
    captured = capsys.readouterr()
    record = _log_record(captured)
    assert record["request_id"] == "gateway-request-1"
    assert record["route"] == ROUTE
    assert record["status_code"] == 200
    assert isinstance(record["duration_ms"], int)
    assert "P001" not in captured.out
    assert "heart_rate" not in captured.out
    assert "r-0000" not in captured.out


@pytest.mark.parametrize(
    "kwargs,expected",
    [
        ({"query": {"limit": "0"}}, 400),
        ({"patient_id": "P004"}, 404),
    ],
)
def test_early_returns_are_logged_with_their_status(
    handler, table, capsys, kwargs, expected
):
    capsys.readouterr()
    _call(handler, **kwargs)
    captured = capsys.readouterr()
    record = _log_record(captured)
    assert record["status_code"] == expected
    assert record["route"] == ROUTE
    assert "P004" not in captured.out


# GET /patients is unchanged by this route being added


def test_unknown_route_still_returns_500(handler, table):
    response = handler.lambda_handler(_event(route_key="GET /patients/P001"), None)
    assert response["statusCode"] == 500


# Template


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


def _resource(logical_id):
    template = yaml.load(
        TEMPLATE_PATH.read_text(encoding="utf-8"), Loader=_CfnTagLoader
    )
    assert logical_id in template["Resources"], f"{logical_id} is missing"
    return template["Resources"][logical_id]


def _as_list(value):
    return value if isinstance(value, list) else [value]


def test_readings_route_is_bound_to_the_http_api():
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
    assert (
        "HttpApi",
        {"Ref": "HttpApi"},
        "GET",
        "/patients/{patient_id}/readings",
    ) in routes


def test_api_function_receives_the_readings_table_name():
    variables = _resource("ApiFunction")["Properties"]["Environment"]["Variables"]
    assert variables["READINGS_TABLE"] == {"Ref": "ReadingsTable"}


def test_api_role_can_query_readings_and_nothing_wider():
    policies = _resource("ApiRole")["Properties"]["Policies"]
    statements = [s for p in policies for s in p["PolicyDocument"]["Statement"]]
    granted = [
        s
        for s in statements
        if {"Fn::GetAtt": "ReadingsTable.Arn"} in _as_list(s["Resource"])
    ]
    assert granted, "no statement covers the readings table"
    for statement in granted:
        assert statement["Effect"] == "Allow"
        assert _as_list(statement["Action"]) == ["dynamodb:Query"]
        assert _as_list(statement["Resource"]) == [
            {"Fn::GetAtt": "ReadingsTable.Arn"}
        ]


def test_readings_route_adds_no_authorizer_or_cors():
    properties = _resource("ApiFunction")["Properties"]
    event = properties["Events"]["GetPatientReadings"]
    assert "Auth" not in event["Properties"]
