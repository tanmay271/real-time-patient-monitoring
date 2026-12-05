"""Acceptance tests for ING-02: schema validation, 400 on malformed input,
non-revealing errors.

Derived from docs/architecture.md section 8 (ING-02), docs/data-dictionary.md
(field contract) and docs/api.md (POST /readings). Direct handler calls only;
no AWS calls. Persistence, duplicates and the log line belong to ING-03/04/06.
"""
import ast
import base64
import copy
import importlib
import json
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_PATH = REPO_ROOT / "src"
VALIDATION_PATH = SRC_PATH / "ingest" / "validation.py"

FIELDS = (
    "reading_id", "patient_id", "device_id", "timestamp", "heart_rate",
    "spo2", "temperature_c", "systolic_bp", "diastolic_bp",
)


def iso_z(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


# Fixture readings have to land inside validation's freshness window, so their
# timestamps hang off the current UTC second rather than a fixed date, one
# second apart per index so a 50-item batch stays distinct.
_FIXTURE_NOW = datetime.now(timezone.utc).replace(microsecond=0)


def make_reading(index=0, patient="P001", **overrides):
    reading = {
        "reading_id": "r-%032x" % (0xabc000 + index),
        "patient_id": patient,
        "device_id": f"DEV-{patient}-01",
        "timestamp": iso_z(_FIXTURE_NOW - timedelta(seconds=index)),
        "heart_rate": 72,
        "spo2": 98,
        "temperature_c": 36.7,
        "systolic_bp": 118,
        "diastolic_bp": 76,
    }
    reading.update(overrides)
    return reading


@pytest.fixture
def modules(monkeypatch):
    # ING-03: the handler now writes valid readings, so these tests run against
    # moto tables with fake credentials; nothing can reach real AWS.
    monkeypatch.syspath_prepend(str(SRC_PATH))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.setenv("PATIENTS_TABLE", "secret-patients-table")
    monkeypatch.setenv("READINGS_TABLE", "secret-readings-table")
    names = ("ingest.handler", "ingest.validation", "ingest.writer", "ingest")
    for name in names:
        sys.modules.pop(name, None)
    with mock_aws():
        db = boto3.resource("dynamodb", region_name="us-east-1")
        db.create_table(
            TableName="secret-patients-table",
            BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "patient_id", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "patient_id", "AttributeType": "S"}],
        )
        db.create_table(
            TableName="secret-readings-table",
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
        handler = importlib.import_module("ingest.handler")
        validation = importlib.import_module("ingest.validation")
        yield handler, validation
    for name in names:
        sys.modules.pop(name, None)


def call(modules, body, **event_extra):
    handler, _ = modules
    if not isinstance(body, (str, type(None))):
        body = json.dumps(body)
    event = {"body": body, **event_extra}
    return handler.lambda_handler(event, None)


def batch(*readings):
    return {"readings": list(readings)}


def ok_body(response):
    assert response["statusCode"] == 200
    assert response["headers"]["Content-Type"] == "application/json"
    return json.loads(response["body"])


def assert_batch_error(response, message=None):
    assert response["statusCode"] == 400
    assert response["headers"]["Content-Type"] == "application/json"
    body = json.loads(response["body"])
    assert set(body) == {"error"}
    assert set(body["error"]) == {"code", "message"}
    assert body["error"]["code"] == "INVALID_BATCH"
    assert isinstance(body["error"]["message"], str) and body["error"]["message"]
    if message:
        assert body["error"]["message"] == message


# ---------------------------------------------------------------- valid


@pytest.mark.parametrize("size", [1, 3, 50])
def test_valid_batches_return_200_with_counts(modules, size):
    readings = [make_reading(i, patient=("P001", "P002", "P003")[i % 3])
                for i in range(size)]
    assert ok_body(call(modules, batch(*readings))) == {
        "accepted": size, "rejected": 0, "duplicate": 0, "errors": [],
    }


def test_simulator_output_is_valid(modules):
    _, validation = modules
    sys.path.insert(0, str(REPO_ROOT / "simulator"))
    try:
        simulator = importlib.import_module("simulator")
        for _ in range(30):
            readings = [simulator.generate_reading(p) for p in ("P001", "P002", "P003")]
            valid, errors = validation.validate_batch(json.dumps(batch(*readings)))
            assert len(valid) == 3 and errors == []
    finally:
        sys.path.remove(str(REPO_ROOT / "simulator"))
        sys.modules.pop("simulator", None)


def test_base64_encoded_body_is_decoded(modules):
    raw = json.dumps(batch(make_reading())).encode("utf-8")
    response = call(modules, base64.b64encode(raw).decode("ascii"),
                    isBase64Encoded=True)
    assert ok_body(response)["accepted"] == 1


def test_validate_batch_returns_valid_readings_and_errors(modules):
    _, validation = modules
    good = make_reading(0)
    bad = make_reading(1, spo2=49)
    valid, errors = validation.validate_batch(json.dumps(batch(good, bad)))
    assert valid == [json.loads(json.dumps(good), parse_float=Decimal)]
    assert [e["index"] for e in errors] == [1]


# ---------------------------------------------------------- batch errors


@pytest.mark.parametrize("body", [
    None, "", "   ", "not json", "{", "[]", "null", "42", '"readings"',
    "{}", '{"readings": null}', '{"readings": {}}', '{"readings": "x"}',
    '{"reading": []}', '{"readings": []}',
    '{"readings": [{"spo2": NaN}]}', '{"readings": [Infinity]}',
])
def test_malformed_batches_return_400(modules, body):
    assert_batch_error(call(modules, body))


def test_missing_body_key_returns_400(modules):
    handler, _ = modules
    assert_batch_error(handler.lambda_handler({}, None))


@pytest.mark.parametrize("encoded", ["!!!not base64!!!", "/w=="])
def test_bad_base64_returns_400(modules, encoded):
    assert_batch_error(call(modules, encoded, isBase64Encoded=True))


def test_length_limits_message(modules):
    expected = "readings must contain between 1 and 50 items"
    assert_batch_error(call(modules, {"readings": []}), expected)
    too_many = [make_reading(i) for i in range(51)]
    assert_batch_error(call(modules, batch(*too_many)), expected)


def test_validate_batch_raises_batch_error_for_empty_array(modules):
    _, validation = modules
    with pytest.raises(validation.BatchError):
        validation.validate_batch('{"readings": []}')


# ------------------------------------------------------ per-reading rules


def rejected_one(modules, reading):
    body = ok_body(call(modules, batch(reading)))
    assert body["accepted"] == 0 and body["rejected"] == 1 and body["duplicate"] == 0
    assert len(body["errors"]) == 1
    error = body["errors"][0]
    assert set(error) == {"index", "code", "message"}
    assert error["index"] == 0
    assert error["code"] == "INVALID_READING"
    return error


def accepted_one(modules, reading):
    _, validation = modules
    valid, errors = validation.validate_batch(json.dumps(batch(reading)))
    assert len(valid) == 1 and errors == []


INT_RANGES = {
    "heart_rate": (30, 220),
    "spo2": (50, 100),
    "systolic_bp": (70, 200),
    "diastolic_bp": (40, 120),
}


def _bp_context(field):
    # Keep the paired pressure valid while one side is at or past its bound.
    if field == "systolic_bp":
        return {"diastolic_bp": 40}
    if field == "diastolic_bp":
        return {"systolic_bp": 200}
    return {}


@pytest.mark.parametrize("field", sorted(INT_RANGES))
def test_integer_range_boundaries(modules, field):
    low, high = INT_RANGES[field]
    for value in (low, high):
        accepted_one(modules, make_reading(**{**_bp_context(field), field: value}))
    for value in (low - 1, high + 1):
        error = rejected_one(modules, make_reading(**{**_bp_context(field), field: value}))
        assert field in error["message"]
        assert "readings[0]" in error["message"]


@pytest.mark.parametrize("field", sorted(INT_RANGES))
@pytest.mark.parametrize("value", ["72", None, True, False, [], {}, 72.5, 72.0])
def test_integer_fields_reject_wrong_types(modules, field, value):
    error = rejected_one(modules, make_reading(**{field: value}))
    assert field in error["message"]


@pytest.mark.parametrize("value", ["36.7", None, True, False, [], {}])
def test_temperature_rejects_wrong_types(modules, value):
    error = rejected_one(modules, make_reading(temperature_c=value))
    assert "temperature_c" in error["message"]


@pytest.mark.parametrize("value", [34.0, 36.7, 41.0])
def test_temperature_in_range_accepted(modules, value):
    accepted_one(modules, make_reading(temperature_c=value))


@pytest.mark.parametrize("value", [33.9, 41.1, 0.0, 100.0, -36.7])
def test_temperature_out_of_range_rejected(modules, value):
    error = rejected_one(modules, make_reading(temperature_c=value))
    assert "temperature_c" in error["message"]


@pytest.mark.parametrize("text", ["36.75", "36.70", "37.123", "37"])
def test_temperature_needs_exactly_one_decimal_place(modules, text):
    body = '{"readings": [%s]}' % json.dumps(make_reading()).replace("36.7", text)
    result = ok_body(call(modules, body))
    assert result["rejected"] == 1
    assert "temperature_c" in result["errors"][0]["message"]


def test_temperature_huge_exponent_is_not_a_server_error(modules):
    body = '{"readings": [%s]}' % json.dumps(make_reading()).replace("36.7", "1e999999999")
    assert call(modules, body)["statusCode"] in (200, 400)


def test_blood_pressure_invariant(modules):
    accepted_one(modules, make_reading(systolic_bp=120, diastolic_bp=119))
    for sys_bp, dia_bp in ((120, 120), (100, 110)):
        error = rejected_one(modules, make_reading(systolic_bp=sys_bp, diastolic_bp=dia_bp))
        assert "diastolic_bp" in error["message"]


@pytest.mark.parametrize("value", [
    "r-" + "a" * 31, "r-" + "a" * 33, "r-" + "A" * 32, "r-" + "g" * 32,
    "x-" + "a" * 32, "a" * 32, "r-" + "a" * 32 + "\n", "", None, 5,
])
def test_reading_id_format(modules, value):
    error = rejected_one(modules, make_reading(reading_id=value))
    assert "reading_id" in error["message"]


@pytest.mark.parametrize("value", ["P000", "P004", "p001", "P001 ", "", None, 1])
def test_patient_id_enum(modules, value):
    error = rejected_one(modules, make_reading(patient_id=value))
    assert "patient_id" in error["message"]


@pytest.mark.parametrize("value", [
    "DEV-P001-1", "DEV-P001-001", "dev-P001-01", "DEV-P001-01\n",
    "DEV-P002-01", "DEV-P009-01", "", None, 7,
])
def test_device_id_format_and_patient_match(modules, value):
    error = rejected_one(modules, make_reading(patient="P001", device_id=value))
    assert "device_id" in error["message"]


def test_device_number_is_any_two_digits(modules):
    accepted_one(modules, make_reading(device_id="DEV-P001-07"))


@pytest.mark.parametrize("value", [
    "2026-11-17T14:22:03", "2026-11-17T14:22:03+00:00", "2026-11-17 14:22:03Z",
    "2026-11-17T14:22:03.5Z", "2026-13-17T14:22:03Z", "2026-02-30T14:22:03Z",
    "2026-11-17T25:22:03Z", "2026-11-17T14:22:03Z\n", "yesterday", "", None,
    1763389323,
])
def test_timestamp_must_be_utc_z(modules, value):
    error = rejected_one(modules, make_reading(timestamp=value))
    assert "timestamp" in error["message"]


# --------------------------------------------- timestamp freshness window

WINDOW_NOW = datetime(2026, 11, 17, 14, 0, 0, tzinfo=timezone.utc)


def window_result(validation, *readings, now=WINDOW_NOW):
    return validation.validate_batch(json.dumps(batch(*readings)), now=now)


def test_freshness_window_matches_the_documented_retention_window(modules):
    _, validation = modules
    assert validation.MAX_FUTURE_SKEW == timedelta(minutes=5)
    assert validation.MAX_AGE == timedelta(days=7)


def test_timestamp_on_either_bound_is_accepted(modules):
    _, validation = modules
    for offset in (validation.MAX_FUTURE_SKEW, -validation.MAX_AGE, timedelta(0)):
        reading = make_reading(timestamp=iso_z(WINDOW_NOW + offset))
        valid, errors = window_result(validation, reading)
        assert errors == [], (offset, errors)
        assert len(valid) == 1


def test_timestamp_past_the_future_bound_is_rejected(modules):
    _, validation = modules
    stamp = iso_z(WINDOW_NOW + validation.MAX_FUTURE_SKEW + timedelta(seconds=1))
    valid, errors = window_result(validation, make_reading(timestamp=stamp))
    assert valid == []
    assert len(errors) == 1
    assert errors[0]["index"] == 0
    assert errors[0]["code"] == "INVALID_READING"
    assert errors[0]["message"] == (
        "readings[0].timestamp must not be more than 5 minutes in the future"
    )


def test_timestamp_past_the_age_bound_is_rejected(modules):
    _, validation = modules
    stamp = iso_z(WINDOW_NOW - validation.MAX_AGE - timedelta(seconds=1))
    valid, errors = window_result(validation, make_reading(timestamp=stamp))
    assert valid == []
    assert len(errors) == 1
    assert errors[0]["index"] == 0
    assert errors[0]["code"] == "INVALID_READING"
    assert errors[0]["message"] == (
        "readings[0].timestamp must not be more than 7 days in the past"
    )


def test_out_of_window_timestamp_rejects_only_that_reading(modules):
    _, validation = modules
    fresh = make_reading(0, timestamp=iso_z(WINDOW_NOW))
    stale = make_reading(
        1, timestamp=iso_z(WINDOW_NOW - validation.MAX_AGE - timedelta(days=1))
    )
    valid, errors = window_result(validation, fresh, stale)
    assert len(valid) == 1
    assert [e["index"] for e in errors] == [1]


def test_out_of_window_timestamp_is_not_echoed(modules):
    _, validation = modules
    stamp = iso_z(WINDOW_NOW + timedelta(days=400))
    _, errors = window_result(validation, make_reading(timestamp=stamp))
    assert stamp not in errors[0]["message"]


def test_handler_applies_the_window_on_the_default_clock(modules):
    now = datetime.now(timezone.utc)
    ahead = rejected_one(
        modules, make_reading(timestamp=iso_z(now + timedelta(hours=1)))
    )
    assert ahead["message"].startswith("readings[0].timestamp")
    assert "future" in ahead["message"]
    behind = rejected_one(
        modules, make_reading(timestamp=iso_z(now - timedelta(days=8)))
    )
    assert behind["message"].startswith("readings[0].timestamp")
    assert "past" in behind["message"]


@pytest.mark.parametrize("field", FIELDS)
def test_missing_field_rejected(modules, field):
    reading = make_reading()
    del reading[field]
    error = rejected_one(modules, reading)
    assert field in error["message"]


def test_extra_field_rejected(modules):
    error = rejected_one(modules, make_reading(oxygen=97))
    assert error["message"] == "readings[0] contains an unexpected field"


@pytest.mark.parametrize("item", [None, 5, "x", [], [make_reading()]])
def test_non_object_reading_rejected(modules, item):
    body = ok_body(call(modules, {"readings": [item]}))
    assert body["rejected"] == 1 and body["errors"][0]["code"] == "INVALID_READING"


# -------------------------------------------------------- mixed batches


def test_mixed_batch_reports_original_indexes(modules):
    readings = [
        make_reading(0),
        make_reading(1, spo2=10),
        make_reading(2, patient="P002"),
        make_reading(3, patient="P003", heart_rate=500),
        make_reading(4, patient="P003"),
    ]
    original = copy.deepcopy(readings)
    body = ok_body(call(modules, batch(*readings)))
    assert body["accepted"] == 3 and body["rejected"] == 2 and body["duplicate"] == 0
    assert body["accepted"] + body["rejected"] + body["duplicate"] == len(readings)
    assert [e["index"] for e in body["errors"]] == [1, 3]
    assert "readings[1].spo2" in body["errors"][0]["message"]
    assert "readings[3].heart_rate" in body["errors"][1]["message"]
    assert readings == original


def test_all_invalid_batch_is_200_with_all_rejected(modules):
    readings = [make_reading(i, spo2=0) for i in range(3)]
    body = ok_body(call(modules, batch(*readings)))
    assert body["accepted"] == 0 and body["rejected"] == 3
    assert [e["index"] for e in body["errors"]] == [0, 1, 2]


# ------------------------------------------------------- non-revealing

MARKER = "".join(["1234", "5678", "9012"])  # built at runtime: synthetic account-id lookalike


def test_errors_do_not_echo_values_or_internals(modules):
    leaky = make_reading(device_id=f"arn:aws:iam::{MARKER}:role/x", spo2="secret-value-77")
    text = call(modules, batch(leaky))["body"]
    for forbidden in (MARKER, "secret-value-77", "arn:", "Traceback",
                      "secret-patients-table", "secret-readings-table"):
        assert forbidden not in text


def test_batch_errors_do_not_echo_input(modules):
    response = call(modules, "{" + MARKER)
    for forbidden in (MARKER, "Traceback", "secret-patients-table",
                      "JSONDecodeError", "line 1"):
        assert forbidden not in response["body"]


def test_unexpected_failure_is_a_generic_500(modules, monkeypatch):
    _, validation = modules

    def boom(_body):
        raise RuntimeError(f"table secret-readings-table acct {MARKER}")

    monkeypatch.setattr(validation, "validate_batch", boom)
    response = call(modules, batch(make_reading()))
    assert response["statusCode"] == 500
    assert json.loads(response["body"]) == {
        "error": {"code": "INTERNAL_ERROR", "message": "unexpected failure"}
    }
    assert MARKER not in response["body"]


# ------------------------------------------------------------- scope


def test_validation_module_is_pure():
    tree = ast.parse(VALIDATION_PATH.read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert not imported & {"boto3", "botocore", "requests", "urllib", "socket"}


def test_handler_writes_valid_readings_to_dynamodb(modules):
    # Was test_handler_does_not_touch_dynamodb (ING-02); persistence arrived in ING-03.
    reading = make_reading()
    assert ok_body(call(modules, batch(reading)))["accepted"] == 1
    db = boto3.resource("dynamodb", region_name="us-east-1")
    from boto3.dynamodb.conditions import Key
    items = db.Table("secret-readings-table").query(
        KeyConditionExpression=Key("patient_id").eq("P001")
    )["Items"]
    assert [i["reading_id"] for i in items] == [reading["reading_id"]]
    assert db.Table("secret-patients-table").get_item(
        Key={"patient_id": "P001"}
    )["Item"]["latest_reading_id"] == reading["reading_id"]


# ------------------------------------------- parser limits stay item/batch-level


def test_oversized_integer_rejects_only_that_reading(modules):
    huge = "9" * 5001
    body = '{"readings": [%s, %s]}' % (
        json.dumps(make_reading(0)),
        json.dumps(make_reading(1)).replace('"heart_rate": 72', '"heart_rate": ' + huge),
    )
    result = ok_body(call(modules, body))
    assert result["accepted"] == 1 and result["rejected"] == 1
    assert result["errors"][0]["index"] == 1
    assert "heart_rate" in result["errors"][0]["message"]


def test_oversized_integer_as_reading_is_item_error(modules):
    result = ok_body(call(modules, '{"readings": [1' + "0" * 5000 + "]}"))
    assert result["rejected"] == 1


def test_deeply_nested_malformed_json_is_400(modules):
    assert_batch_error(call(modules, "[" * 100000))
    assert_batch_error(call(modules, '{"readings": ' + "[" * 100000))


def test_unknown_field_name_is_not_echoed(modules):
    key = f"arn:aws:iam::{MARKER}:role/x"
    error = rejected_one(modules, make_reading(**{key: 1}))
    assert MARKER not in error["message"] and "arn:" not in error["message"]
