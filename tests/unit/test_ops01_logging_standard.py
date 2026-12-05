"""OPS-01 audit: the structured logging standard across both Lambdas.

`docs/architecture.md` section "Logging" fixes the standard: one single-line
JSON object per request from both Lambdas, carrying `request_id`, and with no
patient identifiers and no vital-sign values. This module audits the
production handlers against it on success routes, validation routes and
failure paths, including the traceability `request_id` gives.

The data is synthetic (`P001`, `P002`, `P003`); the point of the audit is the
habit. DynamoDB is mocked with moto, so no AWS calls are made.
"""

import contextlib
import importlib
import io
import json
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import boto3
import pytest
from moto import mock_aws


SRC_PATH = Path(__file__).resolve().parents[2] / "src"

PATIENTS_TABLE = "ops01-patients"
READINGS_TABLE = "ops01-readings"
ALERTS_TABLE = "ops01-alerts"

PATIENT_IDS = ("P001", "P002", "P003")
TABLE_NAMES = (PATIENTS_TABLE, READINGS_TABLE, ALERTS_TABLE)

# docs/architecture.md: the one log line both Lambdas emit per request.
COMMON_FIELDS = ("request_id", "route", "status_code", "duration_ms")
INGEST_COUNT_FIELDS = ("accepted", "rejected", "duplicate")

VITALS = {
    "heart_rate": 143,
    "spo2": 87,
    "temperature_c": 39.4,
    "systolic_bp": 171,
    "diastolic_bp": 109,
}

_NOW = datetime(2026, 12, 5, 12, 0, 0, tzinfo=timezone.utc)


