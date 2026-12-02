"""Seed synthetic sample items into a task or personal stack."""

import argparse
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import sys
import uuid

import boto3
from botocore.exceptions import ClientError


REGION = "us-east-1"
PATIENT_IDS = ("P001", "P002", "P003")
PATIENT_LOGICAL_IDS = {
    "PatientsTable": "patients",
    "ReadingsTable": "readings",
    "AlertsTable": "alerts",
}
ALERT_NAMESPACE = uuid.UUID("d7a4dd62-31df-4cc9-a8c6-bb05ee627d25")
ALERT_NAME = "dat05-resolved-low-spo2-p001"


class SeedError(Exception):
    """Raised when stack resources or seeded items cannot be verified."""


def _timestamp(value):
    if value.tzinfo is None or value.utcoffset() is None:
        raise SeedError("seed time must be timezone-aware")
    return value.astimezone(timezone.utc).replace(microsecond=0).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def _put_if_absent(table, item, key_attribute):
    try:
        table.put_item(
            Item=item,
            ConditionExpression=f"attribute_not_exists({key_attribute})",
        )
        return True
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return False
        raise SeedError("could not write sample item") from exc


def _get_verified(table, key, expected=None, require_match=False):
    try:
        response = table.get_item(Key=key, ConsistentRead=True)
    except ClientError as exc:
        raise SeedError("could not retrieve sample item") from exc
    actual = response.get("Item")
    if actual is None:
        raise SeedError("seeded item could not be retrieved")
    if require_match and expected is not None and actual != expected:
        raise SeedError("retrieved item did not match the written item")
    return actual


def resolve_tables(cfn_client, stack_name):
    """Resolve physical DynamoDB table names from their stack logical IDs."""
    found = {}
    try:
        paginator = cfn_client.get_paginator("list_stack_resources")
        for page in paginator.paginate(StackName=stack_name):
            for resource in page.get("StackResourceSummaries", []):
                role = PATIENT_LOGICAL_IDS.get(resource.get("LogicalResourceId"))
                if role and resource.get("PhysicalResourceId"):
                    found[role] = resource["PhysicalResourceId"]
    except ClientError as exc:
        raise SeedError("could not list stack resources") from exc

    for logical_id, role in PATIENT_LOGICAL_IDS.items():
        if role not in found:
            raise SeedError(f"stack is missing logical resource {logical_id}")
    return found


def seed(dynamodb_resource, tables, now):
    """Create the sample records once and verify each using a consistent read."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise SeedError("seed time must be timezone-aware")
    now = now.astimezone(timezone.utc).replace(microsecond=0)
    now_text = _timestamp(now)
    patient_table = dynamodb_resource.Table(tables["patients"])
    reading_table = dynamodb_resource.Table(tables["readings"])
    alert_table = dynamodb_resource.Table(tables["alerts"])

    # These values are educational project data, not clinical guidance.
    vitals = {
        "P001": (72, 97, Decimal("36.8"), 118, 76),
        "P002": (78, 98, Decimal("36.7"), 122, 80),
        "P003": (74, 97, Decimal("36.9"), 116, 74),
    }
    patients = {}
    results = []
    for patient_id in PATIENT_IDS:
        heart_rate, spo2, temperature, systolic, diastolic = vitals[patient_id]
        item = {
            "patient_id": patient_id,
            "device_id": f"DEV-{patient_id}-01",
            "latest_reading_at": now_text,
            "latest_reading_id": f"r-{uuid.uuid4().hex}",
            "heart_rate": Decimal(heart_rate),
            "spo2": Decimal(spo2),
            "temperature_c": temperature,
            "systolic_bp": Decimal(systolic),
            "diastolic_bp": Decimal(diastolic),
            "status": "normal",
            "consecutive_abnormal": Decimal(0),
            "consecutive_normal": Decimal(3),
        }
        written = _put_if_absent(patient_table, item, "patient_id")
        stored = _get_verified(
            patient_table,
            {"patient_id": patient_id},
            item,
            require_match=written,
        )
        patients[patient_id] = stored
        results.append({
            "table": "patients",
            "key": {"patient_id": patient_id},
            "written": written,
            "found": True,
        })

    patient = patients["P001"]
    reading_time = patient["latest_reading_at"]
    reading_datetime = datetime.strptime(
        reading_time, "%Y-%m-%dT%H:%M:%SZ"
    ).replace(tzinfo=timezone.utc)
    epoch_delta = reading_datetime - datetime(1970, 1, 1, tzinfo=timezone.utc)
    epoch = epoch_delta.days * 86400 + epoch_delta.seconds
    reading = {
        "patient_id": "P001",
        "reading_time": reading_time,
        "reading_id": patient["latest_reading_id"],
        "device_id": patient["device_id"],
        "heart_rate": patient["heart_rate"],
        "spo2": patient["spo2"],
        "temperature_c": patient["temperature_c"],
        "systolic_bp": patient["systolic_bp"],
        "diastolic_bp": patient["diastolic_bp"],
        "expires_at": Decimal(int(epoch) + 604800),
    }
    reading_written = _put_if_absent(reading_table, reading, "reading_id")
    reading_key = {"patient_id": "P001", "reading_time": reading_time}
    stored_reading = _get_verified(
        reading_table, reading_key, reading, require_match=reading_written
    )
    if (
        not reading_written
        and stored_reading.get("reading_id") != patient["latest_reading_id"]
    ):
        raise SeedError("existing reading at the seed key has a different reading_id")
    results.append({
        "table": "readings",
        "key": reading_key,
        "written": reading_written,
        "found": True,
    })

    alert_id = f"a-{uuid.uuid5(ALERT_NAMESPACE, ALERT_NAME).hex}"
    alert = {
        "alert_id": alert_id,
        "patient_id": "P001",
        "rule": "low_spo2",
        "severity": "critical",
        "status": "resolved",
        "patient_rule": "P001#low_spo2",
        "created_at": _timestamp(now - timedelta(minutes=3)),
        "acknowledged_by": "operator@example.test",
        "acknowledged_at": _timestamp(now - timedelta(minutes=2)),
        "resolved_at": _timestamp(now - timedelta(minutes=1)),
    }
    alert_written = _put_if_absent(alert_table, alert, "alert_id")
    alert_key = {"alert_id": alert_id}
    _get_verified(alert_table, alert_key, alert, require_match=alert_written)
    results.append({
        "table": "alerts",
        "key": alert_key,
        "written": alert_written,
        "found": True,
    })
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description="Seed synthetic sample data.")
    parser.add_argument("--stack-name", required=True)
    args = parser.parse_args(argv)
    try:
        session = boto3.Session(region_name=REGION)
        tables = resolve_tables(session.client("cloudformation"), args.stack_name)
        results = seed(
            session.resource("dynamodb"),
            tables,
            datetime.now(timezone.utc).replace(microsecond=0),
        )
        for result in results:
            print(json.dumps(result, sort_keys=True))
        return 0
    except SeedError as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
