"""TST-02: independent ingestion validation tests (valid 200, invalid 400).

Written by a contributor who did not write ING-02, from the published
contract only: docs/api.md (POST /readings) and docs/data-dictionary.md. The
tests drive the ingest Lambda entry point with API Gateway-shaped events and
assert only on the HTTP response, never on the implementation's internals, so
they keep holding when ING-03 adds persistence: DynamoDB is mocked with moto
and the tables exist, so a handler that writes still succeeds.

Recorded in tests/test-plan.md as UNIT-02. All data is synthetic.
"""
import base64
import importlib
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_PATH = REPO_ROOT / "src"

PATIENTS_TABLE = "patient-monitoring-tst02-patients"
READINGS_TABLE = "patient-monitoring-tst02-readings"
NOW = datetime.now(timezone.utc).replace(microsecond=0)


def _timestamp(seconds_ago=0):
    return (NOW - timedelta(seconds=seconds_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def reading(index=0, patient="P001", **fields):
    """One valid reading, as JSON-ready values; ``fields`` override it."""
    value = {
        "reading_id": "r-%032x" % (0x7502000 + index),
        "patient_id": patient,
        "device_id": f"DEV-{patient}-01",
        "timestamp": _timestamp(index),
        "heart_rate": 72,
        "spo2": 98,
        "temperature_c": 36.7,
        "systolic_bp": 118,
        "diastolic_bp": 76,
    }
    value.update(fields)
    return value


def body(*readings):
    return json.dumps({"readings": list(readings)})


@pytest.fixture
def post(monkeypatch):
    """Return a function that POSTs a raw body to the ingest handler."""
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("PATIENTS_TABLE", PATIENTS_TABLE)
    monkeypatch.setenv("READINGS_TABLE", READINGS_TABLE)
    monkeypatch.syspath_prepend(str(SRC_PATH))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    with mock_aws():
        dynamodb = boto3.client("dynamodb", region_name="us-east-1")
        dynamodb.create_table(
            TableName=PATIENTS_TABLE,
            BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "patient_id", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "patient_id", "AttributeType": "S"}],
        )
        dynamodb.create_table(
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
        for name in [m for m in sys.modules if m == "ingest" or m.startswith("ingest.")]:
            sys.modules.pop(name)
        handler = importlib.import_module("ingest.handler")

        def _post(raw_body, **event):
            response = handler.lambda_handler({"body": raw_body, **event}, None)
            return response["statusCode"], json.loads(response["body"])

        yield _post
        for name in [m for m in sys.modules if m == "ingest" or m.startswith("ingest.")]:
            sys.modules.pop(name)


def assert_invalid_batch(status, payload):
    assert status == 400
    assert set(payload) == {"error"}
    assert set(payload["error"]) == {"code", "message"}
    assert payload["error"]["code"] == "INVALID_BATCH"
    assert isinstance(payload["error"]["message"], str) and payload["error"]["message"]


def assert_counts(status, payload, accepted, rejected):
    assert status == 200
    assert set(payload) == {"accepted", "rejected", "duplicate", "errors"}
    assert (payload["accepted"], payload["rejected"], payload["duplicate"]) == (
        accepted,
        rejected,
        0,
    )
    assert len(payload["errors"]) == rejected


def assert_single_rejection(status, payload):
    """One reading sent, one rejected: index 0, code INVALID_READING."""
    assert_counts(status, payload, accepted=0, rejected=1)
    error = payload["errors"][0]
    assert set(error) == {"index", "code", "message"}
    assert error["index"] == 0
    assert error["code"] == "INVALID_READING"
    assert error["message"].startswith("readings[0]")


# Valid batches return 200


def test_contract_example_batch_is_accepted(post):
    status, payload = post(
        body(
            reading(0, "P001"),
            reading(1, "P002", heart_rate=118, spo2=92, temperature_c=37.2,
                    systolic_bp=142, diastolic_bp=91),
            reading(2, "P003", heart_rate=84, spo2=97, temperature_c=38.0,
                    systolic_bp=130, diastolic_bp=82),
        )
    )
    assert_counts(status, payload, accepted=3, rejected=0)
    assert payload["errors"] == []


@pytest.mark.parametrize("size", [1, 3, 50])
def test_batch_sizes_inside_1_to_50_are_accepted(post, size):
    readings = [reading(i, ("P001", "P002", "P003")[i % 3]) for i in range(size)]
    assert_counts(*post(body(*readings)), accepted=size, rejected=0)


@pytest.mark.parametrize(
    "field, value",
    [
        ("heart_rate", 30), ("heart_rate", 220),
        ("spo2", 50), ("spo2", 100),
        ("systolic_bp", 200),
        ("diastolic_bp", 40),
    ],
)
def test_inclusive_range_limits_are_accepted(post, field, value):
    assert_counts(*post(body(reading(**{field: value}))), accepted=1, rejected=0)


@pytest.mark.parametrize("literal", ["34.0", "41.0", "36.7"])
def test_temperature_limits_with_one_decimal_are_accepted(post, literal):
    raw = body(reading()).replace('"temperature_c": 36.7', f'"temperature_c": {literal}')
    assert_counts(*post(raw), accepted=1, rejected=0)


def test_lowest_systolic_with_lower_diastolic_is_accepted(post):
    assert_counts(*post(body(reading(systolic_bp=70, diastolic_bp=69))), accepted=1, rejected=0)


def test_diastolic_maximum_one_below_systolic_is_accepted(post):
    # Covers both boundaries at once: diastolic_bp at its documented maximum
    # (120) and the invariant diastolic_bp < systolic_bp at its edge.
    assert_counts(*post(body(reading(systolic_bp=121, diastolic_bp=120))), accepted=1, rejected=0)


@pytest.mark.parametrize("patient", ["P001", "P002", "P003"])
def test_each_patient_with_its_own_device_is_accepted(post, patient):
    assert_counts(*post(body(reading(patient=patient, device_id=f"DEV-{patient}-07"))),
                  accepted=1, rejected=0)


def test_base64_encoded_body_is_accepted(post):
    encoded = base64.b64encode(body(reading()).encode("utf-8")).decode("ascii")
    assert_counts(*post(encoded, isBase64Encoded=True), accepted=1, rejected=0)


# Malformed batches return 400 INVALID_BATCH


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "not json",
        "{",
        "[]",
        "null",
        '"readings"',
        "{}",
        '{"readings": null}',
        '{"readings": {}}',
        '{"readings": "r-1"}',
        '{"readings": []}',
    ],
    ids=[
        "empty", "text", "truncated", "top-level-array", "null", "string",
        "no-readings-key", "readings-null", "readings-object", "readings-string",
        "readings-empty",
    ],
)
def test_malformed_batches_return_400(post, raw):
    assert_invalid_batch(*post(raw))


