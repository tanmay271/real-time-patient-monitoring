"""Verify alert creation with the real GSI1 keys on a mocked DynamoDB table."""

import importlib.util
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import boto3
import pytest
from boto3.dynamodb.conditions import Key
from moto import mock_aws


REPO_ROOT = Path(__file__).resolve().parents[2]
FIRST_READING = "r-" + "1" * 32
SECOND_READING = "r-" + "2" * 32
OXYGEN_MATCH = {"rule": "low_spo2", "severity": "warning"}


@pytest.fixture
def ingest_modules(monkeypatch):
    monkeypatch.syspath_prepend(str(REPO_ROOT / "src"))
    from ingest import alert_store, alerts, validation

    return alert_store, alerts, validation


@pytest.fixture
def alerts_table(monkeypatch):
    for name in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        table = dynamodb.create_table(
            TableName="example-alerts",
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[
                {"AttributeName": name, "AttributeType": "S"}
                for name in ("alert_id", "patient_rule", "status")
            ],
            KeySchema=[{"AttributeName": "alert_id", "KeyType": "HASH"}],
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
        yield table


def _create(ingest_modules, table, episode_reading_id=FIRST_READING, patient_id="P002", match=OXYGEN_MATCH):
    alert_store, _, _ = ingest_modules
    return alert_store.create_alert(
        table, patient_id=patient_id, episode_reading_id=episode_reading_id, match=match
    )


def _set_status(table, item, status):
    table.update_item(
        Key={"alert_id": item["alert_id"]},
        UpdateExpression="SET #status = :status",
        ExpressionAttributeNames={"#status": "status"},
        ExpressionAttributeValues={":status": status},
    )


def test_writes_the_alert_row_with_an_utc_creation_time(ingest_modules, alerts_table):
    before = datetime.now(UTC).replace(microsecond=0)
    created = _create(ingest_modules, alerts_table)
    after = datetime.now(UTC).replace(microsecond=0)

    assert re.fullmatch(r"a-[0-9a-f]{32}", created["alert_id"])
    created_at = datetime.strptime(created["created_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    assert before <= created_at <= after
    assert created == {
        "alert_id": created["alert_id"],
        "created_at": created["created_at"],
        "patient_id": "P002",
        "rule": "low_spo2",
        "severity": "warning",
        "status": "active",
        "patient_rule": "P002#low_spo2",
        "acknowledged_by": None,
        "acknowledged_at": None,
        "resolved_at": None,
    }
    assert alerts_table.get_item(Key={"alert_id": created["alert_id"]})["Item"] == created


def test_gsi_suppression_matches_both_patient_and_rule(ingest_modules, alerts_table):
    assert _create(ingest_modules, alerts_table)
    assert _create(ingest_modules, alerts_table, SECOND_READING) is None
    assert _create(ingest_modules, alerts_table, patient_id="P003")
    assert _create(ingest_modules, alerts_table, match={"rule": "fever", "severity": "critical"})


def test_acknowledged_alert_still_suppresses_a_second_open_row(ingest_modules, alerts_table):
    first = _create(ingest_modules, alerts_table)
    _set_status(alerts_table, first, "acknowledged")
    assert _create(ingest_modules, alerts_table, SECOND_READING) is None


@pytest.mark.parametrize("status", ["active", "acknowledged", "resolved"])
def test_stale_index_cannot_duplicate_or_overwrite_an_episode(ingest_modules, alerts_table, monkeypatch, status):
    created = _create(ingest_modules, alerts_table)
    _set_status(alerts_table, created, status)
    monkeypatch.setattr(alerts_table.meta.client, "query", lambda **kwargs: {"Items": []})

    critical = {"rule": "low_spo2", "severity": "critical"}
    assert _create(ingest_modules, alerts_table, match=critical) is None
    key = {"alert_id": created["alert_id"]}
    assert alerts_table.get_item(Key=key)["Item"] == {**created, "status": status}


def test_new_episode_can_be_recorded_while_index_still_shows_resolved_row(
    ingest_modules, alerts_table, monkeypatch
):
    first = _create(ingest_modules, alerts_table)
    _set_status(alerts_table, first, "resolved")
    key = {"alert_id": first["alert_id"]}
    monkeypatch.setattr(alerts_table.meta.client, "query", lambda **kwargs: {"Items": [key]})
    second = _create(ingest_modules, alerts_table, SECOND_READING)

    assert first["alert_id"] != second["alert_id"]
    assert alerts_table.get_item(Key=key)["Item"]["status"] == "resolved"


def test_write_error_is_available_to_the_caller(ingest_modules, alerts_table, monkeypatch):
    throttled = alerts_table.meta.client.exceptions.ProvisionedThroughputExceededException

    def fail_write(**kwargs):
        raise throttled({"Error": {"Code": "ProvisionedThroughputExceededException"}}, "PutItem")

    monkeypatch.setattr(alerts_table, "put_item", fail_write)
    with pytest.raises(throttled):
        _create(ingest_modules, alerts_table)


def test_twenty_falling_oxygen_batches_create_one_alert(ingest_modules, alerts_table, monkeypatch, capsys):
    alert_store, alerts, validation = ingest_modules
    path = REPO_ROOT / "simulator" / "simulator.py"
    spec = importlib.util.spec_from_file_location("project_simulator", path)
    simulator = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(simulator)

    simulated_time = datetime.now(UTC).replace(microsecond=0)

    def advance_time(interval):
        nonlocal simulated_time
        simulated_time += timedelta(seconds=interval)

    monkeypatch.setattr(simulator, "_now_utc", lambda: simulated_time)
    monkeypatch.setattr(simulator, "time", SimpleNamespace(sleep=advance_time))
    simulator.main(["--scenario", "falling_oxygen", "--iterations", "20", "--interval", "1"])
    batches = capsys.readouterr().out.splitlines()
    assert len(batches) == 20

    episode_ids = {}
    attempts = 0
    created = []
    for batch in batches:
        readings, errors = validation.validate_batch(batch, now=simulated_time)
        assert len(readings) == 3 and not errors
        for reading in readings:
            patient_id = reading["patient_id"]
            for match in alerts.evaluate_reading(reading):
                episode_reading_id = episode_ids.setdefault((patient_id, match["rule"]), reading["reading_id"])
                item = alert_store.create_alert(
                    alerts_table, patient_id=patient_id, episode_reading_id=episode_reading_id, match=match
                )
                attempts += 1
                if item is not None:
                    created.append(item)

    assert attempts > 1
    assert len(created) == 1
    saved = alerts_table.query(IndexName="GSI1", KeyConditionExpression=Key("patient_rule").eq("P002#low_spo2"))
    assert saved["Items"] == created
