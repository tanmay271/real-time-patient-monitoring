"""Persist validated readings: Decimal conversion, readings write, patients update.

Item shapes and the TTL rule come from docs/table-design.md. Every number that
reaches DynamoDB goes through decimal.Decimal; a float is a bug and is refused.
"""

from datetime import datetime, timezone
from decimal import Decimal
import os
import random
import time

import boto3
from botocore.exceptions import ClientError

_DYNAMODB_RESOURCE = None


def get_dynamodb_resource():
    """Reuse one DynamoDB resource/pool per warm Lambda container; stay fresh in tests."""
    global _DYNAMODB_RESOURCE
    if os.environ.get("AWS_LAMBDA_FUNCTION_NAME"):
        if _DYNAMODB_RESOURCE is None:
            _DYNAMODB_RESOURCE = boto3.resource("dynamodb")
        return _DYNAMODB_RESOURCE
    return boto3.resource("dynamodb")

# Seven-day retention from docs/table-design.md ("TTL on readings"): expires_at
# is the reading's own timestamp plus this many seconds, not receipt time.
RETENTION_SECONDS = 604800

VITAL_FIELDS = ("heart_rate", "spo2", "temperature_c", "systolic_bp", "diastolic_bp")


class ReadingCollision(Exception):
    """A different reading already occupies this patient's timestamp."""


def _transact_with_retry(db, put, update):
    """Retry only transaction conflicts, with bounded jittered backoff."""
    delays_ms = (0, 25, 50, 100)
    for delay_ms in delays_ms:
        if delay_ms:
            time.sleep(random.randint(delay_ms // 2, delay_ms) / 1000)
        try:
            return db.meta.client.transact_write_items(
                TransactItems=[{"Put": put}, {"Update": update}]
            )
        except ClientError as exc:
            reasons = exc.response.get("CancellationReasons", [])
            conflict = (
                exc.response.get("Error", {}).get("Code") == "TransactionCanceledException"
                and any(reason.get("Code") == "TransactionConflict" for reason in reasons)
            )
            if not conflict or delay_ms == delays_ms[-1]:
                raise


def _stored_value(value):
    """Accept native resource values and typed transaction failure values."""
    if isinstance(value, dict):
        if "S" in value:
            return value["S"]
        if "N" in value:
            return Decimal(value["N"])
    return value


def _repair_patient(db, tables, stored):
    """Restore current state from the stored row after a same-ID retry."""
    reading = {
        "patient_id": _stored_value(stored["patient_id"]),
        "timestamp": _stored_value(stored["reading_time"]),
        "reading_id": _stored_value(stored["reading_id"]),
        "device_id": _stored_value(stored["device_id"]),
    }
    for field in VITAL_FIELDS:
        reading[field] = _stored_value(stored[field])
    expression, values = build_patient_update(reading)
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


def write_late_reading(tables, reading, db=None):
    """Store history alone when a strongly read patient state is already newer."""
    if db is None:
        db = get_dynamodb_resource()
    table = db.Table(tables["readings"])
    put = {
        "Item": build_reading_item(reading),
        "ConditionExpression": (
            "attribute_not_exists(patient_id) AND attribute_not_exists(reading_id)"
        ),
        "ReturnValuesOnConditionCheckFailure": "ALL_OLD",
    }
    for delay_ms in (0, 25, 50, 100):
        if delay_ms:
            time.sleep(random.randint(delay_ms // 2, delay_ms) / 1000)
        try:
            table.put_item(**put)
            return True
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code")
            if code == "TransactionConflictException" and delay_ms != 100:
                continue
            if code != "ConditionalCheckFailedException":
                raise
            old = exc.response.get("Item") or {}
            old_id = _stored_value(old.get("reading_id"))
            if old_id is None:
                raise
            if old_id != reading["reading_id"]:
                raise ReadingCollision from None
            _repair_patient(db, tables, old)
            return False


def write_reading(tables, reading):
    """Atomically store a new reading and advance current state if newer.

    `tables` maps "patients" and "readings" to table names. The DynamoDB
    resource comes from get_dynamodb_resource(), so a warm Lambda container
    reuses one client while tests still control region and credentials.
    A retry of the same key and reading ID returns False. A different reading
    at that key is rejected. A late reading is retained without moving the
    patient state backward. Other write failures leave neither item changed.
    """
    if "alerts" in tables:
        from ingest import integrated_writer

        return integrated_writer.write_reading(tables, reading)

    db = get_dynamodb_resource()
    item = build_reading_item(reading)
    expression, values = build_patient_update(reading)
    put = {
        "TableName": tables["readings"],
        "Item": item,
        "ConditionExpression": (
            "attribute_not_exists(patient_id) AND attribute_not_exists(reading_id)"
        ),
        "ReturnValuesOnConditionCheckFailure": "ALL_OLD",
    }
    update = {
        "TableName": tables["patients"],
        "Key": {"patient_id": reading["patient_id"]},
        "UpdateExpression": expression,
        "ConditionExpression": (
            "attribute_not_exists(latest_reading_at) OR "
            "latest_reading_at < :latest_reading_at"
        ),
        "ExpressionAttributeValues": values,
    }
    try:
        _transact_with_retry(db, put, update)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "TransactionCanceledException":
            raise
        reasons = exc.response.get("CancellationReasons", [])
        if len(reasons) != 2 or any(
            reason.get("Code") not in ("None", "ConditionalCheckFailed")
            for reason in reasons
        ):
            raise
        if reasons[0].get("Code") == "ConditionalCheckFailed":
            old = reasons[0].get("Item") or {}
            old_id = _stored_value(old.get("reading_id"))
            if old_id is None:
                raise
            if old_id != reading["reading_id"]:
                raise ReadingCollision from None
            _repair_patient(db, tables, old)
            return False
        if reasons[1].get("Code") != "ConditionalCheckFailed":
            raise
        # A newer patient update won the race. History is still retained.
        return write_late_reading(tables, reading, db=db)
    return True
