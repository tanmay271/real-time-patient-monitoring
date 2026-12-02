"""Acceptance tests for API-06: PATCH /alerts/{alert_id} acknowledge and resolve.

Derived from docs/api.md ("PATCH /alerts/{alert_id}" and the error table),
docs/table-design.md (alerts) and docs/architecture.md sections 2.4 and 8.
DynamoDB is mocked with moto; no real AWS calls. All data is synthetic.
"""
import ast
import base64
import importlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import boto3
import pytest
import yaml
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError
from moto import mock_aws

REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATE_PATH = REPO_ROOT / "infra" / "template.yaml"
SRC_PATH = REPO_ROOT / "src"
API_PATH = SRC_PATH / "api"

TABLE_NAME = "example-alerts"
NOW = datetime(2026, 11, 17, 14, 23, 0, tzinfo=timezone.utc)
NOW_TEXT = "2026-11-17T14:23:00Z"
ALERT_ID = "a-5d21e9ab34cd56ef7890ab12cd34ef56"
OTHER_ID = "a-1234567890abcdef1234567890abcdef"
ROUTE = "PATCH /alerts/{alert_id}"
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
UNAUTHENTICATED = {
    "error": {"code": "UNAUTHENTICATED", "message": "authentication is required"}
}
NOT_FOUND = {"error": {"code": "NOT_FOUND", "message": "alert not found"}}
INVALID_ACTION = {
    "error": {
        "code": "INVALID_ACTION",
        "message": "action must be acknowledge or resolve",
    }
}


def _alert(alert_id=ALERT_ID, status="active", **overrides):
    item = {
        "alert_id": alert_id,
        "patient_id": "P002",
        "rule": "low_spo2",
        "severity": "critical",
        "status": status,
        "patient_rule": "P002#low_spo2",
        "created_at": "2026-11-17T14:22:10Z",
        "acknowledged_by": None,
        "acknowledged_at": None,
        "resolved_at": None,
    }
    item.update(overrides)
    return item


def _acknowledged(**overrides):
    return _alert(
        status="acknowledged",
        acknowledged_by="operator@example.test",
        acknowledged_at="2026-11-17T14:22:40Z",
        **overrides,
    )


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
    monkeypatch.setenv("PATIENTS_TABLE", "example-patients")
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
def handler(api_import, monkeypatch):
    module = api_import("api.handler")
    monkeypatch.setattr(module, "_utc_now", lambda: NOW)
    return module


def _event(
    action="acknowledge",
    alert_id=ALERT_ID,
    claims=None,
    body="default",
    route_key=ROUTE,
):
    if claims is None:
        claims = {"email": "operator@example.test", "sub": "sub-1"}
    if body == "default":
        body = json.dumps({"action": action})
    event = {
        "version": "2.0",
        "routeKey": route_key,
        "pathParameters": {"alert_id": alert_id},
        "requestContext": {
            "requestId": "gateway-request-1",
            "authorizer": {"jwt": {"claims": claims}},
        },
        "isBase64Encoded": False,
    }
    if body is not None:
        event["body"] = body
    return event


def _invoke(handler, event):
    return handler.lambda_handler(event, SimpleNamespace(aws_request_id="req-1"))


def _body(response):
    return json.loads(response["body"])


def _stored(table, alert_id=ALERT_ID):
    return table.get_item(Key={"alert_id": alert_id}, ConsistentRead=True)["Item"]


# Success paths


def test_acknowledge_active_alert(handler, table):
    table.put_item(Item=_alert())
    response = _invoke(handler, _event("acknowledge"))
    assert response["statusCode"] == 200
    assert response["headers"]["Content-Type"] == "application/json"
    assert _body(response) == {
        "alert_id": ALERT_ID,
        "patient_id": "P002",
        "rule": "low_spo2",
        "severity": "critical",
        "status": "acknowledged",
        "created_at": "2026-11-17T14:22:10Z",
        "acknowledged_by": "operator@example.test",
        "acknowledged_at": NOW_TEXT,
        "resolved_at": None,
    }
    stored = _stored(table)
    assert stored["status"] == "acknowledged"
    assert stored["acknowledged_by"] == "operator@example.test"
    assert stored["acknowledged_at"] == NOW_TEXT
    assert stored["patient_rule"] == "P002#low_spo2"


