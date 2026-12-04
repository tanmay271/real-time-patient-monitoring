"""Acceptance tests for ING-04: idempotency via conditional write on reading_id.

Derived from docs/architecture.md section 2.5 and 13, docs/table-design.md
(readings: attribute_not_exists scope note) and docs/api.md (POST /readings:
accepted + rejected + duplicate == submitted). DynamoDB is mocked with moto and
credentials are fake, so nothing can reach real AWS.

Out of scope: the structured log line (ING-06), the out-of-order guard (ING-05).
"""
import importlib
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import boto3
from boto3.dynamodb.conditions import Key
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

SRC_PATH = Path(__file__).resolve().parents[2] / "src"

PATIENTS_TABLE = "ing04-patients"
READINGS_TABLE = "ing04-readings"

_NOW = datetime.now(timezone.utc).replace(microsecond=0)


def iso_z(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def make_reading(index=0, patient="P001", **overrides):
    reading = {
        "reading_id": "r-%032x" % (0xdef000 + index),
        "patient_id": patient,
        "device_id": f"DEV-{patient}-01",
        "timestamp": iso_z(_NOW - timedelta(seconds=index)),
        "heart_rate": 72,
        "spo2": 98,
        "temperature_c": 36.7,
        "systolic_bp": 118,
        "diastolic_bp": 76,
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
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    with mock_aws():
        db = boto3.resource("dynamodb", region_name="us-east-1")
        db.create_table(
            TableName=PATIENTS_TABLE,
            BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "patient_id", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "patient_id", "AttributeType": "S"}],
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
        yield db


@pytest.fixture
def modules(monkeypatch, aws):
    monkeypatch.syspath_prepend(str(SRC_PATH))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    names = ("ingest.handler", "ingest.validation", "ingest.writer", "ingest")
    for name in names:
        sys.modules.pop(name, None)
    handler = importlib.import_module("ingest.handler")
    writer = importlib.import_module("ingest.writer")
    yield handler, writer
    for name in names:
        sys.modules.pop(name, None)


def post(modules, *readings):
    handler, _ = modules
    return handler.lambda_handler({"body": json.dumps({"readings": list(readings)})}, None)


def counts(response):
    body = json.loads(response["body"])
    return body["accepted"], body["rejected"], body["duplicate"]


def readings_items(aws):
    return [
        item
        for patient_id in ("P001", "P002", "P003")
        for item in aws.Table(READINGS_TABLE).query(
            KeyConditionExpression=Key("patient_id").eq(patient_id)
        )["Items"]
    ]


def patient_item(aws, patient_id):
    return aws.Table(PATIENTS_TABLE).get_item(Key={"patient_id": patient_id}).get("Item")


# ------------------------------------------------------------ duplicates


def test_same_reading_sent_twice_is_stored_once_and_patient_updated_once(
    modules, aws
):
    reading = make_reading()
    assert post(modules, reading)["statusCode"] == 200
    before = patient_item(aws, "P001")
    assert post(modules, reading)["statusCode"] == 200
    assert len(readings_items(aws)) == 1
    assert patient_item(aws, "P001") == before


def test_duplicate_does_not_overwrite_stored_reading_or_patient(modules, aws):
    original = make_reading(heart_rate=72)
    post(modules, original)
    changed = make_reading(heart_rate=140)  # same reading_id and timestamp
    post(modules, changed)
    assert readings_items(aws)[0]["heart_rate"] == 72
    assert patient_item(aws, "P001")["heart_rate"] == 72


def test_resending_a_batch_returns_accepted_zero_duplicate_n(modules, aws):
    batch = [make_reading(0, "P001"), make_reading(1, "P002"), make_reading(2, "P003")]
    assert counts(post(modules, *batch)) == (3, 0, 0)
    response = post(modules, *batch)
    assert response["statusCode"] == 200
    assert json.loads(response["body"]) == {
        "accepted": 0, "rejected": 0, "duplicate": 3, "errors": [],
    }
    assert len(readings_items(aws)) == 3


def test_counts_sum_to_submitted_with_new_duplicate_and_invalid(modules, aws):
    old = make_reading(0, "P001")
    post(modules, old)
    batch = [old, make_reading(1, "P002"), make_reading(2, "P003", spo2=101)]
    body = json.loads(post(modules, *batch)["body"])
    assert (body["accepted"], body["rejected"], body["duplicate"]) == (1, 1, 1)
    assert body["errors"][0]["index"] == 2
    assert body["accepted"] + body["rejected"] + body["duplicate"] == len(batch)


def test_duplicate_inside_one_batch_counts_once_as_duplicate(modules, aws):
    reading = make_reading()
    assert counts(post(modules, reading, reading)) == (1, 0, 1)
    assert len(readings_items(aws)) == 1
    assert patient_item(aws, "P001")["latest_reading_id"] == reading["reading_id"]


def test_write_reading_returns_true_then_false(modules):
    _, writer = modules
    from ingest import validation
    valid, errors = validation.validate_batch(json.dumps({"readings": [make_reading()]}))
    assert not errors
    tables = {"patients": PATIENTS_TABLE, "readings": READINGS_TABLE}
    assert writer.write_reading(tables, valid[0]) is True
    assert writer.write_reading(tables, valid[0]) is False


# ------------------------------------------------------------ new readings


def test_different_reading_at_new_timestamp_is_still_written(modules, aws):
    first = make_reading(1)
    second = make_reading(0, heart_rate=80)
    post(modules, first)
    assert counts(post(modules, second)) == (1, 0, 0)
    assert len(readings_items(aws)) == 2
    assert patient_item(aws, "P001")["latest_reading_id"] == second["reading_id"]


def test_reading_id_reused_at_another_timestamp_is_written(modules, aws):
    # docs/table-design.md: the condition guards only the exact
    # (patient_id, reading_time) key, not reading_id across the table.
    post(modules, make_reading(0))
    other = make_reading(1, reading_id=make_reading(0)["reading_id"])
    assert counts(post(modules, other)) == (1, 0, 0)
    assert len(readings_items(aws)) == 2


# ------------------------------------------------------- partial failure


def test_batch_retried_after_partial_failure_has_no_double_writes(
    modules, aws, monkeypatch
):
    _, writer = modules
    batch = [make_reading(0, "P001"), make_reading(1, "P002"), make_reading(2, "P003")]
    real = writer.build_reading_item
    state = {"fail": True}

    def flaky(reading):
        if state["fail"] and reading["reading_id"] == batch[1]["reading_id"]:
            raise ClientError(
                {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "x"}},
                "PutItem",
            )
        return real(reading)

    monkeypatch.setattr(writer, "build_reading_item", flaky)
    assert post(modules, *batch)["statusCode"] == 500
    assert len(readings_items(aws)) == 1

    state["fail"] = False
    response = post(modules, *batch)
    assert response["statusCode"] == 200
    assert counts(response) == (2, 0, 1)
    assert len(readings_items(aws)) == 3
    assert all(patient_item(aws, r["patient_id"])["latest_reading_id"] == r["reading_id"] for r in batch)