def test_missing_body_returns_400(post):
    assert_invalid_batch(*post(None))


def test_fifty_one_readings_returns_400(post):
    readings = [reading(i, ("P001", "P002", "P003")[i % 3]) for i in range(51)]
    assert_invalid_batch(*post(body(*readings)))


def test_bad_base64_returns_400(post):
    assert_invalid_batch(*post("%%%not-base64%%%", isBase64Encoded=True))


# Invalid readings inside a valid batch: 200, counted as rejected


@pytest.mark.parametrize(
    "changes",
    [
        {"heart_rate": 29}, {"heart_rate": 221},
        {"spo2": 49}, {"spo2": 101},
        {"systolic_bp": 69}, {"systolic_bp": 201},
        {"diastolic_bp": 39}, {"diastolic_bp": 121, "systolic_bp": 200},
        {"heart_rate": "72"}, {"spo2": 98.5}, {"heart_rate": True},
        {"temperature_c": "36.7"},
        {"patient_id": "P004"}, {"patient_id": "p001"},
        {"device_id": "DEV-P002-01"}, {"device_id": "DEV-P001-1"},
        {"reading_id": "r-123"}, {"reading_id": "R-" + "a" * 32},
        {"reading_id": "r-" + "A" * 32},
        {"timestamp": "2026-11-17 14:22:03"},
        {"timestamp": "2026-11-17T14:22:03+00:00"},
        {"timestamp": "not a time"},
        {"systolic_bp": 120, "diastolic_bp": 120},
        {"systolic_bp": 100, "diastolic_bp": 110},
    ],
    ids=lambda changes: ",".join(f"{k}={v!r}" for k, v in changes.items()),
)
def test_each_invalid_reading_is_rejected_with_a_200(post, changes):
    status, payload = post(body(reading(**changes)))
    assert_single_rejection(status, payload)
    assert payload["errors"][0]["message"].startswith("readings[0].")