def test_resolve_acknowledged_alert_preserves_acknowledgement(handler, table):
    table.put_item(Item=_acknowledged())
    response = _invoke(handler, _event("resolve"))
    assert response["statusCode"] == 200
    assert _body(response) == {
        "alert_id": ALERT_ID,
        "patient_id": "P002",
        "rule": "low_spo2",
        "severity": "critical",
        "status": "resolved",
        "created_at": "2026-11-17T14:22:10Z",
        "acknowledged_by": "operator@example.test",
        "acknowledged_at": "2026-11-17T14:22:40Z",
        "resolved_at": NOW_TEXT,
    }
    stored = _stored(table)
    assert stored["status"] == "resolved"
    assert stored["resolved_at"] == NOW_TEXT


def test_response_has_exactly_the_nine_fields(handler, table):
    table.put_item(Item=_alert())
    body = _body(_invoke(handler, _event("acknowledge")))
    assert set(body) == RESPONSE_FIELDS
    assert "patient_rule" not in body


def test_full_lifecycle_keeps_the_row(handler, table):
    table.put_item(Item=_alert())
    assert _invoke(handler, _event("acknowledge"))["statusCode"] == 200
    assert _invoke(handler, _event("resolve"))["statusCode"] == 200
    assert _stored(table)["alert_id"] == ALERT_ID


def test_other_alerts_are_untouched(handler, table):
    table.put_item(Item=_alert())
    table.put_item(Item=_alert(alert_id=OTHER_ID))
    _invoke(handler, _event("acknowledge"))
    assert _stored(table, OTHER_ID)["status"] == "active"


def test_timestamps_use_utc_z_format(handler, table):
    table.put_item(Item=_alert())
    body = _body(_invoke(handler, _event("acknowledge")))
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", body["acknowledged_at"])


def test_status_change_moves_the_alert_between_gsi2_partitions(handler, table):
    table.put_item(Item=_alert())
    _invoke(handler, _event("acknowledge"))
    active = table.query(
        IndexName="GSI2", KeyConditionExpression=Key("status").eq("active")
    )["Items"]
    acked = table.query(
        IndexName="GSI2", KeyConditionExpression=Key("status").eq("acknowledged")
    )["Items"]
    assert active == []
    assert [i["alert_id"] for i in acked] == [ALERT_ID]


# Actor derivation


def test_actor_is_email_claim(handler, table):
    table.put_item(Item=_alert())
    event = _event(claims={"email": "nurse@example.test", "sub": "abc"})
    assert _body(_invoke(handler, event))["acknowledged_by"] == "nurse@example.test"


def test_actor_falls_back_to_sub_claim(handler, table):
    table.put_item(Item=_alert())
    event = _event(claims={"sub": "sub-claim-example-value"})
    assert (
        _body(_invoke(handler, event))["acknowledged_by"]
        == "sub-claim-example-value"
    )


def test_request_body_cannot_supply_the_actor(handler, table):
    table.put_item(Item=_alert())
    body = json.dumps(
        {"action": "acknowledge", "acknowledged_by": "someone@example.test"}
    )
    response = _invoke(handler, _event(body=body))
    assert response["statusCode"] == 400
    assert _body(response)["error"]["code"] == "INVALID_ACTION"
    assert _stored(table)["status"] == "active"


@pytest.mark.parametrize(
    "authorizer",
    [
        None,
        {},
        {"jwt": {}},
        {"jwt": {"claims": {}}},
        {"jwt": {"claims": {"email": ""}}},
        {"jwt": {"claims": {"email": 5}}},
    ],
)
def test_missing_identity_is_401_and_changes_nothing(handler, table, authorizer):
    table.put_item(Item=_alert())
    event = _event()
    if authorizer is None:
        del event["requestContext"]["authorizer"]
    else:
        event["requestContext"]["authorizer"] = authorizer
    response = _invoke(handler, event)
    assert response["statusCode"] == 401
    assert _body(response) == UNAUTHENTICATED
    assert _stored(table)["status"] == "active"


def test_resolve_also_requires_identity(handler, table):
    table.put_item(Item=_acknowledged())
    event = _event("resolve")
    del event["requestContext"]["authorizer"]
    assert _invoke(handler, event)["statusCode"] == 401
    assert _stored(table)["status"] == "acknowledged"


# INVALID_ACTION


