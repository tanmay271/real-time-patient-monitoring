"""Connect accepted ingestion writes to debounce and alert persistence."""

import boto3
from boto3.dynamodb.conditions import Key

from ingest import alert_store, config, debounce


def prepare_debounce(tables, reading):
    """Calculate debounce changes using state before this reading is stored."""
    db = boto3.resource("dynamodb")

    patient = db.Table(tables["patients"]).get_item(
        Key={"patient_id": reading["patient_id"]},
        ConsistentRead=True,
    ).get("Item", {})

    preceding_limit = max(config.DEBOUNCE_ABNORMAL_READINGS - 1, 0)
    preceding = []

    if preceding_limit:
        preceding = db.Table(tables["readings"]).query(
            KeyConditionExpression=(
                Key("patient_id").eq(reading["patient_id"])
                & Key("reading_time").lt(reading["timestamp"])
            ),
            ScanIndexForward=False,
            Limit=preceding_limit,
            ConsistentRead=True,
        )["Items"]

    return debounce.advance_debounce(patient, reading, preceding)


def is_current_reading(tables, reading):
    """Return whether this reading actually owns the patient current state."""
    db = boto3.resource("dynamodb")
    patient = db.Table(tables["patients"]).get_item(
        Key={"patient_id": reading["patient_id"]},
        ConsistentRead=True,
    ).get("Item", {})

    return patient.get("latest_reading_id") == reading["reading_id"]


def create_eligible_alerts(tables, reading, debounce_result):
    """Persist each rule that became eligible for this reading."""
    db = boto3.resource("dynamodb")
    table = db.Table(tables["alerts"])

    return [
        alert_store.create_alert(
            table,
            patient_id=reading["patient_id"],
            episode_reading_id=reading["reading_id"],
            match=match,
        )
        for match in debounce_result.eligible_rules
    ]