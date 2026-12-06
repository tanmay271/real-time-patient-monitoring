"""Exercise alert creation and recovery through the deployed ingestion entry point."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import boto3
import pytest
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError
from moto import mock_aws


@pytest.fixture
def stack(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "src"))
    for key in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("PATIENTS_TABLE", "alr05-patients")
    monkeypatch.setenv("READINGS_TABLE", "alr05-readings")
    monkeypatch.setenv("ALERTS_TABLE", "alr05-alerts")
    with mock_aws():
        db = boto3.resource("dynamodb", region_name="us-east-1")
        db.create_table(
            TableName="alr05-patients", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "patient_id", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "patient_id", "AttributeType": "S"}],
        )
        db.create_table(
            TableName="alr05-readings", BillingMode="PAY_PER_REQUEST",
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
            TableName="alr05-alerts", BillingMode="PAY_PER_REQUEST",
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
        from ingest.handler import lambda_handler

        yield db, lambda_handler


def _reading(index, base, spo2=98):
    return {
        "reading_id": f"r-{index:032x}",
        "patient_id": "P001",
        "device_id": "DEV-P001-01",
        "timestamp": (base + timedelta(seconds=index)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "heart_rate": 72,
        "spo2": spo2,
        "temperature_c": 36.7,
        "systolic_bp": 118,
        "diastolic_bp": 76,
    }


def _post(handler, *readings):
    response = handler({"body": json.dumps({"readings": list(readings)})}, None)
    assert response["statusCode"] == 200, response
    return json.loads(response["body"])


def _alerts(db):
    return db.Table("alr05-alerts").query(
        IndexName="GSI1",
        KeyConditionExpression=Key("patient_rule").eq("P001#low_spo2"),
    )["Items"]


def _patient(db):
    return db.Table("alr05-patients").get_item(
        Key={"patient_id": "P001"}, ConsistentRead=True
    )["Item"]


def test_ingestion_creates_one_alert_then_resolves_after_three_normal_readings(stack):
    db, handler = stack
    base = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=20)
    first = _reading(1, base, 90)
    second = _reading(2, base, 88)
    assert _post(handler, first)["accepted"] == 1
    assert _alerts(db) == []
    assert _post(handler, second)["accepted"] == 1
    rows = _alerts(db)
    assert len(rows) == 1
    assert rows[0]["status"] == "active"
    assert rows[0]["severity"] == "critical"
    assert _patient(db)["status"] == "critical"
    assert _patient(db)["consecutive_abnormal"] == Decimal(2)

    duplicate = _post(handler, second)
    assert (duplicate["accepted"], duplicate["duplicate"]) == (0, 1)
    assert len(_alerts(db)) == 1
    db.Table("alr05-alerts").update_item(
        Key={"alert_id": rows[0]["alert_id"]},
        UpdateExpression="SET #s = :ack, acknowledged_by = :actor, acknowledged_at = :at",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={
            ":ack": "acknowledged", ":actor": "user@example.com",
            ":at": "2026-12-05T15:00:00Z",
        },
    )
    for index in (3, 4):
        assert _post(handler, _reading(index, base))["accepted"] == 1
        assert _alerts(db)[0]["status"] == "acknowledged"
    assert _post(handler, _reading(5, base))["accepted"] == 1
    resolved = _alerts(db)[0]
    assert resolved["status"] == "resolved"
    assert resolved["acknowledged_by"] == "user@example.com"
    assert resolved["resolved_at"] is not None
    assert _patient(db)["consecutive_normal"] == Decimal(3)
    assert _patient(db)["status"] == "normal"


def test_late_reading_keeps_current_alert_state(stack):
    db, handler = stack
    base = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=20)
    assert _post(handler, _reading(2, base, 88))["accepted"] == 1
    current = _patient(db)
    assert _post(handler, _reading(1, base, 88))["accepted"] == 1
    assert _patient(db) == current
    assert _alerts(db) == []


def test_late_reading_uses_history_only_and_keeps_retry_semantics(stack, monkeypatch):
    db, handler = stack
    from ingest import integrated_writer, writer

    base = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=20)
    newer = _reading(5, base)
    older = _reading(1, base)
    assert _post(handler, newer)["accepted"] == 1
    current = _patient(db)

    def no_transaction(*args, **kwargs):
        raise AssertionError("late history must not update patient state")

    monkeypatch.setattr(integrated_writer, "_new_reading_transaction", no_transaction)
    monkeypatch.setattr(writer, "_transact_with_retry", no_transaction)
    assert _post(handler, older)["accepted"] == 1
    assert _post(handler, older)["duplicate"] == 1
    collision = dict(older, reading_id="r-" + "f" * 32)
    rejected = _post(handler, collision)
    assert rejected["rejected"] == 1
    assert rejected["errors"][0]["code"] == "READING_TIME_CONFLICT"
    assert _patient(db) == current
    history = db.Table("alr05-readings").query(
        KeyConditionExpression=Key("patient_id").eq("P001")
    )["Items"]
    assert len(history) == 2


def test_acknowledged_alert_is_not_recreated_during_the_same_episode(stack):
    db, handler = stack
    base = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=20)
    _post(handler, _reading(1, base, 90), _reading(2, base, 88))
    first = _alerts(db)[0]
    db.Table("alr05-alerts").update_item(
        Key={"alert_id": first["alert_id"]},
        UpdateExpression="SET #s = :ack",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":ack": "acknowledged"},
    )
    for index in (3, 4, 5):
        assert _post(handler, _reading(index, base, 87))["accepted"] == 1
    assert len(_alerts(db)) == 1
    assert _alerts(db)[0]["status"] == "acknowledged"


def test_normal_reading_interrupts_the_abnormal_streak(stack):
    db, handler = stack
    base = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=20)
    for index, spo2 in ((1, 88), (2, 98), (3, 88)):
        assert _post(handler, _reading(index, base, spo2))["accepted"] == 1
    assert _alerts(db) == []
    assert _patient(db)["consecutive_abnormal"] == Decimal(1)
    assert _post(handler, _reading(4, base, 88))["accepted"] == 1
    assert len(_alerts(db)) == 1


def test_alert_put_failure_does_not_store_reading_or_advance_patient(stack, monkeypatch):
    db, handler = stack
    from ingest import alert_store

    base = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=20)
    _post(handler, _reading(1, base, 88))
    before = _patient(db)
    original = alert_store.build_alert_item

    def collide(patient_id, episode_reading_id, match):
        item = original(patient_id, episode_reading_id, match)
        item["alert_id"] = "a-" + "f" * 32
        return item

    db.Table("alr05-alerts").put_item(Item={
        "alert_id": "a-" + "f" * 32,
        "patient_id": "P003", "patient_rule": "P003#fever",
        "rule": "fever", "status": "active", "created_at": "2026-12-05T00:00:00Z",
    })
    monkeypatch.setattr(alert_store, "build_alert_item", collide)
    response = handler({"body": json.dumps({"readings": [_reading(2, base, 88)]})}, None)
    assert response["statusCode"] == 500
    assert _patient(db) == before
    history = db.Table("alr05-readings").query(
        KeyConditionExpression=Key("patient_id").eq("P001")
    )["Items"]
    assert len(history) == 1


def test_normal_readings_skip_history_query_but_abnormal_readings_use_it(stack, monkeypatch):
    db, handler = stack
    from ingest import integrated_writer

    base = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=20)
    original = integrated_writer._previous_readings
    calls = []

    def track_previous(table, reading, count):
        calls.append(reading["reading_id"])
        return original(table, reading, count)

    monkeypatch.setattr(integrated_writer, "_previous_readings", track_previous)
    assert _post(handler, _reading(1, base))["accepted"] == 1
    assert calls == []
    assert _post(handler, _reading(2, base, 88))["accepted"] == 1
    assert calls == [_reading(2, base)["reading_id"]]
    assert _patient(db)["consecutive_abnormal"] == Decimal(1)


def test_patient_transaction_conflict_can_settle_after_four_attempts(stack, monkeypatch):
    db, handler = stack
    from ingest import integrated_writer

    base = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=20)
    original = integrated_writer._new_reading_transaction
    calls = 0

    def conflict_then_write(*args):
        nonlocal calls
        calls += 1
        if calls <= 4:
            raise ClientError({
                "Error": {"Code": "TransactionCanceledException", "Message": "conflict"},
                "CancellationReasons": [
                    {"Code": "None"}, {"Code": "TransactionConflict"},
                ],
            }, "TransactWriteItems")
        return original(*args)

    monkeypatch.setattr(integrated_writer, "_new_reading_transaction", conflict_then_write)
    assert _post(handler, _reading(1, base))["accepted"] == 1
    assert calls == 5
    assert _patient(db)["latest_reading_id"] == _reading(1, base)["reading_id"]
    history = db.Table("alr05-readings").query(
        KeyConditionExpression=Key("patient_id").eq("P001")
    )["Items"]
    assert len(history) == 1


def test_alert_condition_failure_is_not_retried(stack, monkeypatch):
    _, handler = stack
    from ingest import integrated_writer

    base = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=20)
    assert _post(handler, _reading(1, base, 88))["accepted"] == 1
    calls = 0

    def alert_condition_failure(*args):
        nonlocal calls
        calls += 1
        raise ClientError({
            "Error": {"Code": "TransactionCanceledException", "Message": "alert collision"},
            "CancellationReasons": [
                {"Code": "None"}, {"Code": "None"},
                {"Code": "ConditionalCheckFailed"},
            ],
        }, "TransactWriteItems")

    monkeypatch.setattr(integrated_writer, "_new_reading_transaction", alert_condition_failure)
    response = handler({"body": json.dumps({"readings": [_reading(2, base, 88)]})}, None)
    assert response["statusCode"] == 500
    assert calls == 1
