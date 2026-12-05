"""ALR-05: automatic resolution of acknowledged alerts after M normal readings."""

import re
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import boto3
import pytest
from moto import mock_aws


REPO_ROOT = Path(__file__).resolve().parents[2]
READING_ONE = "r-" + "1" * 32
READING_TWO = "r-" + "2" * 32
ACTOR = "user-one@example.com"
ACK_AT = "2026-11-17T14:22:03Z"
NORMAL = {
    "heart_rate": 78,
    "spo2": 97,
    "temperature_c": Decimal("36.5"),
    "systolic_bp": 125,
    "diastolic_bp": 82,
}
LOW_SPO2 = {**NORMAL, "spo2": 85}


@pytest.fixture
def modules(monkeypatch):
    monkeypatch.syspath_prepend(str(REPO_ROOT / "src"))
    from ingest import alert_store, alerts, config, debounce

    return alert_store, alerts, config, debounce


@pytest.fixture
def alerts_table(monkeypatch):
    for name in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        yield dynamodb.create_table(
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


def _create(modules, table, patient_id="P002", rule="low_spo2", episode=READING_ONE):
    alert_store = modules[0]
    return alert_store.create_alert(
        table,
        patient_id=patient_id,
        episode_reading_id=episode,
        match={"rule": rule, "severity": "warning"},
    )


def _acknowledge(table, item):
    table.update_item(
        Key={"alert_id": item["alert_id"]},
        UpdateExpression="SET #status = :s, acknowledged_by = :by, acknowledged_at = :at",
        ExpressionAttributeNames={"#status": "status"},
        ExpressionAttributeValues={":s": "acknowledged", ":by": ACTOR, ":at": ACK_AT},
    )


def _row(table, item):
    return table.get_item(Key={"alert_id": item["alert_id"]}, ConsistentRead=True)["Item"]


def test_resolves_acknowledged_alert_and_preserves_the_row(modules, alerts_table):
    created = _create(modules, alerts_table)
    _acknowledge(alerts_table, created)
    before = _row(alerts_table, created)

    before_time = datetime.now(UTC).replace(microsecond=0)
    resolved = modules[0].resolve_patient_alerts(alerts_table, "P002")
    after_time = datetime.now(UTC).replace(microsecond=0)

    assert resolved == [created["alert_id"]]
    row = _row(alerts_table, created)
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", row["resolved_at"])
    resolved_at = datetime.strptime(row["resolved_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    assert before_time <= resolved_at <= after_time
    assert row == {**before, "status": "resolved", "resolved_at": row["resolved_at"]}
    assert row["acknowledged_by"] == ACTOR
    assert row["acknowledged_at"] == ACK_AT
    assert _row(alerts_table, created)["alert_id"] == created["alert_id"]


def test_acknowledgement_identity_is_kept_after_resolution(modules, alerts_table):
    created = _create(modules, alerts_table)
    _acknowledge(alerts_table, created)
    modules[0].resolve_patient_alerts(alerts_table, "P002")
    row = _row(alerts_table, created)
    assert (row["acknowledged_by"], row["acknowledged_at"]) == (ACTOR, ACK_AT)


def test_active_alert_is_not_resolved_automatically(modules, alerts_table):
    created = _create(modules, alerts_table)
    assert modules[0].resolve_patient_alerts(alerts_table, "P002") == []
    assert _row(alerts_table, created) == created


def test_only_the_named_patient_is_resolved_across_rules(modules, alerts_table):
    mine = _create(modules, alerts_table)
    fever = _create(modules, alerts_table, rule="fever")
    other = _create(modules, alerts_table, patient_id="P003")
    for item in (mine, fever, other):
        _acknowledge(alerts_table, item)

    resolved = modules[0].resolve_patient_alerts(alerts_table, "P002")

    assert sorted(resolved) == sorted([mine["alert_id"], fever["alert_id"]])
    assert _row(alerts_table, mine)["status"] == "resolved"
    assert _row(alerts_table, fever)["status"] == "resolved"
    assert _row(alerts_table, other)["status"] == "acknowledged"
    assert _row(alerts_table, other)["resolved_at"] is None


def test_second_call_is_a_no_op_and_keeps_resolved_at(modules, alerts_table):
    created = _create(modules, alerts_table)
    _acknowledge(alerts_table, created)
    modules[0].resolve_patient_alerts(alerts_table, "P002")
    first = _row(alerts_table, created)

    assert modules[0].resolve_patient_alerts(alerts_table, "P002") == []
    assert _row(alerts_table, created) == first


def test_stale_index_hit_does_not_overwrite_a_changed_row(modules, alerts_table, monkeypatch):
    created = _create(modules, alerts_table)
    _acknowledge(alerts_table, created)
    # The index still reports an acknowledged row, but the row has since resolved.
    alerts_table.update_item(
        Key={"alert_id": created["alert_id"]},
        UpdateExpression="SET #status = :s, resolved_at = :at",
        ExpressionAttributeNames={"#status": "status"},
        ExpressionAttributeValues={":s": "resolved", ":at": "2026-11-17T15:00:00Z"},
    )
    key = {"alert_id": created["alert_id"]}
    real_client = alerts_table.meta.client
    real_paginator = real_client.get_paginator

    class StalePaginator:
        def paginate(self, **kwargs):
            return [{"Items": [key]}]

    monkeypatch.setattr(real_client, "get_paginator", lambda name: StalePaginator())
    assert modules[0].resolve_patient_alerts(alerts_table, "P002") == []
    monkeypatch.setattr(real_client, "get_paginator", real_paginator)
    assert _row(alerts_table, created)["resolved_at"] == "2026-11-17T15:00:00Z"


def test_new_episode_after_resolution_gets_a_new_row(modules, alerts_table):
    first = _create(modules, alerts_table)
    _acknowledge(alerts_table, first)
    modules[0].resolve_patient_alerts(alerts_table, "P002")

    second = _create(modules, alerts_table, episode=READING_TWO)

    assert second is not None and second["alert_id"] != first["alert_id"]
    assert _row(alerts_table, first)["status"] == "resolved"
    assert _row(alerts_table, second)["status"] == "active"


def test_other_dynamodb_errors_reach_the_caller(modules, alerts_table, monkeypatch):
    created = _create(modules, alerts_table)
    _acknowledge(alerts_table, created)
    throttled = alerts_table.meta.client.exceptions.ProvisionedThroughputExceededException

    def fail(**kwargs):
        raise throttled({"Error": {"Code": "ProvisionedThroughputExceededException"}}, "UpdateItem")

    monkeypatch.setattr(alerts_table, "update_item", fail)
    monkeypatch.setattr(alerts_table.meta.client, "update_item", fail)
    with pytest.raises(throttled):
        modules[0].resolve_patient_alerts(alerts_table, "P002")
    assert _row(alerts_table, created)["status"] == "acknowledged"


def test_recovery_after_m_normal_readings_resolves_and_abnormal_resets(modules, alerts_table):
    alert_store, _, config, debounce = modules
    created = _create(modules, alerts_table)
    _acknowledge(alerts_table, created)
    m = config.DEBOUNCE_NORMAL_READINGS

    patient = {"consecutive_abnormal": Decimal(2), "consecutive_normal": Decimal(0)}
    sequence = [NORMAL] * (m - 1) + [LOW_SPO2] + [NORMAL] * m
    resolved_after = None
    for index, reading in enumerate(sequence, start=1):
        result = debounce.advance_debounce(patient, reading, [])
        patient = result.patient_updates
        if result.ready_to_resolve:
            alert_store.resolve_patient_alerts(alerts_table, "P002")
            resolved_after = resolved_after or index
        else:
            assert _row(alerts_table, created)["status"] == "acknowledged"

    assert resolved_after == len(sequence)
    assert _row(alerts_table, created)["status"] == "resolved"