def iso_z(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def make_reading(index=0, **overrides):
    """A reading whose vital values are distinctive enough to spot in a log."""
    reading = {
        "reading_id": "r-%032x" % (0xB01000 + index),
        "patient_id": "P002",
        "device_id": "DEV-P002-01",
        "timestamp": iso_z(_NOW),
        **VITALS,
    }
    reading.update(overrides)
    return reading


@pytest.fixture
def aws(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("PATIENTS_TABLE", PATIENTS_TABLE)
    monkeypatch.setenv("READINGS_TABLE", READINGS_TABLE)
    monkeypatch.setenv("ALERTS_TABLE", ALERTS_TABLE)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.delenv("AWS_DEFAULT_PROFILE", raising=False)

    with mock_aws():
        db = boto3.resource("dynamodb", region_name="us-east-1")
        db.create_table(
            TableName=PATIENTS_TABLE,
            BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "patient_id", "KeyType": "HASH"}],
            AttributeDefinitions=[
                {"AttributeName": "patient_id", "AttributeType": "S"},
            ],
        )
        db.create_table(
            TableName=READINGS_TABLE,
            BillingMode="PAY_PER_REQUEST",
            KeySchema=[
                {"AttributeName": "patient_id", "KeyType": "HASH"},
                {"AttributeName": "reading_time", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "patient_id", "AttributeType": "S"},
                {"AttributeName": "reading_time", "AttributeType": "S"},
            ],
        )
        db.create_table(
            TableName=ALERTS_TABLE,
            BillingMode="PAY_PER_REQUEST",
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
        yield db


_MODULE_NAMES = (
    "ingest.handler", "ingest.writer", "ingest.integrated_writer",
    "ingest.validation", "ingest.alert_store", "ingest.alerts",
    "ingest.debounce", "ingest.config", "ingest",
    "api.handler", "api.alert_actions", "api.connection_state", "api",
)


@pytest.fixture
def lambdas(monkeypatch, aws):
    monkeypatch.syspath_prepend(str(SRC_PATH))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    for name in _MODULE_NAMES:
        sys.modules.pop(name, None)

    ingest = importlib.import_module("ingest.handler")
    api = importlib.import_module("api.handler")
    yield SimpleNamespace(ingest=ingest, api=api, tables=aws)

    for name in _MODULE_NAMES:
        sys.modules.pop(name, None)


def seed_patients(tables):
    """Write the three current-state rows GET /patients needs."""
    table = tables.Table(PATIENTS_TABLE)
    for patient_id in PATIENT_IDS:
        table.put_item(Item={
            "patient_id": patient_id,
            "device_id": f"DEV-{patient_id}-01",
            "latest_reading_at": iso_z(_NOW),
            "heart_rate": Decimal(VITALS["heart_rate"]),
            "spo2": Decimal(VITALS["spo2"]),
            "temperature_c": Decimal(str(VITALS["temperature_c"])),
            "systolic_bp": Decimal(VITALS["systolic_bp"]),
            "diastolic_bp": Decimal(VITALS["diastolic_bp"]),
            "status": "critical",
        })


def invoke(handler, event, context=None):
    """Return (response, captured stdout) for one handler invocation."""
    captured = io.StringIO()
    with contextlib.redirect_stdout(captured):
        response = handler.lambda_handler(event, context)
    return response, captured.getvalue()


def one_log_line(output):
    """Assert the invocation printed exactly one line, and return it parsed."""
    lines = [line for line in output.splitlines() if line.strip()]
    assert len(lines) == 1, f"expected one log line, got {len(lines)}"
    assert "\n" not in lines[0]
    record = json.loads(lines[0])
    assert isinstance(record, dict)
    return lines[0], record


def ingest_event(readings, request_id="ops01-ingest"):
    return {
        "version": "2.0",
        "routeKey": "POST /readings",
        "rawPath": "/readings",
        "headers": {"content-type": "application/json"},
        "requestContext": {
            "requestId": request_id,
            "http": {"method": "POST", "path": "/readings"},
        },
        "body": json.dumps({"readings": readings}),
        "isBase64Encoded": False,
    }


def api_event(route_key, request_id="ops01-api", **extra):
    event = {
        "version": "2.0",
        "routeKey": route_key,
        "requestContext": {"requestId": request_id},
    }
    event.update(extra)
    return event


# --- the shape of the line --------------------------------------------------

def test_ingest_emits_one_json_line_with_the_standard_fields(lambdas):
    response, output = invoke(lambdas.ingest, ingest_event([make_reading()]))
    _, record = one_log_line(output)

    assert response["statusCode"] == 200
    for field in COMMON_FIELDS + INGEST_COUNT_FIELDS:
        assert field in record, field
    assert record["route"] == "POST /readings"
    assert record["status_code"] == 200
    assert type(record["duration_ms"]) is int and record["duration_ms"] >= 0
    assert record["accepted"] + record["rejected"] == 1


@pytest.mark.parametrize("route_key,extra", [
    ("GET /patients", {}),
    ("GET /alerts", {}),
    ("GET /patients/{patient_id}/readings",
     {"pathParameters": {"patient_id": "P001"}}),
])
def test_api_emits_one_json_line_with_the_standard_fields(
    lambdas, route_key, extra
):
    seed_patients(lambdas.tables)
    response, output = invoke(lambdas.api, api_event(route_key, **extra))
    _, record = one_log_line(output)

    assert response["statusCode"] == 200
    for field in COMMON_FIELDS:
        assert field in record, field
    assert record["route"] == route_key
    assert record["status_code"] == 200
    assert type(record["duration_ms"]) is int and record["duration_ms"] >= 0


def test_both_lambdas_use_the_same_field_names_for_the_common_fields(lambdas):
    seed_patients(lambdas.tables)
    _, ingest_output = invoke(lambdas.ingest, ingest_event([make_reading()]))
    _, api_output = invoke(lambdas.api, api_event("GET /patients"))

    _, ingest_record = one_log_line(ingest_output)
    _, api_record = one_log_line(api_output)

    common = set(COMMON_FIELDS)
    assert common <= set(ingest_record)
    assert common <= set(api_record)
    # The API Lambda adds no per-request counters of its own.
    assert set(api_record) - common <= {"error_type"}


# --- traceability (OPS-01: trace a failed test to its request) --------------

@pytest.mark.parametrize("which,event", [
    ("ingest", None),
    ("api", None),
])
def test_request_id_prefers_the_lambda_context(lambdas, which, event):
    context = SimpleNamespace(aws_request_id="lambda-context-id")
    if which == "ingest":
        _, output = invoke(
            lambdas.ingest, ingest_event([make_reading()], request_id="gateway-id"),
            context,
        )
    else:
        seed_patients(lambdas.tables)
        _, output = invoke(
            lambdas.api, api_event("GET /patients", request_id="gateway-id"),
            context,
        )
    _, record = one_log_line(output)
    assert record["request_id"] == "lambda-context-id"


@pytest.mark.parametrize("which", ["ingest", "api"])
def test_request_id_falls_back_to_the_gateway_request_id(lambdas, which):
    if which == "ingest":
        _, output = invoke(
            lambdas.ingest, ingest_event([make_reading()], request_id="gateway-id")
        )
    else:
        seed_patients(lambdas.tables)
        _, output = invoke(
            lambdas.api, api_event("GET /patients", request_id="gateway-id")
        )
    _, record = one_log_line(output)
    assert record["request_id"] == "gateway-id"


# --- no patient identifiers, no vital-sign values ---------------------------

def assert_no_patient_data(line):
    """Fail if a log line carries a patient ID, a vital value or a table name."""
    for patient_id in PATIENT_IDS:
        assert patient_id not in line, f"{patient_id} in log line"
    for field, value in VITALS.items():
        assert field not in line, f"{field} in log line"
        assert str(value) not in line, f"{field} value in log line"
    for table_name in TABLE_NAMES:
        assert table_name not in line, f"{table_name} in log line"
    assert "DEV-" not in line
    assert "arn:aws" not in line


def test_ingest_log_line_carries_no_patient_data(lambdas):
    readings = [make_reading(i, patient_id=p)
                for i, p in enumerate(PATIENT_IDS)]
    _, output = invoke(lambdas.ingest, ingest_event(readings))
    line, _ = one_log_line(output)
    assert_no_patient_data(line)


def test_ingest_log_line_carries_no_patient_data_when_readings_are_rejected(
    lambdas
):
    readings = [
        make_reading(0, spo2=12),           # out of range
        make_reading(1, heart_rate="fast"),  # wrong type
        make_reading(2),                     # valid
    ]
    response, output = invoke(lambdas.ingest, ingest_event(readings))
    line, record = one_log_line(output)

    assert response["statusCode"] == 200
    assert record["rejected"] >= 2
    assert_no_patient_data(line)
    # The rejection messages belong in the response, not the log.
    assert "INVALID_READING" not in line


def test_ingest_log_line_carries_no_patient_data_on_a_malformed_batch(lambdas):
    event = ingest_event([])
    event["body"] = json.dumps({"readings": "not-an-array"})
    response, output = invoke(lambdas.ingest, event)
    line, record = one_log_line(output)

    assert response["statusCode"] == 400
    assert record["status_code"] == 400
    assert_no_patient_data(line)


@pytest.mark.parametrize("route_key,extra", [
    ("GET /patients", {}),
    ("GET /alerts", {}),
    ("GET /patients/{patient_id}/readings",
     {"pathParameters": {"patient_id": "P001"}}),
    ("PATCH /alerts/{alert_id}",
     {"pathParameters": {"alert_id": "a-%032x" % 1},
      "body": json.dumps({"action": "acknowledge"})}),
])
def test_api_log_line_carries_no_patient_data(lambdas, route_key, extra):
    seed_patients(lambdas.tables)
    _, output = invoke(lambdas.api, api_event(route_key, **extra))
    line, _ = one_log_line(output)
    assert_no_patient_data(line)


def test_api_log_line_carries_no_patient_data_for_an_unknown_patient(lambdas):
    seed_patients(lambdas.tables)
    response, output = invoke(lambdas.api, api_event(
        "GET /patients/{patient_id}/readings",
        pathParameters={"patient_id": "P404"},
    ))
    line, record = one_log_line(output)

    assert response["statusCode"] == 404
    assert record["status_code"] == 404
    assert "P404" not in line
    assert_no_patient_data(line)


# --- failure paths ----------------------------------------------------------

def test_api_failure_logs_an_error_type_without_the_exception_message(lambdas):
    # No patient rows, so GET /patients raises on incomplete current state.
    response, output = invoke(lambdas.api, api_event("GET /patients"))
    line, record = one_log_line(output)

    assert response["statusCode"] == 500
    assert record["status_code"] == 500
    assert record["error_type"] == "ValueError"
    assert "incomplete current state" not in line
    assert "Traceback" not in line
    assert_no_patient_data(line)


def test_api_does_not_log_an_unrecognised_route_key_verbatim(lambdas):
    seed_patients(lambdas.tables)
    _, output = invoke(lambdas.api, api_event(
        "GET /patients?injected=1\nsecond line"
    ))
    line, record = one_log_line(output)

    assert record["route"] == "unknown"
    assert "injected" not in line
    assert "second line" not in line
