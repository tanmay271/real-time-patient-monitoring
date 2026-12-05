"""TST-05: independent endpoint tests for the four dashboard routes.

Written by a contributor who did not write API-03…API-06, from docs/api.md
and docs/table-design.md only. Each test seeds moto DynamoDB tables with
items in the documented storage shape, calls the API Lambda with an HTTP API
(payload v2) event, and asserts only on the HTTP response: status code, body
shape, field set, ordering and error envelope. No AWS calls; synthetic data
only. Recorded in tests/test-plan.md as UNIT-04.
"""
import importlib
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_PATH = REPO_ROOT / "src"

PATIENTS = "patient-monitoring-tst05-patients"
READINGS = "patient-monitoring-tst05-readings"
ALERTS = "patient-monitoring-tst05-alerts"
TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

PATIENT_FIELDS = {
    "patient_id", "device_id", "latest_reading_at", "heart_rate", "spo2",
    "temperature_c", "systolic_bp", "diastolic_bp", "status", "connection_state",
}
READING_FIELDS = {
    "reading_id", "patient_id", "device_id", "timestamp", "heart_rate", "spo2",
    "temperature_c", "systolic_bp", "diastolic_bp",
}
ALERT_FIELDS = {
    "alert_id", "patient_id", "rule", "severity", "status", "created_at",
    "acknowledged_by", "acknowledged_at", "resolved_at",
}
OPERATOR = "operator@example.test"


def iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def ago(seconds):
    return iso(datetime.now(timezone.utc) - timedelta(seconds=seconds))


def _create_tables(dynamodb):
    dynamodb.create_table(
        TableName=PATIENTS, BillingMode="PAY_PER_REQUEST",
        KeySchema=[{"AttributeName": "patient_id", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "patient_id", "AttributeType": "S"}],
    )
    dynamodb.create_table(
        TableName=READINGS, BillingMode="PAY_PER_REQUEST",
        KeySchema=[
            {"AttributeName": "patient_id", "KeyType": "HASH"},
            {"AttributeName": "reading_time", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "patient_id", "AttributeType": "S"},
            {"AttributeName": "reading_time", "AttributeType": "S"},
        ],
    )
    dynamodb.create_table(
        TableName=ALERTS, BillingMode="PAY_PER_REQUEST",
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
    )


class Stack:
    """Seeded tables plus a way to call the API Lambda."""

    def __init__(self, handler, resource):
        self.handler = handler
        self.patients = resource.Table(PATIENTS)
        self.readings = resource.Table(READINGS)
        self.alerts = resource.Table(ALERTS)

    def call(self, route_key, path=None, query=None, body=None, claims=None):
        event = {
            "version": "2.0",
            "routeKey": route_key,
            "rawPath": route_key.split(" ", 1)[1],
            "pathParameters": path,
            "queryStringParameters": query,
            "requestContext": {"requestId": "tst05-request"},
            "isBase64Encoded": False,
        }
        if body is not None:
            event["body"] = body if isinstance(body, str) else json.dumps(body)
        if claims is not None:
            event["requestContext"]["authorizer"] = {"jwt": {"claims": claims}}
        response = self.handler.lambda_handler(event, None)
        assert response["headers"]["Content-Type"].startswith("application/json")
        return response["statusCode"], json.loads(response["body"])

    def put_patient(self, patient_id, latest_reading_at, status="normal", **vitals):
        item = {
            "patient_id": patient_id,
            "device_id": f"DEV-{patient_id}-01",
            "latest_reading_at": latest_reading_at,
            "latest_reading_id": "r-" + "0" * 31 + patient_id[-1],
            "heart_rate": Decimal(72),
            "spo2": Decimal(98),
            "temperature_c": Decimal("36.7"),
            "systolic_bp": Decimal(118),
            "diastolic_bp": Decimal(76),
            "status": status,
            "consecutive_abnormal": Decimal(0),
            "consecutive_normal": Decimal(3),
        }
        item.update({k: Decimal(str(v)) for k, v in vitals.items()})
        self.patients.put_item(Item=item)

    def put_reading(self, patient_id, reading_time, n, **vitals):
        item = {
            "patient_id": patient_id,
            "reading_time": reading_time,
            "reading_id": "r-%032x" % (0x7505000 + n),
            "device_id": f"DEV-{patient_id}-01",
            "heart_rate": Decimal(70 + n % 20),
            "spo2": Decimal(97),
            "temperature_c": Decimal("36.8"),
            "systolic_bp": Decimal(120),
            "diastolic_bp": Decimal(80),
            "expires_at": Decimal(2000000000),
        }
        item.update({k: Decimal(str(v)) for k, v in vitals.items()})
        self.readings.put_item(Item=item)

    def put_alert(self, n, status="active", created_at=None, patient_id="P002",
                  rule="low_spo2", severity="critical"):
        alert_id = "a-%032x" % (0x7505000 + n)
        item = {
            "alert_id": alert_id,
            "patient_id": patient_id,
            "rule": rule,
            "severity": severity,
            "status": status,
            "created_at": created_at or ago(600 - n),
            "patient_rule": f"{patient_id}#{rule}",
        }
        if status in ("acknowledged", "resolved"):
            item["acknowledged_by"] = OPERATOR
            item["acknowledged_at"] = item["created_at"]
        if status == "resolved":
            item["resolved_at"] = item["created_at"]
        self.alerts.put_item(Item=item)
        return alert_id


