"""Integration tests for Issue #142: connect ingestion to alert creation."""

import importlib
import json
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import boto3
import pytest
from boto3.dynamodb.conditions import Key
from moto import mock_aws


SRC_PATH = Path(__file__).resolve().parents[2] / "src"

PATIENTS_TABLE = "alr142-patients"
READINGS_TABLE = "alr142-readings"
ALERTS_TABLE = "alr142-alerts"

_NOW = datetime.now(timezone.utc).replace(microsecond=0)


def iso_z(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def make_reading(index, age=0, **overrides):
    reading = {
        "reading_id": "r-%032x" % (0x142000 + index),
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
            KeySchema=[
                {"AttributeName": "alert_id", "KeyType": "HASH"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "alert_id", "AttributeType": "S"},
                {"AttributeName": "patient_rule", "AttributeType": "S"},
                {"AttributeName": "status", "AttributeType": "S"},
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
            ],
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
        "ingest.debounce",
        "ingest.alerts",
        "ingest.alert_store",
        "ingest.config",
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
    response = handler.lambda_handler(event, None)
    assert response["statusCode"] == 200
    return json.loads(response["body"])


def patient(aws):
    return aws.Table(PATIENTS_TABLE).get_item(
        Key={"patient_id": "P001"}
    )["Item"]


def active_low_spo2_alerts(aws):
    return aws.Table(ALERTS_TABLE).query(
        IndexName="GSI1",
        KeyConditionExpression=(
            Key("patient_rule").eq("P001#low_spo2")
            & Key("status").eq("active")
        ),
    )["Items"]


def qualifying_pair():
    first = make_reading(1, age=1, spo2=92)
    second = make_reading(2, age=0, spo2=89)
    return first, second


def test_qualifying_readings_create_one_alert(handler, aws):
    first, second = qualifying_pair()

    assert post(handler, first) == {
        "accepted": 1,
        "rejected": 0,
        "duplicate": 0,
        "errors": [],
    }
    assert active_low_spo2_alerts(aws) == []

    assert post(handler, second) == {
        "accepted": 1,
        "rejected": 0,
        "duplicate": 0,
        "errors": [],
    }

    alerts = active_low_spo2_alerts(aws)
    assert len(alerts) == 1
    assert alerts[0]["patient_id"] == "P001"
    assert alerts[0]["rule"] == "low_spo2"
    assert alerts[0]["severity"] == "critical"

    current = patient(aws)
    assert current["consecutive_abnormal"] == Decimal(2)
    assert current["consecutive_normal"] == Decimal(0)


def test_duplicate_triggering_reading_creates_no_second_alert(handler, aws):
    first, second = qualifying_pair()

    post(handler, first)
    post(handler, second)

    original_alerts = active_low_spo2_alerts(aws)
    assert len(original_alerts) == 1
    state_before_duplicate = patient(aws)

    assert post(handler, second) == {
        "accepted": 0,
        "rejected": 0,
        "duplicate": 1,
        "errors": [],
    }

    assert active_low_spo2_alerts(aws) == original_alerts
    assert patient(aws) == state_before_duplicate


def test_late_abnormal_reading_does_not_advance_debounce_or_create_alert(
    handler, aws
):
    newer_normal = make_reading(3, age=0)
    older_abnormal = make_reading(4, age=30, spo2=89)

    assert post(handler, newer_normal)["accepted"] == 1
    state_after_newer = patient(aws)

    assert state_after_newer["consecutive_abnormal"] == Decimal(0)
    assert state_after_newer["consecutive_normal"] == Decimal(1)

    assert post(handler, older_abnormal) == {
        "accepted": 1,
        "rejected": 0,
        "duplicate": 0,
        "errors": [],
    }

    assert patient(aws) == state_after_newer
    assert active_low_spo2_alerts(aws) == []