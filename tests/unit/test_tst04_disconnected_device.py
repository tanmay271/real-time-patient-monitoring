"""Acceptance tests for TST-04: the disconnected-device case of SC-5.

A real SIM-04 `--pause-device` run feeds the production ingestion handler,
and the production API handler then answers `GET /patients`. The assertions
cover the `connection_state` values and boundaries in `docs/api.md`, that the
other two devices are unaffected, that the state is derived at read time
rather than stored, and that a resumed device returns to `connected`.

All data is synthetic (`P001`, `P002`, `P003`). The connection thresholds are
educational project settings, not clinical guidance. DynamoDB is mocked with
moto, so no AWS account or network access is used.
"""

import contextlib
import importlib
import importlib.util
import io
import json
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import boto3
import pytest
from boto3.dynamodb.conditions import Key
from moto import mock_aws


REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_PATH = REPO_ROOT / "src"
SIMULATOR_PATH = REPO_ROOT / "simulator" / "simulator.py"

PATIENTS_TABLE = "tst04-patients"
READINGS_TABLE = "tst04-readings"
ALERTS_TABLE = "tst04-alerts"

PAUSED_PATIENT = "P003"
PAUSED_DEVICE = "DEV-P003-01"
LIVE_PATIENTS = ("P001", "P002")

# docs/api.md: < 15 s connected, 15-30 s delayed, > 30 s disconnected.
START = datetime(2026, 12, 5, 12, 0, 0, tzinfo=timezone.utc)
INTERVAL_SECONDS = 5


def iso_z(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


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
    monkeypatch.delenv("AWS_DEFAULT_PROFILE", raising=False)

    with mock_aws():
        db = boto3.resource("dynamodb", region_name="us-east-1")
        db.create_table(
            TableName=PATIENTS_TABLE,
            BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "patient_id", "KeyType": "HASH"}],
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


_MODULE_NAMES = (
    "ingest.handler",
    "ingest.writer",
    "ingest.integrated_writer",
    "ingest.validation",
    "ingest.alert_store",
    "ingest.alerts",
    "ingest.debounce",
    "ingest.config",
    "ingest",
    "api.handler",
    "api.alert_actions",
    "api.connection_state",
    "api",
)


@pytest.fixture
def stack(monkeypatch, aws):
    """Load the production ingestion and API handlers against mocked tables."""
    monkeypatch.syspath_prepend(str(SRC_PATH))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    for name in _MODULE_NAMES:
        sys.modules.pop(name, None)

    ingest_handler = importlib.import_module("ingest.handler")
    api_handler = importlib.import_module("api.handler")

    spec = importlib.util.spec_from_file_location("tst04_simulator", SIMULATOR_PATH)
    simulator = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(simulator)

    yield SimpleNamespace(
        ingest=ingest_handler,
        api=api_handler,
        simulator=simulator,
        tables=aws,
    )

    for name in _MODULE_NAMES:
        sys.modules.pop(name, None)


def simulate(simulator, argv, seed=11):
    """Run the simulator on a fake clock and return its batches and end time."""
    clock = {"now": START}
    simulator._now_utc = lambda: clock["now"]
    simulator.time = SimpleNamespace(
        sleep=lambda seconds: clock.__setitem__(
            "now", clock["now"] + timedelta(seconds=seconds)
        )
    )
    random.seed(seed)
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        simulator.main(argv)
    return out.getvalue().splitlines(), clock["now"]


def ingest_batches(stack, batches):
    """Post every batch through the production ingestion handler."""
    counts = []
    for body in batches:
        with contextlib.redirect_stdout(io.StringIO()):
            response = stack.ingest.lambda_handler({"body": body}, None)
        assert response["statusCode"] == 200, response["body"]
        counts.append(json.loads(response["body"]))
    return counts


def get_patients(stack, now):
    """Call the production API handler for GET /patients at a fixed `now`."""
    stack.api._utc_now = lambda: now
    with contextlib.redirect_stdout(io.StringIO()):
        response = stack.api.lambda_handler({"routeKey": "GET /patients"}, None)
    assert response["statusCode"] == 200, response["body"]
    return {item["patient_id"]: item for item in json.loads(response["body"])}


def run_with_pause(stack, iterations=10, pause_after=2, extra=()):
    """Send `iterations` batches with PAUSED_DEVICE stopped after `pause_after`."""
    batches, end = simulate(
        stack.simulator,
        [
            "--iterations", str(iterations),
            "--interval", str(INTERVAL_SECONDS),
            "--pause-device", PAUSED_DEVICE,
            "--pause-after", str(pause_after),
            *extra,
        ],
    )
    return ingest_batches(stack, batches), end


