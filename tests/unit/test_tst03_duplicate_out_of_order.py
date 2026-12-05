"""Independent acceptance tests for TST-03.

Verifies duplicate and reverse-timestamp ingestion behavior using moto.
The alert assertion is currently blocked because alert creation is not
connected to the ingestion handler.
"""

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


def test_duplicate_is_counted_without_second_write_or_state_update(handler, aws):
    reading = make_reading(1, heart_rate=82)

    first = response_body(post(handler, reading))
    assert first == {
        "accepted": 1,
        "rejected": 0,
        "duplicate": 0,
        "errors": [],
    }

    state_after_first_request = patient(aws)

    second = response_body(post(handler, reading))
    assert second == {
        "accepted": 0,
        "rejected": 0,
        "duplicate": 1,
        "errors": [],
    }

    assert len(history(aws)) == 1
    assert patient(aws) == state_after_first_request


def test_reverse_timestamp_order_keeps_history_and_newest_state(handler, aws):
    newer = make_reading(2, age=0, heart_rate=91)
    older = make_reading(3, age=30, heart_rate=61)

    result = response_body(post(handler, newer, older))

    assert result == {
        "accepted": 2,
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