@pytest.mark.parametrize(
    "body",
    [
        None,
        "",
        "not json",
        "[]",
        "null",
        '"acknowledge"',
        "{}",
        '{"action": null}',
        '{"action": 1}',
        '{"action": ["acknowledge"]}',
        '{"action": "Acknowledge"}',
        '{"action": "close"}',
        '{"action": ""}',
        '{"action": "acknowledge", "extra": 1}',
        '{"action": "acknowledge", "action": "resolve"}',
        "[" * 100000,
        '{"action":' * 100000,
    ],
)
def test_invalid_body_is_400_invalid_action(handler, table, body):
    table.put_item(Item=_alert())
    response = _invoke(handler, _event(body=body))
    assert response["statusCode"] == 400
    parsed = _body(response)
    assert set(parsed) == {"error"}
    assert set(parsed["error"]) == {"code", "message"}
    assert parsed["error"]["code"] == "INVALID_ACTION"
    assert _stored(table)["status"] == "active"


def test_exact_invalid_action_message(handler, table):
    table.put_item(Item=_alert())
    response = _invoke(handler, _event(body="{}"))
    assert _body(response) == INVALID_ACTION


def test_base64_body_is_decoded(handler, table):
    table.put_item(Item=_alert())
    event = _event(body=base64.b64encode(b'{"action": "acknowledge"}').decode("ascii"))
    event["isBase64Encoded"] = True
    assert _invoke(handler, event)["statusCode"] == 200


def test_malformed_base64_body_is_400_invalid_action(handler, table):
    event = _event(body="!!!not-base64!!!")
    event["isBase64Encoded"] = True
    response = _invoke(handler, event)
    assert response["statusCode"] == 400
    assert _body(response) == INVALID_ACTION


# INVALID_ALERT_TRANSITION


@pytest.mark.parametrize(
    "stored_status, action, message",
    [
        ("acknowledged", "acknowledge", "acknowledge requires an active alert"),
        ("resolved", "acknowledge", "acknowledge requires an active alert"),
        ("active", "resolve", "resolve requires an acknowledged alert"),
        ("resolved", "resolve", "resolve requires an acknowledged alert"),
    ],
)
def test_disallowed_transition_is_400_and_row_unchanged(
    handler, table, stored_status, action, message
):
    item = _alert(
        status=stored_status,
        acknowledged_by="operator@example.test" if stored_status != "active" else None,
    )
    table.put_item(Item=item)
    before = _stored(table)
    response = _invoke(handler, _event(action))
    assert response["statusCode"] == 400
    assert _body(response) == {
        "error": {"code": "INVALID_ALERT_TRANSITION", "message": message}
    }
    assert _stored(table) == before


def test_second_acknowledge_does_not_overwrite_first_actor(handler, table):
    table.put_item(Item=_alert())
    first = _event(claims={"email": "first@example.test"})
    second = _event(claims={"email": "second@example.test"})
    assert _invoke(handler, first)["statusCode"] == 200
    response = _invoke(handler, second)
    assert response["statusCode"] == 400
    assert _stored(table)["acknowledged_by"] == "first@example.test"


# NOT_FOUND


def test_unknown_alert_is_404_and_creates_nothing(handler, table):
    response = _invoke(handler, _event(alert_id=OTHER_ID))
    assert response["statusCode"] == 404
    assert _body(response) == NOT_FOUND
    assert table.scan()["Items"] == []


@pytest.mark.parametrize(
    "alert_id",
    [
        "a-5d21e9",
        "A-5d21e9ab34cd56ef7890ab12cd34ef56",
        "a-5D21E9AB34CD56EF7890AB12CD34EF56",
        "a-5d21e9ab34cd56ef7890ab12cd34ef5",
        "a-5d21e9ab34cd56ef7890ab12cd34ef567",
        "a-5d21e9ab34cd56ef7890ab12cd34ef5z",
        "a-5d21e9ab34cd56ef7890ab12cd34ef56\n",
        "",
        None,
    ],
)
def test_malformed_alert_id_is_404(handler, table, alert_id):
    event = _event(alert_id=alert_id)
    if alert_id is None:
        event["pathParameters"] = None
    response = _invoke(handler, event)
    assert response["statusCode"] == 404
    assert _body(response) == NOT_FOUND


# INTERNAL_ERROR, logging


