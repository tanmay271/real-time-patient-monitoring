"""Acceptance tests for ING-06: response counts and one structured log line.

Derived from docs/architecture.md sections 2.5 and 13 (Logging) and docs/api.md
(POST /readings). DynamoDB is mocked with moto and credentials are fake, so
nothing can reach real AWS.
"""
import importlib
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

SRC_PATH = Path(__file__).resolve().parents[2] / "src"

PATIENTS_TABLE = "ing06-patients"
READINGS_TABLE = "ing06-readings"

_NOW = datetime.now(timezone.utc).replace(microsecond=0)

REQUIRED_FIELDS = {
    "request_id",
    "route",
    "status_code",
    "accepted",
    "rejected",
    "duplicate",
    "duration_ms",
}


def iso_z(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def make_reading(index=0, patient="P001", **overrides):
    reading = {
        "reading_id": "r-%032x" % (0x6a6000 + index),
        "patient_id": patient,
        "device_id": f"DEV-{patient}-01",
        "timestamp": iso_z(_NOW - timedelta(seconds=index)),
        "heart_rate": 111 + index,
        "spo2": 93,
        "temperature_c": 36.7,
        "systolic_bp": 137,
        "diastolic_bp": 79,
    }
    reading.update(overrides)
    return reading


class Ctx:
    aws_request_id = "req-ing06-abc-123"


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


def invoke(modules, body_text, context=Ctx(), event_extra=None):
    handler, _ = modules
    event = {"body": body_text}
    event.update(event_extra or {})
    return handler.lambda_handler(event, context)


def batch(*readings):
    return json.dumps({"readings": list(readings)})


def log_records(capsys):
    out = capsys.readouterr().out
    lines = [line for line in out.splitlines() if line.strip()]
    assert len(lines) == 1, f"expected exactly one log line, got {lines!r}"
    return json.loads(lines[0]), out


def assert_no_patient_data(out, readings, extra=()):
    forbidden = set(extra)
    for reading in readings:
        # Numeric vitals are covered by the exact key-set check in
        # assert_standard_fields; small numbers would collide with counts.
        for value in reading.values():
            if isinstance(value, str):
                forbidden.add(value)
    for text in ("P001", "P002", "P003", "DEV-", "timestamp"):
        forbidden.add(text)
    for text in forbidden:
        assert text not in out, f"{text!r} leaked into the log line"


def assert_standard_fields(record):
    assert REQUIRED_FIELDS <= set(record)
    assert set(record) <= REQUIRED_FIELDS | {"error_type"}
    for field in ("accepted", "rejected", "duplicate", "status_code"):
        assert type(record[field]) is int
    assert isinstance(record["duration_ms"], (int, float))
    assert not isinstance(record["duration_ms"], bool)
    assert record["duration_ms"] >= 0
    assert record["route"] == "POST /readings"


# --------------------------------------------------------------- 200 path


def test_200_mixed_batch_logs_one_line_matching_the_response(modules, capsys):
    good = make_reading(0, "P001")
    dup = make_reading(1, "P002")
    bad = make_reading(2, "P003", spo2=10)
    invoke(modules, batch(dup))  # seed so `dup` is a duplicate below
    capsys.readouterr()

    response = invoke(modules, batch(good, dup, bad))
    body = json.loads(response["body"])
    record, out = log_records(capsys)

    assert response["statusCode"] == 200
    assert (body["accepted"], body["rejected"], body["duplicate"]) == (1, 1, 1)
    assert body["accepted"] + body["rejected"] + body["duplicate"] == 3
    assert_standard_fields(record)
    assert record["status_code"] == 200
    assert record["request_id"] == Ctx.aws_request_id
    assert (record["accepted"], record["rejected"], record["duplicate"]) == (1, 1, 1)
    assert "error_type" not in record
    assert_no_patient_data(out, [good, dup, bad])


def test_same_second_conflict_is_rejected_in_response_and_log(modules, capsys):
    first = make_reading(0)
    other = make_reading(1, timestamp=first["timestamp"])
    response = invoke(modules, batch(first, other))
    body = json.loads(response["body"])
    record, out = log_records(capsys)
    assert response["statusCode"] == 200
    assert (body["accepted"], body["rejected"], body["duplicate"]) == (1, 1, 0)
    assert body["errors"][0]["code"] == "READING_TIME_CONFLICT"
    assert body["errors"][0]["index"] == 1
    assert (record["accepted"], record["rejected"], record["duplicate"]) == (1, 1, 0)
    assert_no_patient_data(out, [first, other])


def test_200_counts_sum_to_submitted_on_all_valid_batch(modules, capsys):
    readings = [make_reading(i, "P001") for i in range(5)]
    response = invoke(modules, batch(*readings))
    body = json.loads(response["body"])
    record, _ = log_records(capsys)
    assert body["accepted"] + body["rejected"] + body["duplicate"] == 5
    assert (record["accepted"], record["rejected"], record["duplicate"]) == (5, 0, 0)
    assert body["errors"] == []


def test_200_all_rejected_batch(modules, capsys):
    readings = [make_reading(i, "P001", heart_rate=5) for i in range(3)]
    response = invoke(modules, batch(*readings))
    body = json.loads(response["body"])
    record, out = log_records(capsys)
    assert (body["accepted"], body["rejected"], body["duplicate"]) == (0, 3, 0)
    assert len(body["errors"]) == 3
    assert (record["accepted"], record["rejected"], record["duplicate"]) == (0, 3, 0)
    assert_no_patient_data(out, readings)


def test_200_all_duplicate_resend(modules, capsys):
    readings = [make_reading(i, "P002") for i in range(3)]
    invoke(modules, batch(*readings))
    capsys.readouterr()
    response = invoke(modules, batch(*readings))
    body = json.loads(response["body"])
    record, _ = log_records(capsys)
    assert (body["accepted"], body["rejected"], body["duplicate"]) == (0, 0, 3)
    assert (record["accepted"], record["rejected"], record["duplicate"]) == (0, 0, 3)


def test_one_line_per_request_across_several_requests(modules, capsys):
    for i in range(3):
        invoke(modules, batch(make_reading(i)))
    out = capsys.readouterr().out
    lines = [line for line in out.splitlines() if line.strip()]
    assert len(lines) == 3
    for line in lines:
        assert_standard_fields(json.loads(line))


def test_log_line_is_single_line_compact_json(modules, capsys):
    invoke(modules, batch(make_reading(0)))
    out = capsys.readouterr().out
    assert out.count("\n") == 1 and out.endswith("\n")
    line = out.strip()
    assert line == json.dumps(json.loads(line), separators=(",", ":"))


# --------------------------------------------------------------- 400 path


@pytest.mark.parametrize(
    "body",
    [
        "not json at all P001 72",
        json.dumps({"readings": []}),
        json.dumps({"nope": [make_reading(0)]}),
        json.dumps({"readings": [make_reading(i) for i in range(51)]}),
        None,
    ],
)
def test_400_logs_one_line_with_zero_counts(modules, capsys, body):
    response = invoke(modules, body)
    record, out = log_records(capsys)
    assert response["statusCode"] == 400
    assert_standard_fields(record)
    assert record["status_code"] == 400
    assert (record["accepted"], record["rejected"], record["duplicate"]) == (0, 0, 0)
    assert "error_type" not in record
    assert record["request_id"] == Ctx.aws_request_id
    assert "P001" not in out and "not json" not in out


def test_400_bad_base64_logs_one_line(modules, capsys):
    response = invoke(modules, "!!!notbase64!!!", event_extra={"isBase64Encoded": True})
    record, _ = log_records(capsys)
    assert response["statusCode"] == 400
    assert record["status_code"] == 400


# --------------------------------------------------------------- 500 path


def test_500_logs_one_line_with_error_type_only(modules, monkeypatch, capsys):
    _, writer = modules
    marker = "SECRET-DDB-MESSAGE-patient-P001-hr-72"
    reading = make_reading(0, "P001")

    def boom(*args, **kwargs):
        raise ClientError(
            {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": marker}},
            "PutItem",
        )

    monkeypatch.setattr(writer, "write_reading", boom)
    response = invoke(modules, batch(reading))
    record, out = log_records(capsys)

    assert response["statusCode"] == 500
    assert json.loads(response["body"])["error"]["code"] == "INTERNAL_ERROR"
    assert_standard_fields(record)
    assert record["status_code"] == 500
    assert record["error_type"] == "ClientError"
    assert (record["accepted"], record["rejected"], record["duplicate"]) == (0, 0, 0)
    assert marker not in out
    assert "ProvisionedThroughput" not in out
    assert_no_patient_data(out, [reading])


def test_500_mid_batch_logs_counts_tallied_so_far(modules, monkeypatch, capsys):
    _, writer = modules
    readings = [make_reading(i, "P001") for i in range(4)]
    bad = make_reading(4, "P001", spo2=1)
    original = writer.write_reading
    calls = {"n": 0}

    def flaky(tables, reading):
        calls["n"] += 1
        if calls["n"] == 3:
            raise RuntimeError("boom with P001 details")
        return original(tables, reading)

    # Seed reading 0 so it is a duplicate before the failure at call 3.
    invoke(modules, batch(readings[0]))
    capsys.readouterr()
    monkeypatch.setattr(writer, "write_reading", flaky)

    response = invoke(modules, batch(readings[0], readings[1], readings[2], bad))
    record, out = log_records(capsys)

    assert response["statusCode"] == 500
    assert record["status_code"] == 500
    assert record["error_type"] == "RuntimeError"
    assert (record["accepted"], record["rejected"], record["duplicate"]) == (1, 1, 1)
    assert "boom" not in out
    assert_no_patient_data(out, readings + [bad])


def test_500_missing_env_var_logs_one_line(modules, monkeypatch, capsys):
    monkeypatch.delenv("PATIENTS_TABLE")
    response = invoke(modules, batch(make_reading(0)))
    record, out = log_records(capsys)
    assert response["statusCode"] == 500
    assert record["error_type"] == "KeyError"
    assert "PATIENTS_TABLE" not in out


def test_error_type_absent_from_non_500_lines(modules, capsys):
    invoke(modules, batch(make_reading(0)))
    record, _ = log_records(capsys)
    assert "error_type" not in record


# ------------------------------------------------------------ request id


def test_request_id_falls_back_to_gateway_request_id(modules, capsys):
    invoke(modules, batch(make_reading(0)), context=None,
           event_extra={"requestContext": {"requestId": "gw-req-1"}})
    record, _ = log_records(capsys)
    assert record["request_id"] == "gw-req-1"


def test_request_id_is_null_when_unknown(modules, capsys):
    invoke(modules, batch(make_reading(0)), context=None)
    record, _ = log_records(capsys)
    assert record["request_id"] is None


def test_context_request_id_wins_over_gateway(modules, capsys):
    invoke(modules, batch(make_reading(0)),
           event_extra={"requestContext": {"requestId": "gw-req-1"}})
    record, _ = log_records(capsys)
    assert record["request_id"] == Ctx.aws_request_id


# -------------------------------------------------------------- duration


def test_duration_is_non_negative_number(modules, capsys, monkeypatch):
    handler, _ = modules
    ticks = iter([100.0, 99.0])  # a clock that goes backwards must not go negative
    monkeypatch.setattr(handler.time, "perf_counter", lambda: next(ticks))
    invoke(modules, batch(make_reading(0)))
    record, _ = log_records(capsys)
    assert record["duration_ms"] >= 0


# ----------------------------------------------------------- scope guards


def test_old_temporary_error_type_only_print_is_gone(modules, monkeypatch, capsys):
    _, writer = modules
    monkeypatch.setattr(writer, "write_reading", lambda *a, **k: 1 / 0)
    invoke(modules, batch(make_reading(0)))
    out = capsys.readouterr().out
    assert len([line for line in out.splitlines() if line.strip()]) == 1


def test_handler_uses_stdlib_only_for_logging():
    source = (SRC_PATH / "ingest" / "handler.py").read_text()
    assert "import logging" not in source
