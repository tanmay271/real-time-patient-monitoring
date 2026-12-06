"""Focused regression tests for FIX-ING-01: the ingest writers reuse one DynamoDB
resource per warm Lambda container instead of building a new one per write.

Issue #152 recorded that `boto3.resource("dynamodb")` ran on every write
iteration in `src/ingest/writer.py` and `src/ingest/integrated_writer.py`, which
rebuilds the client and its connection pool for each reading. These tests pin the
behaviour that replaced it:

* inside a Lambda container (`AWS_LAMBDA_FUNCTION_NAME` set) the resource is
  built once and handed to every later write, through both the readings-only
  path and the integrated readings-plus-alerts path;
* outside Lambda every call still gets its own resource, so a test's moto mock
  never inherits a resource built under an earlier mock.

DynamoDB is mocked with moto and the credentials are fake, so nothing reaches
real AWS. Out of scope: write semantics (`ING-03`…`ING-05`), response counts and
the log line (`ING-06`), and the throughput figures themselves (`TST-10`).
"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

REPO_ROOT = Path(__file__).resolve().parents[2]

PATIENTS_TABLE = "fixing01-patients"
READINGS_TABLE = "fixing01-readings"
ALERTS_TABLE = "fixing01-alerts"


def count_dynamodb_resources(monkeypatch):
    """Record every `boto3.resource("dynamodb")` call made from here on."""
    real_resource = boto3.resource
    calls = []

    def counting_resource(service_name, *args, **kwargs):
        if service_name == "dynamodb":
            calls.append(service_name)
        return real_resource(service_name, *args, **kwargs)

    monkeypatch.setattr(boto3, "resource", counting_resource)
    return calls


@pytest.fixture
def stack(monkeypatch):
    """Three mocked tables plus the ingest modules, with the cache reset."""
    monkeypatch.syspath_prepend(str(REPO_ROOT / "src"))
    for key in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("PATIENTS_TABLE", PATIENTS_TABLE)
    monkeypatch.setenv("READINGS_TABLE", READINGS_TABLE)
    monkeypatch.setenv("ALERTS_TABLE", ALERTS_TABLE)
    monkeypatch.delenv("AWS_LAMBDA_FUNCTION_NAME", raising=False)
    with mock_aws():
        db = boto3.resource("dynamodb", region_name="us-east-1")
        db.create_table(
            TableName=PATIENTS_TABLE, BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "patient_id", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "patient_id", "AttributeType": "S"}],
        )
        db.create_table(
            TableName=READINGS_TABLE, BillingMode="PAY_PER_REQUEST",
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
            TableName=ALERTS_TABLE, BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "alert_id", "KeyType": "HASH"}],
            AttributeDefinitions=[
                {"AttributeName": "alert_id", "AttributeType": "S"},
                {"AttributeName": "patient_rule", "AttributeType": "S"},
                {"AttributeName": "status", "AttributeType": "S"},
            ],
            GlobalSecondaryIndexes=[{
                "IndexName": "GSI1",
                "KeySchema": [
                    {"AttributeName": "patient_rule", "KeyType": "HASH"},
                    {"AttributeName": "status", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }],
        )
        from ingest import handler, writer

        # A module-level cache outlives the test process, not just the test, so
        # reset it here; monkeypatch restores whatever other tests left behind.
        monkeypatch.setattr(writer, "_DYNAMODB_RESOURCE", None, raising=False)
        yield db, handler, writer


def _reading(index, base, patient="P001"):
    return {
        "reading_id": f"r-{index:032x}",
        "patient_id": patient,
        "device_id": f"DEV-{patient}-01",
        "timestamp": (base + timedelta(seconds=index)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "heart_rate": 72,
        "spo2": 98,
        "temperature_c": 36.7,
        "systolic_bp": 118,
        "diastolic_bp": 76,
    }


def _base_time():
    return datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=5)


def _validated(readings):
    """Normalise readings the way the route does before a writer ever sees them."""
    from ingest import validation

    valid, errors = validation.validate_batch(json.dumps({"readings": list(readings)}))
    assert errors == []
    return valid


def test_lambda_container_builds_the_dynamodb_resource_once(stack, monkeypatch):
    _, _, writer = stack
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "patient-monitoring-test-ingest")
    calls = count_dynamodb_resources(monkeypatch)

    first = writer.get_dynamodb_resource()
    again = [writer.get_dynamodb_resource() for _ in range(4)]

    assert len(calls) == 1
    assert all(resource is first for resource in again)


def test_outside_lambda_each_call_builds_its_own_resource(stack, monkeypatch):
    _, _, writer = stack
    calls = count_dynamodb_resources(monkeypatch)

    first = writer.get_dynamodb_resource()
    second = writer.get_dynamodb_resource()

    assert len(calls) == 2
    assert first is not second
    # Nothing is cached off-Lambda, so a later test's moto mock starts clean.
    assert writer._DYNAMODB_RESOURCE is None


def test_repeated_readings_only_writes_reuse_one_resource(stack, monkeypatch):
    _, _, writer = stack
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "patient-monitoring-test-ingest")
    base = _base_time()
    tables = {"patients": PATIENTS_TABLE, "readings": READINGS_TABLE}
    calls = count_dynamodb_resources(monkeypatch)

    written = [
        writer.write_reading(tables, reading)
        for reading in _validated(_reading(index, base) for index in range(1, 9))
    ]

    assert written == [True] * 8
    assert len(calls) == 1
    assert writer._DYNAMODB_RESOURCE is not None


def test_repeated_integrated_writes_reuse_one_resource(stack, monkeypatch):
    _, _, writer = stack
    from ingest import integrated_writer

    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "patient-monitoring-test-ingest")
    base = _base_time()
    tables = {
        "patients": PATIENTS_TABLE,
        "readings": READINGS_TABLE,
        "alerts": ALERTS_TABLE,
    }
    calls = count_dynamodb_resources(monkeypatch)

    written = [
        integrated_writer.write_reading(tables, reading)
        for reading in _validated(_reading(index, base) for index in range(1, 9))
    ]

    assert written == [True] * 8
    assert len(calls) == 1
    assert writer._DYNAMODB_RESOURCE is not None


def test_successive_handler_invocations_share_the_warm_resource(stack, monkeypatch):
    _, handler, writer = stack
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "patient-monitoring-test-ingest")
    base = _base_time()
    calls = count_dynamodb_resources(monkeypatch)

    accepted = 0
    for batch in range(3):
        event = {"body": json.dumps({"readings": [
            _reading(batch * 3 + offset, base) for offset in range(1, 4)
        ]})}
        response = handler.lambda_handler(event, None)
        assert response["statusCode"] == 200, response
        accepted += json.loads(response["body"])["accepted"]

    assert accepted == 9
    # Nine readings across three invocations, one resource for all of them.
    assert len(calls) == 1