def test_unexpected_failure_is_500_with_safe_envelope(handler, table, monkeypatch):
    def boom():
        raise RuntimeError("table patient-monitoring-x-alerts arn:aws:dynamodb")

    monkeypatch.setattr(handler, "_alerts_table", boom)
    response = _invoke(handler, _event())
    assert response["statusCode"] == 500
    assert _body(response) == SERVER_ERROR
    assert "arn:" not in response["body"]


def test_unexpected_condition_lookup_failure_is_500(handler, table, monkeypatch):
    class Broken:
        def update_item(self, **kwargs):
            raise ClientError(
                {"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem"
            )

        def get_item(self, **kwargs):
            raise RuntimeError("boom")

    monkeypatch.setattr(handler, "_alerts_table", lambda: Broken())
    response = _invoke(handler, _event())
    assert response["statusCode"] == 500
    assert _body(response) == SERVER_ERROR


def test_throttling_error_is_500_not_a_transition_error(handler, table, monkeypatch):
    class Throttled:
        def update_item(self, **kwargs):
            raise ClientError(
                {"Error": {"Code": "ProvisionedThroughputExceededException"}},
                "UpdateItem",
            )

    monkeypatch.setattr(handler, "_alerts_table", lambda: Throttled())
    response = _invoke(handler, _event())
    assert response["statusCode"] == 500
    assert _body(response) == SERVER_ERROR


def test_log_is_one_json_line_without_identifiers(handler, table, capsys):
    table.put_item(Item=_alert())
    _invoke(handler, _event())
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["route"] == ROUTE
    assert record["request_id"] == "req-1"
    assert record["status_code"] == 200
    assert isinstance(record["duration_ms"], int)
    for forbidden in ("P002", "operator@example.test", ALERT_ID, "sub-1"):
        assert forbidden not in lines[0]


# Source rules


def test_alert_actions_source_rules():
    path = API_PATH / "alert_actions.py"
    assert path.is_file()
    text = path.read_text(encoding="utf-8")
    assert "patient-monitoring-" not in text
    assert "float(" not in text
    attrs = {n.attr for n in ast.walk(ast.parse(text)) if isinstance(n, ast.Attribute)}
    assert not attrs & {"scan", "delete_item", "put_item", "batch_writer"}
    assert "update_item" in attrs
    assert "ConditionExpression" in text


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


def _template():
    return yaml.load(TEMPLATE_PATH.read_text(encoding="utf-8"), Loader=_CfnTagLoader)


def _as_list(value):
    return value if isinstance(value, list) else [value]


def test_patch_route_is_bound_to_the_http_api():
    events = _template()["Resources"]["ApiFunction"]["Properties"]["Events"]
    routes = [
        (
            e["Type"],
            e["Properties"]["ApiId"],
            e["Properties"]["Method"].upper(),
            e["Properties"]["Path"],
        )
        for e in events.values()
    ]
    assert ("HttpApi", {"Ref": "HttpApi"}, "PATCH", "/alerts/{alert_id}") in routes


def test_api_function_receives_the_alerts_table_name():
    function = _template()["Resources"]["ApiFunction"]["Properties"]
    assert function["Environment"]["Variables"]["ALERTS_TABLE"] == {
        "Ref": "AlertsTable"
    }


def _statements():
    role = _template()["Resources"]["ApiRole"]["Properties"]
    out = []
    for policy in role["Policies"]:
        out.extend(_as_list(policy["PolicyDocument"]["Statement"]))
    return out


def _alerts_statements():
    return [
        s
        for s in _statements()
        if _as_list(s["Resource"]) == [{"Fn::GetAtt": "AlertsTable.Arn"}]
    ]


def test_role_can_update_and_get_the_alerts_base_table_only():
    statements = _alerts_statements()
    assert statements
    actions = set()
    for statement in statements:
        assert statement["Effect"] == "Allow"
        actions |= set(_as_list(statement["Action"]))
    assert {"dynamodb:UpdateItem", "dynamodb:GetItem"} <= actions


def test_alerts_grants_have_no_wildcards_or_deletes():
    for statement in _alerts_statements():
        for action in _as_list(statement["Action"]):
            assert "*" not in action
            assert action not in {"dynamodb:DeleteItem", "dynamodb:Scan"}


def test_alerts_table_keeps_exactly_its_two_indexes():
    alerts = _template()["Resources"]["AlertsTable"]["Properties"]
    assert [g["IndexName"] for g in alerts["GlobalSecondaryIndexes"]] == [
        "GSI1",
        "GSI2",
    ]