def test_paused_device_disconnects_while_the_others_stay_connected(stack):
    _, end = run_with_pause(stack)
    patients = get_patients(stack, end)

    assert patients[PAUSED_PATIENT]["connection_state"] == "disconnected"
    for patient_id in LIVE_PATIENTS:
        assert patients[patient_id]["connection_state"] == "connected"


def test_paused_device_latest_reading_at_stops_at_its_last_batch(stack):
    _, end = run_with_pause(stack, iterations=10, pause_after=2)
    patients = get_patients(stack, end)

    # Batches 1 and 2 included the paused device, at START and START + 5 s.
    last_sent = START + timedelta(seconds=INTERVAL_SECONDS)
    assert patients[PAUSED_PATIENT]["latest_reading_at"] == iso_z(last_sent)
    for patient_id in LIVE_PATIENTS:
        assert patients[patient_id]["latest_reading_at"] == iso_z(end)


@pytest.mark.parametrize("age_seconds,expected", [
    (0, "connected"),
    (14, "connected"),
    (15, "delayed"),
    (30, "delayed"),
    (31, "disconnected"),
    (120, "disconnected"),
])
def test_connection_state_crosses_the_documented_boundaries(
    stack, age_seconds, expected
):
    _, end = run_with_pause(stack, iterations=2, pause_after=2)
    patients = get_patients(stack, end + timedelta(seconds=age_seconds))

    # Batch 2 is the last batch for every device, so all three share one age.
    for patient_id in (*LIVE_PATIENTS, PAUSED_PATIENT):
        assert patients[patient_id]["connection_state"] == expected


def test_paused_device_stops_gaining_reading_history(stack):
    _, _ = run_with_pause(stack, iterations=10, pause_after=2)
    readings = stack.tables.Table(READINGS_TABLE)

    paused = readings.query(
        KeyConditionExpression=Key("patient_id").eq(PAUSED_PATIENT)
    )["Items"]
    assert len(paused) == 2
    assert [item["reading_time"][:20] for item in paused] == [
        iso_z(START)[:20],
        iso_z(START + timedelta(seconds=INTERVAL_SECONDS))[:20],
    ]

    for patient_id in LIVE_PATIENTS:
        live = readings.query(
            KeyConditionExpression=Key("patient_id").eq(patient_id)
        )["Items"]
        assert len(live) == 10


def test_the_other_devices_keep_being_accepted_after_the_pause(stack):
    counts, _ = run_with_pause(stack, iterations=6, pause_after=2)

    assert counts[:2] == [
        {"accepted": 3, "rejected": 0, "duplicate": 0, "errors": []}
    ] * 2
    assert counts[2:] == [
        {"accepted": 2, "rejected": 0, "duplicate": 0, "errors": []}
    ] * 4


def test_connection_state_is_derived_at_read_time_and_never_stored(stack):
    _, end = run_with_pause(stack)
    stored = stack.tables.Table(PATIENTS_TABLE).get_item(
        Key={"patient_id": PAUSED_PATIENT}
    )["Item"]
    assert "connection_state" not in stored

    # Same stored row, two different read times, two different states.
    assert get_patients(stack, end)[PAUSED_PATIENT]["connection_state"] == (
        "disconnected"
    )
    earlier = datetime.fromisoformat(stored["latest_reading_at"][:-1] + "+00:00")
    assert get_patients(stack, earlier)[PAUSED_PATIENT]["connection_state"] == (
        "connected"
    )


def test_a_resumed_device_returns_to_connected(stack):
    _, end = run_with_pause(stack, iterations=10, pause_after=2)
    assert get_patients(stack, end)[PAUSED_PATIENT]["connection_state"] == (
        "disconnected"
    )

    resumed, _ = simulate(
        stack.simulator,
        ["--iterations", "1", "--interval", str(INTERVAL_SECONDS)],
        seed=29,
    )
    resumed_at = end + timedelta(seconds=INTERVAL_SECONDS)
    batch = json.loads(resumed[0])
    for reading in batch["readings"]:
        reading["timestamp"] = iso_z(resumed_at)
    ingest_batches(stack, [json.dumps(batch)])

    patients = get_patients(stack, resumed_at)
    assert patients[PAUSED_PATIENT]["connection_state"] == "connected"
    assert patients[PAUSED_PATIENT]["latest_reading_at"] == iso_z(resumed_at)
