"""Acceptance tests for API-05: GET /alerts with status filter via GSI2.

Derived from docs/api.md ("GET /alerts"), docs/table-design.md (alerts, GSI2)
and docs/architecture.md section 8. DynamoDB is mocked with moto; no real AWS
calls. sam validate --lint and a real deploy are run separately. All data here
is synthetic.
"""

import importlib
import json
import sys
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

TABLE_NAME = "example-alerts"
STATUSES = ("active", "acknowledged", "resolved")
RESPONSE_FIELDS = {
    "alert_id",
    "patient_id",
    "rule",
    "severity",
    "status",
    "created_at",
    "acknowledged_by",
    "acknowledged_at",
    "resolved_at",
}
SERVER_ERROR = {"error": {"code": "INTERNAL_ERROR", "message": "unexpected failure"}}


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
    monkeypatch.setenv("ALERTS_TABLE", TABLE_NAME)
    with mock_aws():
        yield boto3.resource("dynamodb", region_name="us-east-1")


@pytest.fixture
def table(aws):
    created = aws.create_table(
        TableName=TABLE_NAME,
        KeySchema=[{"AttributeName": "alert_id", "KeyType": "HASH"}],
        AttributeDefinitions=[
            {"AttributeName": "alert_id", "AttributeType": "S"},
            {"AttributeName": "patient_rule", "AttributeType": "S"},
            {"AttributeName": "status", "AttributeType": "S"},
            {"AttributeName": "created_at", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI1",
                "KeySchema": [
                    {"AttributeName": "patient_rule", "KeyType": "HASH"},
                    {"AttributeName": "status", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
            {
                "IndexName": "GSI2",
                "KeySchema": [
                    {"AttributeName": "status", "KeyType": "HASH"},
                    {"AttributeName": "created_at", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
        ],
        BillingMode="PAY_PER_REQUEST",
    )
    created.wait_until_exists()
    return created


@pytest.fixture
def handler(api_import):
    return api_import("api.handler")


def _stamp(index):
    # index 0..3599 -> 2026-11-17T14:MM:SSZ, strictly increasing
    return f"2026-11-17T{14 + index // 3600:02d}:{index % 3600 // 60:02d}:{index % 60:02d}Z"


def _alert(n, status="active", created=None, **overrides):
    item = {
        "alert_id": f"a-{n:032x}",
        "patient_id": "P001",
        "rule": "low_spo2",
        "severity": "warning",
        "status": status,
        "patient_rule": "P001#low_spo2",
        "created_at": created or _stamp(n),
        "acknowledged_by": None,
        "acknowledged_at": None,
        "resolved_at": None,
    }
    item.update(overrides)
    return item


def _seed(table, items):
    with table.batch_writer() as batch:
        for item in items:
            batch.put_item(Item=item)


def _event(query=None, route_key="GET /alerts"):
    event = {
        "version": "2.0",
        "routeKey": route_key,
        "requestContext": {"requestId": "gateway-request-1"},
    }
    if query is not None:
        event["queryStringParameters"] = query
    return event


def _context():
    return SimpleNamespace(aws_request_id="lambda-request-1")


def _invoke(handler, query=None):
    return handler.lambda_handler(_event(query), _context())


def _body(response):
    return json.loads(response["body"])


def _ids(response):
    return [a["alert_id"] for a in _body(response)]


def _assert_invalid_query(response, message):
    assert response["statusCode"] == 400
    assert _body(response) == {
        "error": {"code": "INVALID_QUERY_PARAM", "message": message}
    }


def _assert_server_error(response):
    assert response["statusCode"] == 500
    assert _body(response) == SERVER_ERROR


class _SpyTable:
    """Delegates to the real table, records query kwargs, optionally caps page size."""

    def __init__(self, real, page_size=None):
        self._real = real
        self._page_size = page_size
        self.queries = []

    def query(self, **kwargs):
        self.queries.append(dict(kwargs))
        if self._page_size is not None:
            kwargs["Limit"] = min(kwargs.get("Limit", self._page_size), self._page_size)
        return self._real.query(**kwargs)

    def __getattr__(self, name):
        raise AssertionError(f"unexpected table call: {name}")


def _spy(handler, monkeypatch, table, page_size=None):
    spy = _SpyTable(table, page_size)
    monkeypatch.setattr(handler, "_alerts_table", lambda: spy)
    return spy


# Filtering and ordering (GSI2)


@pytest.mark.parametrize("status", STATUSES)
def test_status_filter_returns_only_that_status_newest_first(handler, table, status):
    items = []
    n = 0
    for s in STATUSES:
        for _ in range(3):
            n += 1
            items.append(_alert(n, s))
    _seed(table, items)
    response = _invoke(handler, {"status": status})
    assert response["statusCode"] == 200
    body = _body(response)
    assert len(body) == 3
    assert {a["status"] for a in body} == {status}
    stamps = [a["created_at"] for a in body]
    assert stamps == sorted(stamps, reverse=True)


def test_no_status_merges_all_statuses_newest_first(handler, table):
    items = [_alert(n, STATUSES[n % 3]) for n in range(1, 10)]
    _seed(table, items)
    body = _body(_invoke(handler))
    assert len(body) == 9
    assert [a["created_at"] for a in body] == sorted(
        (a["created_at"] for a in items), reverse=True
    )
    assert {a["status"] for a in body} == set(STATUSES)


def test_empty_query_string_object_means_no_status(handler, table):
    _seed(table, [_alert(1, "resolved")])
    assert len(_body(_invoke(handler, {}))) == 1


def test_unknown_query_params_are_ignored(handler, table):
    _seed(table, [_alert(1)])
    assert len(_body(_invoke(handler, {"status": "active", "other": "x"}))) == 1


def test_query_uses_gsi2_descending_and_never_scans(handler, table, monkeypatch):
    _seed(table, [_alert(1, "active"), _alert(2, "resolved")])
    spy = _spy(handler, monkeypatch, table)
    assert _invoke(handler, {"status": "active"})["statusCode"] == 200
    assert len(spy.queries) == 1
    call = spy.queries[0]
    assert call["IndexName"] == "GSI2"
    assert call["ScanIndexForward"] is False


def test_no_status_queries_each_status_once(handler, table, monkeypatch):
    _seed(table, [_alert(1, "active")])
    spy = _spy(handler, monkeypatch, table)
    assert _invoke(handler)["statusCode"] == 200
    assert len(spy.queries) == 3
    assert {q["IndexName"] for q in spy.queries} == {"GSI2"}


def test_status_is_not_used_as_a_bare_reserved_word(handler, table, monkeypatch):
    # A KeyConditionExpression string that uses `status` unaliased is rejected by DynamoDB.
    _seed(table, [_alert(1, "active")])
    assert _invoke(handler, {"status": "active"})["statusCode"] == 200


# limit


def test_default_limit_is_100(handler, table):
    _seed(table, [_alert(n) for n in range(1, 131)])
    assert len(_body(_invoke(handler, {"status": "active"}))) == 100


def test_default_limit_applies_across_all_statuses(handler, table):
    _seed(table, [_alert(n, STATUSES[n % 3]) for n in range(1, 301)])
    body = _body(_invoke(handler))
    assert len(body) == 100
    newest = sorted((_stamp(n) for n in range(1, 301)), reverse=True)[:100]
    assert [a["created_at"] for a in body] == newest


def test_explicit_limit_truncates_to_newest(handler, table):
    _seed(table, [_alert(n, STATUSES[n % 3]) for n in range(1, 21)])
    body = _body(_invoke(handler, {"limit": "5"}))
    assert [a["created_at"] for a in body] == [_stamp(n) for n in range(20, 15, -1)]


def test_limit_one_and_five_hundred_are_accepted(handler, table):
    _seed(table, [_alert(n, STATUSES[n % 3]) for n in range(1, 11)])
    assert len(_body(_invoke(handler, {"limit": "1"}))) == 1
    assert _invoke(handler, {"limit": "500"})["statusCode"] == 200


def test_limit_500_returns_up_to_500_newest(handler, table):
    _seed(table, [_alert(n, STATUSES[n % 3]) for n in range(1, 701)])
    body = _body(_invoke(handler, {"limit": "500"}))
    assert len(body) == 500
    assert body[0]["created_at"] == _stamp(700)


@pytest.mark.parametrize(
    "limit",
    ["0", "501", "-1", "abc", "1.5", "", " 5", "5 ", "+5", "1e2", "٣", "9" * 5000, "0" * 5000],
)
def test_bad_limit_is_rejected(handler, table, limit):
    _seed(table, [_alert(1)])
    _assert_invalid_query(
        _invoke(handler, {"limit": limit}), "limit must be between 1 and 500"
    )


@pytest.mark.parametrize("status", ["Active", "ACTIVE", "open", "", "active,resolved", "all"])
def test_bad_status_is_rejected(handler, table, status):
    _seed(table, [_alert(1)])
    _assert_invalid_query(
        _invoke(handler, {"status": status}),
        "status must be active, acknowledged, or resolved",
    )


def test_bad_status_is_rejected_even_with_valid_limit(handler, table):
    _assert_invalid_query(
        _invoke(handler, {"status": "nope", "limit": "5"}),
        "status must be active, acknowledged, or resolved",
    )


def test_invalid_query_does_not_touch_the_table(handler, table, monkeypatch):
    spy = _spy(handler, monkeypatch, table)
    _invoke(handler, {"limit": "0"})
    _invoke(handler, {"status": "nope"})
    assert spy.queries == []


# Pagination


def test_follows_last_evaluated_key(handler, table, monkeypatch):
    _seed(table, [_alert(n, "active") for n in range(1, 8)])
    spy = _spy(handler, monkeypatch, table, page_size=2)
    body = _body(_invoke(handler, {"status": "active", "limit": "5"}))
    assert [a["created_at"] for a in body] == [_stamp(n) for n in range(7, 2, -1)]
    assert len(spy.queries) >= 3
    assert any("ExclusiveStartKey" in q for q in spy.queries[1:])


def test_pagination_across_statuses_keeps_global_order(handler, table, monkeypatch):
    _seed(table, [_alert(n, STATUSES[n % 3]) for n in range(1, 31)])
    _spy(handler, monkeypatch, table, page_size=2)
    body = _body(_invoke(handler, {"limit": "12"}))
    assert [a["created_at"] for a in body] == [_stamp(n) for n in range(30, 18, -1)]


# Response shape


def test_each_alert_has_exactly_the_contract_fields(handler, table):
    _seed(table, [_alert(1)])
    body = _body(_invoke(handler))
    assert set(body[0]) == RESPONSE_FIELDS
    assert "patient_rule" not in body[0]


def test_values_match_the_stored_item(handler, table):
    stored = _alert(
        7,
        "resolved",
        patient_id="P003",
        rule="fever",
        severity="critical",
        acknowledged_by="operator@example.test",
        acknowledged_at="2026-11-17T14:20:30Z",
        resolved_at="2026-11-17T14:22:00Z",
    )
    _seed(table, [stored])
    (alert,) = _body(_invoke(handler, {"status": "resolved"}))
    assert alert == {k: v for k, v in stored.items() if k != "patient_rule"}


def test_nullable_fields_are_json_null(handler, table):
    _seed(table, [_alert(1)])
    (alert,) = _body(_invoke(handler))
    assert alert["acknowledged_by"] is None
    assert alert["acknowledged_at"] is None
    assert alert["resolved_at"] is None


def test_absent_nullable_attributes_render_as_null(handler, table):
    item = _alert(1)
    for name in ("acknowledged_by", "acknowledged_at", "resolved_at"):
        del item[name]
    _seed(table, [item])
    (alert,) = _body(_invoke(handler))
    assert set(alert) == RESPONSE_FIELDS
    assert alert["acknowledged_by"] is None


def test_empty_result_is_an_empty_array(handler, table):
    for query in (None, {"status": "acknowledged"}):
        response = _invoke(handler, query)
        assert response["statusCode"] == 200
        assert _body(response) == []


def test_response_is_json_with_content_type(handler, table):
    _seed(table, [_alert(1)])
    response = _invoke(handler)
    assert response["headers"]["Content-Type"] == "application/json"
    assert isinstance(response["body"], str)


def test_request_does_not_write_to_the_table(handler, table):
    _seed(table, [_alert(1)])
    before = table.scan()["Items"]
    _invoke(handler)
    assert table.scan()["Items"] == before


# Failures


@pytest.mark.parametrize("field", ["patient_id", "rule", "severity"])
def test_missing_required_attribute_is_a_server_error(handler, table, field):
    item = _alert(1)
    del item[field]
    _seed(table, [item])
    _assert_server_error(_invoke(handler))


@pytest.mark.parametrize(
    "field, value",
    [
        ("patient_id", 5),
        ("rule", ["low_spo2"]),
        ("severity", None),
        ("acknowledged_by", 7),
        ("acknowledged_at", 7),
        ("resolved_at", 7),
    ],
)
def test_wrong_attribute_type_is_a_server_error(handler, table, field, value):
    _seed(table, [_alert(1, **{field: value})])
    _assert_server_error(_invoke(handler))


def test_dynamodb_failure_is_a_server_error(handler, aws):
    # No table exists, so DynamoDB rejects the Query.
    _assert_server_error(_invoke(handler))


def test_missing_table_variable_is_a_server_error(handler, table, monkeypatch):
    monkeypatch.delenv("ALERTS_TABLE")
    _assert_server_error(_invoke(handler))


def test_error_message_hides_internals(handler, aws):
    text = _invoke(handler)["body"]
    assert TABLE_NAME not in text
    assert "arn:" not in text
    assert "Traceback" not in text


def test_patients_route_is_unaffected_by_missing_alerts_variable(
    handler, aws, monkeypatch
):
    monkeypatch.delenv("ALERTS_TABLE")
    monkeypatch.setenv("PATIENTS_TABLE", "example-patients")
    response = handler.lambda_handler(_event(route_key="GET /patients"), _context())
    # The patients table does not exist here, but the failure must not mention alerts.
    assert response["statusCode"] == 500
    assert _body(response) == SERVER_ERROR


# Logging


def _log_lines(captured):
    assert captured.err == ""
    lines = [line for line in captured.out.splitlines() if line.strip()]
    assert len(lines) == 1
    return json.loads(lines[0])


def test_success_logs_one_json_line(handler, table, capsys):
    _seed(table, [_alert(1, patient_id="P002")])
    _invoke(handler, {"status": "active"})
    out = capsys.readouterr()
    record = _log_lines(out)
    assert record["request_id"] == "lambda-request-1"
    assert record["route"] == "GET /alerts"
    assert record["status_code"] == 200
    assert isinstance(record["duration_ms"], int)
    assert "error_type" not in record
    for secret in ("P002", "low_spo2", "a-0000", "active"):
        assert secret not in out.out


def test_bad_query_logs_status_400_without_the_value(handler, table, capsys):
    _invoke(handler, {"status": "sentinel-value-xyz"})
    out = capsys.readouterr()
    record = _log_lines(out)
    assert record["status_code"] == 400
    assert "sentinel-value-xyz" not in out.out


def test_failure_logs_error_type_only(handler, aws, capsys):
    _invoke(handler)
    out = capsys.readouterr()
    record = _log_lines(out)
    assert record["status_code"] == 500
    assert record["route"] == "GET /alerts"
    assert isinstance(record["error_type"], str)
    assert TABLE_NAME not in out.out


# Source rules


def test_alerts_source_has_no_hardcoded_table_or_index_ownership():
    for path in API_PATH.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "patient-monitoring-" not in text
        assert "GSI1" not in text


# Template


class _CfnTagLoader(yaml.SafeLoader):
    pass


def _construct_cfn_tag(loader, tag_suffix, node):
    if isinstance(node, yaml.ScalarNode):
        value = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)
    name = "Ref" if tag_suffix == "Ref" else f"Fn::{tag_suffix}"
    return {name: value}


_CfnTagLoader.add_multi_constructor("!", _construct_cfn_tag)


def _template():
    return yaml.load(TEMPLATE_PATH.read_text(encoding="utf-8"), Loader=_CfnTagLoader)


def _resource(logical_id):
    return _template()["Resources"][logical_id]


def _as_list(value):
    return value if isinstance(value, list) else [value]


def test_get_alerts_route_is_bound_to_the_http_api():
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
    assert ("HttpApi", {"Ref": "HttpApi"}, "GET", "/alerts") in routes


def test_api_function_receives_the_alerts_table_name():
    variables = _resource("ApiFunction")["Properties"]["Environment"]["Variables"]
    assert variables["ALERTS_TABLE"] == {"Ref": "AlertsTable"}


def _statements():
    policies = _resource("ApiRole")["Properties"]["Policies"]
    out = []
    for policy in policies:
        out.extend(_as_list(policy["PolicyDocument"]["Statement"]))
    return out


def test_role_can_query_the_gsi2_index_of_alerts():
    expected = {"Fn::Sub": "${AlertsTable.Arn}/index/GSI2"}
    granting = [
        s
        for s in _statements()
        if expected in _as_list(s["Resource"])
    ]
    assert len(granting) == 1
    assert granting[0]["Effect"] == "Allow"
    assert _as_list(granting[0]["Action"]) == ["dynamodb:Query"]


def test_role_never_grants_scan_on_alerts():
    for statement in _statements():
        if "dynamodb:Scan" in _as_list(statement["Action"]):
            assert "AlertsTable" not in json.dumps(statement["Resource"])


def test_alert_moving_between_statuses_is_returned_once(handler, monkeypatch):
    moved = {"alert_id": "a-" + "1" * 32, "patient_id": "P001", "rule": "low_spo2",
             "severity": "warning", "created_at": "2026-11-17T14:00:01Z"}

    class _Fake:
        def query(self, **kwargs):
            status = kwargs["KeyConditionExpression"]._values[1]
            if status == "resolved":
                return {"Items": []}
            return {"Items": [dict(moved, status=status)]}

    monkeypatch.setattr(handler, "_alerts_table", lambda: _Fake())
    body = _body(_invoke(handler))
    assert [a["alert_id"] for a in body] == [moved["alert_id"]]


def test_no_new_indexes_or_tables_for_alerts():
    alerts = _resource("AlertsTable")["Properties"]
    assert [g["IndexName"] for g in alerts["GlobalSecondaryIndexes"]] == ["GSI1", "GSI2"]


def test_readme_documents_the_alerts_route():
    text = README_PATH.read_text(encoding="utf-8")
    for fragment in ("API-05", "GET /alerts", "GSI2", "AUT-03"):
        assert fragment in text
