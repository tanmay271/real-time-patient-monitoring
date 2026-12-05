"""Acceptance tests for ING-03: Decimal conversion, write to readings, update patients.

Derived from docs/architecture.md section 8 (ING-03) and section 13 (DynamoDB,
Timestamps, Error envelope), docs/table-design.md (item shapes, TTL on
readings) and docs/api.md (POST /readings). DynamoDB is mocked with moto and
credentials are fake, so nothing can reach real AWS.

Out of scope here: the conditional write on reading_id (ING-04), the
out-of-order guard (ING-05), response counts and the log line (ING-06).
"""
import importlib
import json
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import boto3
from boto3.dynamodb.conditions import Key
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_PATH = REPO_ROOT / "src"
TEMPLATE_PATH = REPO_ROOT / "infra" / "template.yaml"

PATIENTS_TABLE = "ing03-patients"
READINGS_TABLE = "ing03-readings"
RETENTION_SECONDS = 604800  # 7 days, docs/table-design.md "TTL on readings"

READING_ITEM_KEYS = {
    "patient_id", "reading_time", "reading_id", "device_id", "heart_rate",
    "spo2", "temperature_c", "systolic_bp", "diastolic_bp", "expires_at",
}
VITALS = ("heart_rate", "spo2", "temperature_c", "systolic_bp", "diastolic_bp")
PATIENT_UPDATED_KEYS = {
    "patient_id", "device_id", "latest_reading_at", "latest_reading_id", *VITALS,
}


