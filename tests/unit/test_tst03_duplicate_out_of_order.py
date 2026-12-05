"""Acceptance tests for duplicate and reverse-timestamp ingestion."""

import importlib
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import boto3
import pytest
from boto3.dynamodb.conditions import Key
from moto import mock_aws


SRC_PATH = Path(__file__).resolve().parents[2] / "src"

PATIENTS_TABLE = "tst03-patients"
READINGS_TABLE = "tst03-readings"
ALERTS_TABLE = "tst03-alerts"

_NOW = datetime.now(timezone.utc).replace(microsecond=0)


def iso_z(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def make_reading(index=0, age=0, **overrides):
    reading = {
        "reading_id": "r-%032x" % (0x703000 + index),
        "patient_id": "P001",
        "device_id": "DEV-P001-01",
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
    monkeypatch.setenv("ALERTS_TABLE", ALERTS_TABLE)
    monkeypatch.delenv("AWS_PROFILE", raising=False)

    with mock_aws():
        db = boto3.resource("dynamodb", region_name="us-east-1")

        db.create_table(
            TableName=PATIENTS_TABLE,
            BillingMode="PAY_PER_REQUEST",
            KeySchema=[
                {"AttributeName": "patient_id", "KeyType": "HASH"},
            ],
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

        yield db


@pytest.fixture
def handler(monkeypatch, aws):
    monkeypatch.syspath_prepend(str(SRC_PATH))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)

    module_names = (
        "ingest.handler",
        "ingest.validation",
        "ingest.writer",
        "ingest",
    )

    for name in module_names:
        sys.modules.pop(name, None)

    loaded_handler = importlib.import_module("ingest.handler")
    yield loaded_handler

    for name in module_names:
        sys.modules.pop(name, None)


def post(handler, *readings):
    event = {
        "body": json.dumps({
            "readings": list(readings),
        })
    }
    return handler.lambda_handler(event, None)


def response_body(response):
    assert response["statusCode"] == 200
    return json.loads(response["body"])


def history(aws):
    return aws.Table(READINGS_TABLE).query(
        KeyConditionExpression=Key("patient_id").eq("P001")
    )["Items"]


def patient(aws):
    return aws.Table(PATIENTS_TABLE).get_item(
        Key={"patient_id": "P001"}
    )["Item"]


def alerts(aws):
    return aws.Table(ALERTS_TABLE).query(
        IndexName="GSI1",
        KeyConditionExpression=Key("patient_rule").eq("P001#low_spo2"),
    )["Items"]


def test_duplicate_is_counted_without_second_write_or_state_update(handler, aws):
    initial = make_reading(0, age=1, spo2=90)
    reading = make_reading(1, spo2=88)

    assert response_body(post(handler, initial))["accepted"] == 1

    first = response_body(post(handler, reading))
    assert first == {
        "accepted": 1,
        "rejected": 0,
        "duplicate": 0,
        "errors": [],
    }

    state_after_first_request = patient(aws)
    alerts_after_first_request = alerts(aws)
    assert len(alerts_after_first_request) == 1
    assert alerts_after_first_request[0]["status"] == "active"

    second = response_body(post(handler, reading))
    assert second == {
        "accepted": 0,
        "rejected": 0,
        "duplicate": 1,
        "errors": [],
    }

    assert len(history(aws)) == 2
    assert sum(item["reading_id"] == reading["reading_id"] for item in history(aws)) == 1
    assert patient(aws) == state_after_first_request
    assert alerts(aws) == alerts_after_first_request


def test_reverse_timestamp_order_keeps_history_and_newest_state(handler, aws):
    newer = make_reading(2, age=0, heart_rate=91)
    older = make_reading(3, age=30, heart_rate=61)

    first = response_body(post(handler, newer))
    second = response_body(post(handler, older))

    assert first == {
        "accepted": 1,
        "rejected": 0,
        "duplicate": 0,
        "errors": [],
    }
    assert second == {
        "accepted": 1,
        "rejected": 0,
        "duplicate": 0,
        "errors": [],
    }

    stored = history(aws)
    assert len(stored) == 2
    assert {item["reading_id"] for item in stored} == {
        newer["reading_id"],
        older["reading_id"],
    }

    current = patient(aws)
    assert current["latest_reading_id"] == newer["reading_id"]
    assert current["latest_reading_at"] == newer["timestamp"]
    assert current["heart_rate"] == 91
    assert current["status"] == "normal"
    assert current["consecutive_normal"] == 1
