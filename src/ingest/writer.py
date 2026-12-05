"""Persist validated readings: Decimal conversion, readings write, patients update.

Item shapes and the TTL rule come from docs/table-design.md. Every number that
reaches DynamoDB goes through decimal.Decimal; a float is a bug and is refused.
"""

from datetime import datetime, timezone
from decimal import Decimal

import boto3
from botocore.exceptions import ClientError

# Seven-day retention from docs/table-design.md ("TTL on readings"): expires_at
# is the reading's own timestamp plus this many seconds, not receipt time.
RETENTION_SECONDS = 604800

VITAL_FIELDS = ("heart_rate", "spo2", "temperature_c", "systolic_bp", "diastolic_bp")


class ReadingCollision(Exception):
    """A different reading already occupies this patient's timestamp."""


def to_decimal(value):
    """Return value as a Decimal without ever passing through a float."""
    if isinstance(value, bool) or isinstance(value, float):
        raise TypeError("numeric value must be an int or Decimal")
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    raise TypeError("numeric value must be an int or Decimal")


def _expires_at(timestamp):
    reading_time = datetime.strptime(timestamp, "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=timezone.utc
    )
    return Decimal(int(reading_time.timestamp()) + RETENTION_SECONDS)


def build_reading_item(reading):
    """Return the readings-table item for one validated reading."""
    item = {
        "patient_id": reading["patient_id"],
        # The wire field "timestamp" is stored as the sort key "reading_time".
        "reading_time": reading["timestamp"],
        "reading_id": reading["reading_id"],
        "device_id": reading["device_id"],
        "expires_at": _expires_at(reading["timestamp"]),
    }
    for field in VITAL_FIELDS:
        item[field] = to_decimal(reading[field])
    return item


def build_patient_update(reading):
    """Return (UpdateExpression, ExpressionAttributeValues) for patients.

    Only the latest-reading attributes are set. status, consecutive_abnormal
    and consecutive_normal belong to the ALR tasks and are never named here.
    """
    values = {
        ":device_id": reading["device_id"],
        ":latest_reading_at": reading["timestamp"],
        ":latest_reading_id": reading["reading_id"],
    }
    assignments = [
        "device_id = :device_id",
        "latest_reading_at = :latest_reading_at",
        "latest_reading_id = :latest_reading_id",
    ]
    for field in VITAL_FIELDS:
        values[f":{field}"] = to_decimal(reading[field])
        assignments.append(f"{field} = :{field}")
    return "SET " + ", ".join(assignments), values


def write_reading(tables, reading):
    """Write one validated reading to readings, then update the patient.

    `tables` maps "patients" and "readings" to table names. The DynamoDB
    resource is created per call so tests control region and credentials.

    The table key has second resolution. Reject a key collision rather than
    overwriting an earlier reading. ING-04 distinguishes an exact retry from a
    different reading at the same key.
    """
    db = boto3.resource("dynamodb")

    try:
        db.Table(tables["readings"]).put_item(
            Item=build_reading_item(reading),
            ConditionExpression=(
                "attribute_not_exists(patient_id) AND attribute_not_exists(reading_id)"
            ),
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            raise
        raise ReadingCollision from None

    expression, values = build_patient_update(reading)
    # UpdateItem upserts: for a patient with no item yet this creates one
    # without status or the consecutive counters, which the ALR tasks own. The
    # seed data pre-creates all three patients, so this is only an edge case.
    try:
        db.Table(tables["patients"]).update_item(
            Key={"patient_id": reading["patient_id"]},
            UpdateExpression=expression,
            ConditionExpression=(
                "attribute_not_exists(latest_reading_at) OR "
                "latest_reading_at < :latest_reading_at"
            ),
            ExpressionAttributeValues=values,
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            raise