@pytest.fixture
def stack(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("PATIENTS_TABLE", PATIENTS)
    monkeypatch.setenv("READINGS_TABLE", READINGS)
    monkeypatch.setenv("ALERTS_TABLE", ALERTS)
    monkeypatch.syspath_prepend(str(SRC_PATH))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    with mock_aws():
        _create_tables(boto3.client("dynamodb", region_name="us-east-1"))
        for name in [m for m in sys.modules if m == "api" or m.startswith("api.")]:
            sys.modules.pop(name)
        handler = importlib.import_module("api.handler")
        yield Stack(handler, boto3.resource("dynamodb", region_name="us-east-1"))
        for name in [m for m in sys.modules if m == "api" or m.startswith("api.")]:
            sys.modules.pop(name)


def assert_error(result, status, code):
    actual_status, payload = result
    assert actual_status == status
    assert set(payload) == {"error"}
    assert payload["error"]["code"] == code
    assert set(payload["error"]) == {"code", "message"}


def seed_three_patients(stack):
    stack.put_patient("P001", ago(2), "normal")
    stack.put_patient("P002", ago(20), "warning", heart_rate=118, spo2=92)
    stack.put_patient("P003", ago(90), "critical", temperature_c="39.4")


# GET /patients (API-03)


def test_get_patients_returns_exactly_three_in_patient_order(stack):
    seed_three_patients(stack)
    status, body = stack.call("GET /patients")
    assert status == 200
    assert [p["patient_id"] for p in body] == ["P001", "P002", "P003"]


def test_get_patients_fields_match_the_contract(stack):
    seed_three_patients(stack)
    _, body = stack.call("GET /patients")
    for patient in body:
        assert set(patient) == PATIENT_FIELDS
        assert TIMESTAMP.match(patient["latest_reading_at"])
        for field in ("heart_rate", "spo2", "systolic_bp", "diastolic_bp"):
            assert isinstance(patient[field], int) and not isinstance(patient[field], bool)
        assert isinstance(patient["temperature_c"], (int, float))


def test_get_patients_hides_internal_bookkeeping(stack):
    seed_three_patients(stack)
    text = json.dumps(stack.call("GET /patients")[1])
    for internal in ("consecutive_abnormal", "consecutive_normal", "latest_reading_id"):
        assert internal not in text


def test_get_patients_values_and_status_come_from_storage(stack):
    seed_three_patients(stack)
    _, body = stack.call("GET /patients")
    p2 = body[1]
    assert (p2["heart_rate"], p2["spo2"], p2["status"]) == (118, 92, "warning")
    assert body[2]["temperature_c"] == 39.4
    assert body[2]["status"] == "critical"


def test_get_patients_derives_connection_state_at_read_time(stack):
    seed_three_patients(stack)
    _, body = stack.call("GET /patients")
    assert [p["connection_state"] for p in body] == ["connected", "delayed", "disconnected"]


def test_get_patients_with_a_missing_patient_is_500_not_a_partial_list(stack):
    stack.put_patient("P001", ago(2))
    stack.put_patient("P002", ago(2))
    assert_error(stack.call("GET /patients"), 500, "INTERNAL_ERROR")


def test_500_message_is_safe(stack):
    status, body = stack.call("GET /patients")
    assert status == 500
    assert body["error"]["message"] == "unexpected failure"


# GET /patients/{patient_id}/readings (API-04)


def seed_history(stack, patient="P001", count=5):
    base = datetime(2026, 11, 17, 14, 22, 0, tzinfo=timezone.utc)
    times = [iso(base + timedelta(seconds=3 * i)) for i in range(count)]
    for n, moment in enumerate(times):
        stack.put_reading(patient, moment, n)
    return times


def readings(stack, patient="P001", **query):
    return stack.call(
        "GET /patients/{patient_id}/readings",
        path={"patient_id": patient},
        query={k: str(v) for k, v in query.items()} or None,
    )


def test_readings_are_newest_first_with_wire_fields_only(stack):
    times = seed_history(stack)
    status, body = readings(stack)
    assert status == 200
    assert [r["timestamp"] for r in body] == list(reversed(times))
    for item in body:
        assert set(item) == READING_FIELDS
        assert item["patient_id"] == "P001"
    text = json.dumps(body)
    assert "reading_time" not in text and "expires_at" not in text


def test_readings_only_for_the_requested_patient(stack):
    seed_history(stack, "P001", 3)
    seed_history(stack, "P002", 4)
    _, body = readings(stack, "P002")
    assert len(body) == 4 and {r["patient_id"] for r in body} == {"P002"}


def test_patient_with_no_readings_returns_empty_list(stack):
    seed_history(stack, "P001", 2)
    assert readings(stack, "P003") == (200, [])


def test_limit_returns_the_newest_n(stack):
    times = seed_history(stack, count=6)
    _, body = readings(stack, limit=2)
    assert [r["timestamp"] for r in body] == [times[5], times[4]]


def test_default_limit_is_100(stack):
    seed_history(stack, count=105)
    _, body = readings(stack)
    assert len(body) == 100


def test_limit_500_is_allowed(stack):
    seed_history(stack, count=3)
    assert readings(stack, limit=500)[0] == 200


def test_start_and_end_are_inclusive(stack):
    times = seed_history(stack, count=5)
    _, body = readings(stack, start=times[1], end=times[3])
    assert [r["timestamp"] for r in body] == [times[3], times[2], times[1]]


def test_start_alone_and_end_alone(stack):
    times = seed_history(stack, count=5)
    assert [r["timestamp"] for r in readings(stack, start=times[3])[1]] == [times[4], times[3]]
    assert [r["timestamp"] for r in readings(stack, end=times[1])[1]] == [times[1], times[0]]


@pytest.mark.parametrize("limit", ["0", "-1", "501", "abc", "1.5", ""])
def test_bad_limit_is_400(stack, limit):
    seed_history(stack, count=1)
    assert_error(readings(stack, limit=limit), 400, "INVALID_QUERY_PARAM")


@pytest.mark.parametrize(
    "bound", ["2026-11-17", "2026-11-17T14:22:00", "2026-11-17T14:22:00+00:00", "yesterday"]
)
def test_bad_start_or_end_format_is_400(stack, bound):
    seed_history(stack, count=1)
    assert_error(readings(stack, start=bound), 400, "INVALID_QUERY_PARAM")
    assert_error(readings(stack, end=bound), 400, "INVALID_QUERY_PARAM")


@pytest.mark.parametrize("patient", ["P004", "p001", "PATIENT"])
def test_unknown_patient_is_404(stack, patient):
    assert_error(readings(stack, patient), 404, "NOT_FOUND")


# GET /alerts (API-05)


def alerts(stack, **query):
    return stack.call("GET /alerts", query={k: str(v) for k, v in query.items()} or None)


def test_alerts_default_returns_all_statuses_newest_first(stack):
    stack.put_alert(1, "resolved", ago(300))
    stack.put_alert(2, "active", ago(100))
    stack.put_alert(3, "acknowledged", ago(200))
    status, body = alerts(stack)
    assert status == 200
    assert [a["status"] for a in body] == ["active", "acknowledged", "resolved"]
    created = [a["created_at"] for a in body]
    assert created == sorted(created, reverse=True)


@pytest.mark.parametrize("wanted", ["active", "acknowledged", "resolved"])
def test_status_filter_returns_only_that_status(stack, wanted):
    for n, status in enumerate(["active", "acknowledged", "resolved", "active"]):
        stack.put_alert(n, status)
    _, body = alerts(stack, status=wanted)
    assert body and {a["status"] for a in body} == {wanted}


def test_alert_fields_match_the_contract_and_lifecycle_fields_are_null(stack):
    stack.put_alert(1, "active")
    _, body = alerts(stack)
    assert set(body[0]) == ALERT_FIELDS
    assert body[0]["acknowledged_by"] is None
    assert body[0]["acknowledged_at"] is None
    assert body[0]["resolved_at"] is None
    assert "patient_rule" not in json.dumps(body)


def test_alert_limit(stack):
    for n in range(5):
        stack.put_alert(n, "active", ago(100 - n))
    _, body = alerts(stack, limit=2)
    assert len(body) == 2
    assert body[0]["created_at"] >= body[1]["created_at"]


def test_no_alerts_returns_empty_list(stack):
    assert alerts(stack) == (200, [])


@pytest.mark.parametrize("value", ["open", "ACTIVE", "", "active,resolved"])
def test_unrecognised_status_is_400(stack, value):
    assert_error(alerts(stack, status=value), 400, "INVALID_QUERY_PARAM")


@pytest.mark.parametrize("limit", ["0", "501", "x"])
def test_bad_alert_limit_is_400(stack, limit):
    assert_error(alerts(stack, limit=limit), 400, "INVALID_QUERY_PARAM")


# PATCH /alerts/{alert_id} (API-06)


def patch(stack, alert_id, body, claims=None):
    if claims is None:
        claims = {"email": OPERATOR, "sub": "tst05-operator-subject"}
    return stack.call(
        "PATCH /alerts/{alert_id}", path={"alert_id": alert_id}, body=body, claims=claims
    )


def test_acknowledge_active_alert_records_who_and_when(stack):
    alert_id = stack.put_alert(1, "active")
    status, body = patch(stack, alert_id, {"action": "acknowledge"})
    assert status == 200
    assert set(body) == ALERT_FIELDS
    assert body["status"] == "acknowledged"
    assert body["acknowledged_by"] == OPERATOR
    assert TIMESTAMP.match(body["acknowledged_at"])
    assert body["resolved_at"] is None


def test_acknowledgement_is_visible_on_the_next_get(stack):
    alert_id = stack.put_alert(1, "active")
    patch(stack, alert_id, {"action": "acknowledge"})
    _, body = alerts(stack, status="acknowledged")
    assert [a["alert_id"] for a in body] == [alert_id]


def test_resolve_acknowledged_alert(stack):
    alert_id = stack.put_alert(1, "acknowledged")
    status, body = patch(stack, alert_id, {"action": "resolve"})
    assert status == 200
    assert body["status"] == "resolved"
    assert TIMESTAMP.match(body["resolved_at"])
    assert body["acknowledged_by"] == OPERATOR


def test_full_lifecycle_active_to_resolved(stack):
    alert_id = stack.put_alert(1, "active")
    assert patch(stack, alert_id, {"action": "acknowledge"})[0] == 200
    assert patch(stack, alert_id, {"action": "resolve"})[0] == 200
    assert_error(patch(stack, alert_id, {"action": "acknowledge"}), 400, "INVALID_ALERT_TRANSITION")


@pytest.mark.parametrize(
    "start, action",
    [
        ("active", "resolve"),
        ("acknowledged", "acknowledge"),
        ("resolved", "acknowledge"),
        ("resolved", "resolve"),
    ],
)
def test_invalid_transitions_are_400(stack, start, action):
    alert_id = stack.put_alert(1, start)
    assert_error(patch(stack, alert_id, {"action": action}), 400, "INVALID_ALERT_TRANSITION")


def test_invalid_transition_does_not_change_the_alert(stack):
    alert_id = stack.put_alert(1, "active")
    patch(stack, alert_id, {"action": "resolve"})
    assert stack.alerts.get_item(Key={"alert_id": alert_id})["Item"]["status"] == "active"


@pytest.mark.parametrize(
    "body",
    [
        {}, {"action": "close"}, {"action": "ACKNOWLEDGE"}, {"action": None},
        {"action": ["resolve"]}, "not json", "[]",
    ],
    ids=["empty", "unknown", "uppercase", "null", "list", "not-json", "array"],
)
def test_bad_action_is_400(stack, body):
    alert_id = stack.put_alert(1, "active")
    assert_error(patch(stack, alert_id, body), 400, "INVALID_ACTION")


def test_unknown_alert_is_404(stack):
    assert_error(patch(stack, "a-" + "f" * 32, {"action": "acknowledge"}), 404, "NOT_FOUND")


@pytest.mark.parametrize("alert_id", ["a-123", "A-" + "0" * 32, "x" * 34])
def test_malformed_alert_id_is_404(stack, alert_id):
    assert_error(patch(stack, alert_id, {"action": "acknowledge"}), 404, "NOT_FOUND")


def test_no_signed_in_user_is_401(stack):
    alert_id = stack.put_alert(1, "active")
    assert_error(patch(stack, alert_id, {"action": "acknowledge"}, claims={}), 401, "UNAUTHENTICATED")
    assert stack.alerts.get_item(Key={"alert_id": alert_id})["Item"]["status"] == "active"


def test_actor_comes_from_the_token_not_the_body(stack):
    alert_id = stack.put_alert(1, "active")
    status, body = patch(
        stack, alert_id, {"action": "acknowledge", "acknowledged_by": "intruder@example.test"}
    )
    if status == 200:
        assert body["acknowledged_by"] == OPERATOR
    else:
        assert_error((status, body), 400, "INVALID_ACTION")


# Every route


@pytest.mark.parametrize(
    "route_key",
    ["GET /patients", "GET /patients/{patient_id}/readings", "GET /alerts", "PATCH /alerts/{alert_id}"],
)
def test_every_response_is_json_with_a_known_status(stack, route_key):
    status, _ = stack.call(route_key, path={"patient_id": "P001", "alert_id": "a-" + "0" * 32})
    assert status in {200, 400, 401, 404, 500}
