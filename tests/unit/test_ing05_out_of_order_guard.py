"""Acceptance tests for ING-05: out-of-order guard on the patients update.

Derived from docs/architecture.md section 2.5 and 13, docs/table-design.md
(patients UpdateItem is conditional on a later timestamp) and docs/api.md
(POST /readings counts). DynamoDB is mocked with moto and credentials are
fake, so nothing can reach real AWS.

Out of scope: the structured log line (ING-06).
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

PATIENTS_TABLE = "ing05-patients"
READINGS_TABLE = "ing05-readings"

_NOW = datetime.now(timezone.utc).replace(microsecond=0)


def iso_z(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def make_reading(index=0, patient="P001", age=None, **overrides):
    """index makes the reading_id unique; age is seconds before _NOW (default index)."""
    age = index if age is None else age
    reading = {
        "reading_id": "r-%032x" % (0x5a5000 + index),
        "patient_id": patient,
        "device_id": f"DEV-{patient}-01",
        "timestamp": iso_z(_NOW - timedelta(seconds=age)),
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


def patient_item(aws, patient_id="P001"):
    return aws.Table(PATIENTS_TABLE).get_item(Key={"patient_id": patient_id}).get("Item")


# ------------------------------------------------------------ ordering


def test_newer_then_older_keeps_both_in_history_and_patient_on_newer(modules, aws):
    newer = make_reading(0, heart_rate=90)
    older = make_reading(1, heart_rate=60)
    assert counts(post(modules, newer)) == (1, 0, 0)
    response = post(modules, older)
    assert response["statusCode"] == 200
    assert counts(response) == (1, 0, 0)  # stored, so accepted; not an error
    assert len(readings_items(aws)) == 2
    patient = patient_item(aws)
    assert patient["latest_reading_id"] == newer["reading_id"]
    assert patient["latest_reading_at"] == newer["timestamp"]
    assert patient["heart_rate"] == 90


def test_older_then_newer_updates_patient(modules, aws):
    post(modules, make_reading(1, heart_rate=60))
    newer = make_reading(0, heart_rate=90)
    post(modules, newer)
    patient = patient_item(aws)
    assert patient["latest_reading_id"] == newer["reading_id"]
    assert patient["heart_rate"] == 90


def test_reverse_order_batch_ends_on_newest(modules, aws):
    # Newest first in array order: the oldest reading is processed last.
    batch = [make_reading(3, age=0), make_reading(2, age=1), make_reading(1, age=2)]
    assert batch[0]["timestamp"] > batch[-1]["timestamp"]
    assert counts(post(modules, *batch)) == (3, 0, 0)
    assert len(readings_items(aws)) == 3
    assert patient_item(aws)["latest_reading_id"] == batch[0]["reading_id"]


def test_ascending_batch_also_ends_on_newest(modules, aws):
    batch = sorted(
        [make_reading(1, age=2), make_reading(2, age=1), make_reading(3, age=0)],
        key=lambda r: r["timestamp"],
    )
    assert counts(post(modules, *batch)) == (3, 0, 0)
    assert patient_item(aws)["latest_reading_id"] == batch[-1]["reading_id"]


def test_late_reading_does_not_touch_patient_item(modules, aws):
    post(modules, make_reading(0))
    before = patient_item(aws)
    post(modules, make_reading(5, heart_rate=40))
    assert patient_item(aws) == before


def test_patients_are_guarded_independently(modules, aws):
    post(modules, make_reading(0, "P001", age=0))
    post(modules, make_reading(1, "P002", age=10))  # old, but P002 has no state yet
    assert patient_item(aws, "P002")["latest_reading_id"] == make_reading(1, "P002")["reading_id"]


def test_first_reading_for_patient_without_latest_reading_at_applies(modules, aws):
    aws.Table(PATIENTS_TABLE).put_item(
        Item={"patient_id": "P001", "status": "normal",
              "consecutive_abnormal": 0, "consecutive_normal": 4}
    )
    reading = make_reading(0)
    post(modules, reading)
    patient = patient_item(aws)
    assert patient["latest_reading_id"] == reading["reading_id"]
    assert patient["status"] == "normal"
    assert patient["consecutive_normal"] == 4


def test_guarded_update_keeps_alr_attributes(modules, aws):
    aws.Table(PATIENTS_TABLE).put_item(
        Item={"patient_id": "P001", "status": "critical", "consecutive_abnormal": 3,
              "consecutive_normal": 0, "latest_reading_at": iso_z(_NOW - timedelta(seconds=9))}
    )
    post(modules, make_reading(0))
    patient = patient_item(aws)
    assert (patient["status"], patient["consecutive_abnormal"]) == ("critical", 3)


# ------------------------------------------------------ same timestamp


def test_same_timestamp_resend_does_not_regress_patient(modules, aws):
    first = make_reading(0, heart_rate=72)
    post(modules, first)
    again = make_reading(0, heart_rate=140)  # same reading_id and timestamp
    assert counts(post(modules, again)) == (0, 0, 1)
    assert patient_item(aws)["heart_rate"] == 72
    assert len(readings_items(aws)) == 1


def test_equal_timestamp_is_not_strictly_newer(modules, aws):
    """The guard is strict: an equal timestamp must not apply (section 2.5)."""
    first = make_reading(0, heart_rate=72)
    # Seed patient state at the same timestamp but a different reading_id.
    aws.Table(PATIENTS_TABLE).put_item(
        Item={"patient_id": "P001", "latest_reading_at": first["timestamp"],
              "latest_reading_id": "r-" + "0" * 32, "heart_rate": 55}
    )
    post(modules, first)  # stored in readings (new key) but patients not newer
    patient = patient_item(aws)
    assert patient["heart_rate"] == 55
    assert patient["latest_reading_id"] == "r-" + "0" * 32
    assert len(readings_items(aws)) == 1


def test_resend_of_older_duplicate_does_not_regress_patient(modules, aws):
    older = make_reading(1)
    newer = make_reading(0)
    post(modules, older)
    post(modules, newer)
    assert counts(post(modules, older)) == (0, 0, 1)
    assert patient_item(aws)["latest_reading_id"] == newer["reading_id"]


# ------------------------------------------------------ retry-gap repair


def seed_legacy_history(modules, aws, reading):
    """Represent a row left by an earlier two-step writer after a failed update."""
    _, writer = modules
    from ingest import validation
    valid, errors = validation.validate_batch(json.dumps({"readings": [reading]}))
    assert not errors
    aws.Table(READINGS_TABLE).put_item(Item=writer.build_reading_item(valid[0]))


def test_retry_repairs_from_stored_values_not_changed_request(modules, aws):
    original = make_reading(0, heart_rate=101)
    seed_legacy_history(modules, aws, original)
    changed_retry = make_reading(0, heart_rate=150)
    response = post(modules, changed_retry)
    assert response["statusCode"] == 200
    assert counts(response) == (0, 0, 1)
    patient = patient_item(aws)
    assert patient["latest_reading_id"] == original["reading_id"]
    assert patient["heart_rate"] == 101
    assert readings_items(aws)[0]["heart_rate"] == 101


def test_equal_timestamp_retry_does_not_overwrite_current_state(modules, aws):
    original = make_reading(0, heart_rate=101)
    seed_legacy_history(modules, aws, original)
    aws.Table(PATIENTS_TABLE).put_item(Item={
        "patient_id": "P001", "latest_reading_at": original["timestamp"],
        "latest_reading_id": original["reading_id"], "heart_rate": 150,
    })
    assert counts(post(modules, make_reading(0, heart_rate=160))) == (0, 0, 1)
    assert patient_item(aws)["heart_rate"] == 150


def test_retry_repair_failure_still_surfaces_as_500(modules, aws, monkeypatch):
    reading = make_reading(0)
    seed_legacy_history(modules, aws, reading)
    _, writer = modules
    real_resource = boto3.resource

    class Table:
        def update_item(self, **kwargs):
            raise ClientError(
                {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "repair failed"}},
                "UpdateItem",
            )

    class Resource:
        def __init__(self):
            self._resource = real_resource("dynamodb")
            self.meta = self._resource.meta

        def Table(self, name):
            return Table() if name == PATIENTS_TABLE else self._resource.Table(name)

    monkeypatch.setattr(writer.boto3, "resource", lambda *args, **kwargs: Resource())
    assert post(modules, reading)["statusCode"] == 500
    assert len(readings_items(aws)) == 1
    assert patient_item(aws) is None


def test_retry_of_already_applied_reading_is_harmless(modules, aws):
    reading = make_reading(0)
    post(modules, reading)
    before = patient_item(aws)
    assert counts(post(modules, reading)) == (0, 0, 1)
    assert patient_item(aws) == before
    assert len(readings_items(aws)) == 1


def test_write_reading_returns_true_for_late_reading_false_for_duplicate(modules):
    _, writer = modules
    from ingest import validation
    tables = {"patients": PATIENTS_TABLE, "readings": READINGS_TABLE}
    valid, errors = validation.validate_batch(
        json.dumps({"readings": [make_reading(0), make_reading(3)]})
    )
    assert not errors
    assert writer.write_reading(tables, valid[0]) is True
    assert writer.write_reading(tables, valid[1]) is True  # late: stored
    assert writer.write_reading(tables, valid[1]) is False


# ------------------------------------------------------ key collisions


def test_different_reading_on_colliding_key_does_not_update_patient(modules, aws):
    stored = make_reading(0, heart_rate=72)
    post(modules, stored)
    # Simulate patient state being behind/absent so any stray update would show.
    aws.Table(PATIENTS_TABLE).delete_item(Key={"patient_id": "P001"})

    other = make_reading(7, age=0, heart_rate=150)  # same timestamp, different id
    assert other["timestamp"] == stored["timestamp"]
    assert counts(post(modules, other)) == (0, 1, 0)
    assert patient_item(aws) is None
    items = readings_items(aws)
    assert len(items) == 1 and items[0]["reading_id"] == stored["reading_id"]


# ------------------------------------------------------------ source guard


def test_source_uses_conditions_not_read_then_write():
    source = (SRC_PATH / "ingest" / "writer.py").read_text(encoding="utf-8")
    assert "latest_reading_at" in source and "ConditionExpression" in source
    assert "attribute_not_exists(latest_reading_at)" in source
    assert "latest_reading_at <" in source  # strictly newer
    # The writer remains condition-based; state reads are isolated in alert_pipeline.
    assert "get_item" not in source and "GetItem" not in source
    assert "ReturnValues=" not in source
    assert ".scan(" not in source and ".query(" not in source