def test_failed_patient_write_leaves_no_history_and_retry_accepts(modules, aws):
    reading = make_reading()
    aws.Table(PATIENTS_TABLE).delete()
    assert_internal_error(post(modules, reading), PATIENTS_TABLE)
    assert readings_items(aws) == []
    aws.create_table(
        TableName=PATIENTS_TABLE,
        BillingMode="PAY_PER_REQUEST",
        KeySchema=[{"AttributeName": "patient_id", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "patient_id", "AttributeType": "S"}],
    )
    assert counts(post(modules, reading)) == (1, 0, 0)
    assert len(readings_items(aws)) == 1
    assert patient_item(aws, "P001")["latest_reading_id"] == reading["reading_id"]


def test_mixed_transaction_failure_is_not_reported_as_duplicate(modules, aws, monkeypatch):
    _, writer = modules
    reading = make_reading()
    real_resource = boto3.resource

    class Client:
        def transact_write_items(self, **kwargs):
            raise ClientError({
                "Error": {"Code": "TransactionCanceledException", "Message": "write failed"},
                "CancellationReasons": [
                    {"Code": "ConditionalCheckFailed", "Item": {"reading_id": {"S": reading["reading_id"]}}},
                    {"Code": "ValidationError"},
                ],
            }, "TransactWriteItems")

    class Resource:
        def __init__(self):
            self.meta = type("Meta", (), {"client": Client()})()

        def Table(self, name):
            return real_resource("dynamodb").Table(name)

    monkeypatch.setattr(writer.boto3, "resource", lambda *args, **kwargs: Resource())
    assert_internal_error(post(modules, reading))
    assert readings_items(aws) == []


# ---------------------------------------------------------- other errors


def assert_internal_error(response, *forbidden):
    assert response["statusCode"] == 500
    body = json.loads(response["body"])
    assert body == {"error": {"code": "INTERNAL_ERROR", "message": "unexpected failure"}}
    for text in forbidden:
        assert text not in response["body"]


def test_missing_readings_table_still_returns_500(modules, aws):
    aws.Table(READINGS_TABLE).delete()
    assert_internal_error(post(modules, make_reading()), READINGS_TABLE, "ResourceNotFound")


# ------------------------------------------------------------ source guard


def test_put_uses_attribute_not_exists_reading_id():
    source = (SRC_PATH / "ingest" / "writer.py").read_text(encoding="utf-8")
    assert "attribute_not_exists(reading_id)" in source
    assert "transact_write_items" in source