@pytest.mark.parametrize("literal", ["33.9", "41.1", "37", "37.25"])
def test_temperature_out_of_range_or_precision_is_rejected(post, literal):
    raw = body(reading()).replace('"temperature_c": 36.7', f'"temperature_c": {literal}')
    assert_single_rejection(*post(raw))


@pytest.mark.parametrize(
    "field",
    ["reading_id", "patient_id", "device_id", "timestamp", "heart_rate",
     "spo2", "temperature_c", "systolic_bp", "diastolic_bp"],
)
def test_each_required_field_missing_is_rejected(post, field):
    value = reading()
    del value[field]
    assert_single_rejection(*post(body(value)))


@pytest.mark.parametrize("field", ["reading_id", "heart_rate", "temperature_c"])
def test_null_field_is_rejected(post, field):
    assert_single_rejection(*post(body(reading(**{field: None}))))


def test_extra_field_is_rejected(post):
    assert_single_rejection(*post(body(reading(note="extra"))))


@pytest.mark.parametrize("item", ['"r-1"', "42", "null", "[]"])
def test_non_object_reading_is_rejected(post, item):
    assert_single_rejection(*post('{"readings": [%s]}' % item))


# Mixed batches


def test_mixed_batch_accepts_good_and_reports_each_bad_reading(post):
    readings = [
        reading(0, "P001"),
        reading(1, "P002", spo2=101),
        reading(2, "P003"),
        reading(3, "P001", patient_id="P009"),
    ]
    status, payload = post(body(*readings))
    assert_counts(status, payload, accepted=2, rejected=2)
    assert [error["index"] for error in payload["errors"]] == [1, 3]
    assert all(error["code"] == "INVALID_READING" for error in payload["errors"])


def test_contract_example_error_message(post):
    status, payload = post(body(reading(0), reading(1), reading(2, spo2=101)))
    assert status == 200
    assert payload["errors"] == [
        {
            "index": 2,
            "code": "INVALID_READING",
            "message": "readings[2].spo2 must be between 50 and 100",
        }
    ]


def test_counts_always_add_up_to_the_batch_size(post):
    readings = [reading(i, spo2=101 if i % 4 == 0 else 98) for i in range(20)]
    status, payload = post(body(*readings))
    assert status == 200
    assert payload["accepted"] + payload["rejected"] + payload["duplicate"] == 20
    assert payload["rejected"] == 5


def test_all_invalid_batch_is_200_not_400(post):
    status, payload = post(body(reading(0, spo2=0), reading(1, heart_rate=0)))
    assert_counts(status, payload, accepted=0, rejected=2)
    assert [(e["index"], e["code"]) for e in payload["errors"]] == [
        (0, "INVALID_READING"),
        (1, "INVALID_READING"),
    ]


# Non-revealing errors


@pytest.mark.parametrize(
    "changes",
    [
        {"spo2": 31337},
        {"heart_rate": 31337},
        {"patient_id": "P31337"},
        {"device_id": "DEV-31337"},
        {"reading_id": "r-31337"},
        {"timestamp": "31337"},
    ],
)
def test_error_messages_never_echo_the_submitted_value(post, changes):
    status, payload = post(body(reading(**changes)))
    assert_single_rejection(status, payload)
    assert "31337" not in json.dumps(payload)


def test_errors_never_reveal_internals(post):
    for raw in ("not json", body(reading(spo2=101))):
        text = json.dumps(post(raw)[1])
        for leak in ("Traceback", "botocore", "tst02", "PATIENTS_TABLE", "READINGS_TABLE", ".py"):
            assert leak not in text