def iso_z(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


_NOW = datetime.now(timezone.utc).replace(microsecond=0)


def make_reading(index=0, patient="P001", **overrides):
    reading = {
        "reading_id": "r-%032x" % (0xabc000 + index),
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


def epoch(timestamp):
    return int(
        datetime.strptime(timestamp, "%Y-%m-%dT%H:%M:%SZ")
        .replace(tzinfo=timezone.utc)
        .timestamp()
    )


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("PATIENTS_TABLE", PATIENTS_TABLE)
    monkeypatch.setenv("READINGS_TABLE", READINGS_TABLE)
    monkeypatch.delenv("AWS_PROFILE", raising=False)


@pytest.fixture
def aws(env):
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
    event = {"body": json.dumps({"readings": list(readings)})}
    return handler.lambda_handler(event, None)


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


def numbers_in(item):
    return {k: v for k, v in item.items() if not isinstance(v, str)}


# ------------------------------------------------------- readings table


def test_valid_reading_is_written_with_the_documented_shape(modules, aws):
    reading = make_reading()
    response = post(modules, reading)
    assert response["statusCode"] == 200
    items = readings_items(aws)
    assert len(items) == 1
    item = items[0]
    assert set(item) == READING_ITEM_KEYS
    assert item["patient_id"] == "P001"
    assert item["reading_time"] == reading["timestamp"]
    assert "timestamp" not in item
    assert item["reading_id"] == reading["reading_id"]
    assert item["device_id"] == "DEV-P001-01"
    assert item["heart_rate"] == 72
    assert item["spo2"] == 98
    assert item["temperature_c"] == Decimal("36.7")
    assert item["systolic_bp"] == 118
    assert item["diastolic_bp"] == 76


def test_expires_at_is_reading_time_plus_seven_days_in_epoch_seconds(modules, aws):
    reading = make_reading(timestamp="2026-11-17T14:22:03Z")
    # Pin the docs example: 1794925323 + 604800 == 1795530123.
    assert epoch("2026-11-17T14:22:03Z") + RETENTION_SECONDS == 1795530123
    reading["temperature_c"] = Decimal("36.7")  # as validate_batch yields it
    _, writer = modules
    item = writer.build_reading_item(reading)
    assert item["expires_at"] == Decimal(1795530123)
    assert writer.RETENTION_SECONDS == RETENTION_SECONDS


def test_expires_at_is_stored_for_every_written_reading(modules, aws):
    batch = [make_reading(i, timestamp=iso_z(_NOW - timedelta(seconds=i))) for i in range(3)]
    post(modules, *batch)
    for item in readings_items(aws):
        assert item["expires_at"] == epoch(item["reading_time"]) + RETENTION_SECONDS
        assert item["expires_at"] == int(item["expires_at"])


def test_every_batch_reading_is_written_in_its_own_partition(modules, aws):
    batch = [
        make_reading(0, "P001"), make_reading(1, "P002"), make_reading(2, "P003"),
    ]
    assert json.loads(post(modules, *batch)["body"])["accepted"] == 3
    assert {i["patient_id"] for i in readings_items(aws)} == {"P001", "P002", "P003"}


# ---------------------------------------------------------- Decimal types


def reading_as_validated(modules, reading):
    _, writer = modules
    validation = importlib.import_module("ingest.validation")
    valid, errors = validation.validate_batch(json.dumps({"readings": [reading]}))
    assert not errors
    return valid[0]


def test_built_items_contain_only_decimals_and_strings(modules):
    _, writer = modules
    validated = reading_as_validated(modules, make_reading())
    item = writer.build_reading_item(validated)
    for key, value in item.items():
        assert not isinstance(value, float), key
        assert not isinstance(value, bool), key
        assert isinstance(value, (str, Decimal)), key
    for vital in VITALS:
        assert type(item[vital]) is Decimal, vital
    assert type(item["expires_at"]) is Decimal


def test_to_decimal_converts_ints_and_keeps_decimals_exact(modules):
    _, writer = modules
    assert type(writer.to_decimal(72)) is Decimal
    assert writer.to_decimal(72) == Decimal("72")
    exact = Decimal("36.7")
    assert writer.to_decimal(exact) == exact
    assert str(writer.to_decimal(exact)) == "36.7"


def test_to_decimal_never_goes_through_a_float(modules):
    _, writer = modules
    assert str(writer.to_decimal(Decimal("38.0"))) == "38.0"
    with pytest.raises(TypeError):
        writer.to_decimal(36.7)  # a float reaching here is a bug upstream
    with pytest.raises(TypeError):
        writer.to_decimal(True)


def test_float_literal_in_body_is_stored_exactly_without_float_artifacts(modules, aws):
    handler, _ = modules
    body = (
        '{"readings":[{"reading_id":"r-%032x","patient_id":"P002","device_id":"DEV-P002-01",'
        '"timestamp":"%s","heart_rate":118,"spo2":92,"temperature_c":38.1,'
        '"systolic_bp":142,"diastolic_bp":91}]}' % (0xdd01, iso_z(_NOW))
    )
    assert handler.lambda_handler({"body": body}, None)["statusCode"] == 200
    assert readings_items(aws)[0]["temperature_c"] == Decimal("38.1")
    assert patient_item(aws, "P002")["temperature_c"] == Decimal("38.1")


# ---------------------------------------------------------- patients table


def test_patient_item_is_updated_with_identity_and_five_vitals(modules, aws):
    reading = make_reading(0, "P002", heart_rate=118, spo2=92,
                           temperature_c=37.2, systolic_bp=142, diastolic_bp=91)
    post(modules, reading)
    item = patient_item(aws, "P002")
    assert set(item) == PATIENT_UPDATED_KEYS
    assert item["device_id"] == "DEV-P002-01"
    assert item["latest_reading_at"] == reading["timestamp"]
    assert item["latest_reading_id"] == reading["reading_id"]
    assert item["heart_rate"] == 118
    assert item["spo2"] == 92
    assert item["temperature_c"] == Decimal("37.2")
    assert item["systolic_bp"] == 142
    assert item["diastolic_bp"] == 91
    assert patient_item(aws, "P001") is None
    for key in VITALS:
        assert type(item[key]) is Decimal


def test_patient_update_leaves_alert_state_attributes_untouched(modules, aws):
    aws.Table(PATIENTS_TABLE).put_item(Item={
        "patient_id": "P001", "device_id": "DEV-P001-01",
        "latest_reading_at": "2020-01-01T00:00:00Z", "latest_reading_id": "r-old",
        "heart_rate": 60, "spo2": 99, "temperature_c": Decimal("36.0"),
        "systolic_bp": 110, "diastolic_bp": 70,
        "status": "critical", "consecutive_abnormal": Decimal(3),
        "consecutive_normal": Decimal(0),
    })
    reading = make_reading(0, "P001", heart_rate=75)
    post(modules, reading)
    item = patient_item(aws, "P001")
    assert item["status"] == "critical"
    assert item["consecutive_abnormal"] == 3
    assert item["consecutive_normal"] == 0
    assert item["heart_rate"] == 75
    assert item["latest_reading_id"] == reading["reading_id"]


def test_new_patient_item_gets_no_alert_state_attributes(modules, aws):
    post(modules, make_reading(0, "P003"))
    item = patient_item(aws, "P003")
    for key in ("status", "consecutive_abnormal", "consecutive_normal"):
        assert key not in item


def test_same_patient_twice_in_a_batch_is_applied_in_array_order(modules, aws):
    first = make_reading(1, "P001", heart_rate=70)
    second = make_reading(0, "P001", heart_rate=80)
    post(modules, first, second)
    assert len(readings_items(aws)) == 2
    assert patient_item(aws, "P001")["latest_reading_id"] == second["reading_id"]
    assert patient_item(aws, "P001")["heart_rate"] == 80


def test_same_second_collision_rejects_only_distinct_reading(modules, aws):
    first = make_reading(0, "P001", heart_rate=72)
    other = make_reading(1, "P001", timestamp=first["timestamp"], heart_rate=80)
    response = post(modules, first, other)
    body = json.loads(response["body"])
    assert response["statusCode"] == 200
    assert (body["accepted"], body["rejected"], body["duplicate"]) == (1, 1, 0)
    assert body["errors"] == [{
        "index": 1,
        "code": "READING_TIME_CONFLICT",
        "message": "a reading already exists for this patient and timestamp",
    }]
    assert [item["reading_id"] for item in readings_items(aws)] == [first["reading_id"]]
    assert patient_item(aws, "P001")["heart_rate"] == 72


def test_exact_retry_counts_duplicate_without_rewriting_history(modules, aws):
    reading = make_reading(0, "P001", heart_rate=72)
    assert json.loads(post(modules, reading)["body"])["accepted"] == 1
    before = readings_items(aws)[0]
    changed_retry = dict(reading, heart_rate=140)
    body = json.loads(post(modules, changed_retry)["body"])
    assert (body["accepted"], body["rejected"], body["duplicate"]) == (0, 0, 1)
    assert readings_items(aws) == [before]
    assert patient_item(aws, "P001")["heart_rate"] == 72


def test_transaction_conflict_retries_and_keeps_newest_state(modules, aws, monkeypatch):
    _, writer = modules
    resource = boto3.resource("dynamodb", region_name="us-east-1")
    attempts = []
    waits = []

    class Client:
        def transact_write_items(self, **kwargs):
            attempts.append(kwargs)
            if len(attempts) == 1:
                raise ClientError({
                    "Error": {"Code": "TransactionCanceledException", "Message": "conflict"},
                    "CancellationReasons": [
                        {"Code": "None"}, {"Code": "TransactionConflict"},
                    ],
                }, "TransactWriteItems")
            return resource.meta.client.transact_write_items(**kwargs)

    class Resource:
        def __init__(self):
            self.meta = type("Meta", (), {"client": Client()})()

        def Table(self, name):
            return resource.Table(name)

    monkeypatch.setattr(writer.boto3, "resource", lambda *args, **kwargs: Resource())
    monkeypatch.setattr(writer.time, "sleep", waits.append)
    reading = make_reading(0, "P001", heart_rate=91)
    response = post(modules, reading)
    assert json.loads(response["body"])["accepted"] == 1
    assert len(attempts) == 2
    assert len(waits) == 1 and 0 < waits[0] <= 0.025
    assert readings_items(aws)[0]["reading_id"] == reading["reading_id"]
    assert patient_item(aws, "P001")["heart_rate"] == 91


def test_transaction_conflict_retry_is_bounded(modules, aws, monkeypatch):
    _, writer = modules
    attempts = []
    waits = []

    class Client:
        def transact_write_items(self, **kwargs):
            attempts.append(kwargs)
            raise ClientError({
                "Error": {"Code": "TransactionCanceledException", "Message": "conflict"},
                "CancellationReasons": [
                    {"Code": "None"}, {"Code": "TransactionConflict"},
                ],
            }, "TransactWriteItems")

    class Resource:
        def __init__(self):
            self.meta = type("Meta", (), {"client": Client()})()

    monkeypatch.setattr(writer.boto3, "resource", lambda *args, **kwargs: Resource())
    monkeypatch.setattr(writer.time, "sleep", waits.append)
    response = post(modules, make_reading(0, "P001"))
    assert_internal_error(response)
    assert len(attempts) == 4 and len(waits) == 3
    assert readings_items(aws) == []
    assert patient_item(aws, "P001") is None


def test_older_reading_stays_in_history_without_regressing_patient(modules, aws):
    newer = make_reading(0, "P001", heart_rate=90)
    older = make_reading(1, "P001", heart_rate=60)
    assert json.loads(post(modules, newer, older)["body"])["accepted"] == 2
    assert len(readings_items(aws)) == 2
    patient = patient_item(aws, "P001")
    assert patient["latest_reading_id"] == newer["reading_id"]
    assert patient["heart_rate"] == 90


def test_collision_error_uses_original_batch_index(modules):
    first = make_reading(0, "P001")
    invalid = make_reading(2, "P002", spo2=101)
    other = make_reading(1, "P001", timestamp=first["timestamp"])
    body = json.loads(post(modules, first, invalid, other)["body"])
    assert [error["index"] for error in body["errors"]] == [1, 2]
    assert body["accepted"] == 1 and body["rejected"] == 2


# ----------------------------------------------------- invalid not written


def test_invalid_readings_are_not_written_but_valid_ones_are(modules, aws):
    good = make_reading(0, "P001")
    bad = make_reading(1, "P002", spo2=101)
    also_good = make_reading(2, "P003")
    body = json.loads(post(modules, good, bad, also_good)["body"])
    assert body == {
        "accepted": 2, "rejected": 1, "duplicate": 0,
        "errors": [{"index": 1, "code": "INVALID_READING",
                    "message": "readings[1].spo2 must be between 50 and 100"}],
    }
    assert {i["patient_id"] for i in readings_items(aws)} == {"P001", "P003"}
    assert patient_item(aws, "P002") is None


def test_malformed_batch_writes_nothing(modules, aws):
    handler, _ = modules
    response = handler.lambda_handler({"body": "{not json"}, None)
    assert response["statusCode"] == 400
    assert readings_items(aws) == []
    assert all(patient_item(aws, patient_id) is None for patient_id in ("P001", "P002", "P003"))


def test_response_shape_is_unchanged_for_a_fully_valid_batch(modules):
    response = post(modules, make_reading(0), make_reading(1, "P002"))
    assert response["statusCode"] == 200
    assert response["headers"]["Content-Type"] == "application/json"
    assert json.loads(response["body"]) == {
        "accepted": 2, "rejected": 0, "duplicate": 0, "errors": [],
    }


# ------------------------------------------------------ failure envelope


def assert_internal_error(response, *forbidden):
    assert response["statusCode"] == 500
    assert response["headers"]["Content-Type"] == "application/json"
    body = json.loads(response["body"])
    assert body == {"error": {"code": "INTERNAL_ERROR", "message": "unexpected failure"}}
    for text in forbidden:
        assert text not in response["body"]


def test_missing_readings_table_returns_the_500_envelope(modules, aws):
    aws.Table(READINGS_TABLE).delete()
    reading = make_reading(0, "P001")
    response = post(modules, reading)
    assert_internal_error(
        response, READINGS_TABLE, PATIENTS_TABLE, "ResourceNotFound",
        reading["reading_id"], "P001", "arn:",
    )


def test_missing_patients_table_returns_the_500_envelope(modules, aws):
    aws.Table(PATIENTS_TABLE).delete()
    reading = make_reading(0, "P001")
    response = post(modules, reading)
    assert_internal_error(response, PATIENTS_TABLE, READINGS_TABLE, "ResourceNotFound")
    assert readings_items(aws) == []
    aws.create_table(
        TableName=PATIENTS_TABLE,
        BillingMode="PAY_PER_REQUEST",
        KeySchema=[{"AttributeName": "patient_id", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "patient_id", "AttributeType": "S"}],
    )
    assert json.loads(post(modules, reading)["body"])["accepted"] == 1
    assert len(readings_items(aws)) == 1


def test_dynamodb_client_error_does_not_leak_message_or_data(modules, monkeypatch, capsys):
    _, writer = modules
    marker = "SECRET-DDB-MESSAGE-patient-P001-hr-72"

    def boom(*args, **kwargs):
        raise ClientError(
            {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": marker}},
            "PutItem",
        )

    monkeypatch.setattr(writer, "write_reading", boom)
    response = post(modules, make_reading(0, "P001"))
    assert_internal_error(response, marker, "ProvisionedThroughput", "P001")
    logged = capsys.readouterr().out
    assert marker not in logged
    assert "P001" not in logged


# ------------------------------------------------- scope and infra guards


def test_handler_has_no_float_literals_or_float_calls():
    import ast
    for name in ("writer.py", "handler.py"):
        tree = ast.parse((SRC_PATH / "ingest" / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant):
                assert not isinstance(node.value, float), name
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id != "float", name


def test_update_expression_never_names_alert_state_attributes():
    import ast
    tree = ast.parse((SRC_PATH / "ingest" / "writer.py").read_text(encoding="utf-8"))
    strings = []
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(body, list) and body and isinstance(body[0], ast.Expr) \
                and isinstance(body[0].value, ast.Constant):
            body[0].value.value = ""  # blank docstrings; only executable code counts
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            strings.append(node.value)
        elif isinstance(node, ast.Name):
            strings.append(node.id)
    # Debounce counters are now integrated by Issue #142, but lifecycle status
    # remains owned by ALR-05 and must not be changed by ingestion.
    for name in ("status",):
        assert not any(name in s for s in strings)


def test_ingest_role_grants_writes_on_the_intended_tables():
    text = TEMPLATE_PATH.read_text(encoding="utf-8")
    role = text.split("  IngestRole:")[1].split("  IngestFunction:")[0]

    assert "dynamodb:PutItem" in role
    assert "ReadingsTable.Arn" in role
    assert "dynamodb:UpdateItem" in role
    assert "PatientsTable.Arn" in role