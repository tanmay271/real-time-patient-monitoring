"""Commit a reading, current alert state, and alert lifecycle changes together."""

from datetime import UTC, datetime
import random
import time
import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from ingest import alert_store, alerts, config, debounce, writer


MAX_TRANSACTION_ATTEMPTS = 8


def _previous_readings(table, reading, count):
    if count <= 0:
        return []
    page = table.query(
        KeyConditionExpression=(
            Key("patient_id").eq(reading["patient_id"])
            & Key("reading_time").lt(reading["timestamp"])
        ),
        ScanIndexForward=False,
        ConsistentRead=True,
        Limit=count,
    )
    return page.get("Items", [])


def _existing_open_alert(table, patient_id, rule):
    patient_rule = f"{patient_id}#{rule}"
    for status in ("active", "acknowledged"):
        for hit in alert_store._query_alert_keys(table, patient_rule, status):
            row = table.get_item(Key=hit, ConsistentRead=True).get("Item")
            if row and row.get("status") in ("active", "acknowledged"):
                return row
    return None


def _alert_changes(table, patient, reading, result):
    open_ids = dict(patient.get("open_alert_ids", {}))
    emitted = dict(patient.get("emitted_episode_rules", {}))
    changes = []

    if not alerts.evaluate_reading(reading):
        emitted.clear()
        if result.ready_to_resolve:
            for rule, alert_id in list(open_ids.items()):
                row = table.get_item(Key={"alert_id": alert_id}, ConsistentRead=True).get("Item")
                if row is None or row.get("status") == "resolved":
                    del open_ids[rule]
                elif row.get("status") == "acknowledged":
                    changes.append({"Update": {
                        "TableName": table.name,
                        "Key": {"alert_id": alert_id},
                        "UpdateExpression": "SET #status = :resolved, resolved_at = :now",
                        "ConditionExpression": "#status = :acknowledged",
                        "ExpressionAttributeNames": {"#status": "status"},
                        "ExpressionAttributeValues": {
                            ":resolved": "resolved",
                            ":acknowledged": "acknowledged",
                            ":now": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        },
                    }})
                    del open_ids[rule]
        return open_ids, emitted, changes

    current_rules = {match["rule"] for match in alerts.evaluate_reading(reading)}
    emitted = {rule: alert_id for rule, alert_id in emitted.items() if rule in current_rules}
    for match in result.eligible_rules:
        rule = match["rule"]
        if rule in emitted:
            continue
        existing_id = open_ids.get(rule)
        if existing_id:
            existing = table.get_item(
                Key={"alert_id": existing_id}, ConsistentRead=True
            ).get("Item")
            if existing and existing.get("status") in ("active", "acknowledged"):
                emitted[rule] = existing_id
                continue
        else:
            existing = _existing_open_alert(table, reading["patient_id"], rule)
            if existing:
                open_ids[rule] = existing["alert_id"]
                emitted[rule] = existing["alert_id"]
                continue

        item = alert_store.build_alert_item(
            reading["patient_id"], reading["reading_id"], match
        )
        changes.append({"Put": {
            "TableName": table.name,
            "Item": item,
            "ConditionExpression": "attribute_not_exists(alert_id)",
        }})
        open_ids[rule] = item["alert_id"]
        emitted[rule] = item["alert_id"]
    return open_ids, emitted, changes


def _new_reading_transaction(db, tables, reading, patient, previous):
    result = debounce.advance_debounce(patient, reading, previous)
    alert_table = db.Table(tables["alerts"])
    open_ids, emitted, alert_changes = _alert_changes(alert_table, patient, reading, result)

    expression, values = writer.build_patient_update(reading)
    expression += (
        ", #status = :status, consecutive_abnormal = :abnormal"
        ", consecutive_normal = :normal, open_alert_ids = :open_ids"
        ", emitted_episode_rules = :emitted"
    )
    matches = alerts.evaluate_reading(reading)
    status = "normal"
    if matches:
        status = "critical" if any(m["severity"] == "critical" for m in matches) else "warning"
    values.update({
        ":status": status,
        ":abnormal": result.patient_updates["consecutive_abnormal"],
        ":normal": result.patient_updates["consecutive_normal"],
        ":open_ids": open_ids,
        ":emitted": emitted,
    })
    if "latest_reading_at" in patient:
        condition = "latest_reading_at = :previous_time"
        values[":previous_time"] = patient["latest_reading_at"]
    else:
        condition = "attribute_not_exists(latest_reading_at)"

    put = {"Put": {
        "TableName": tables["readings"],
        "Item": writer.build_reading_item(reading),
        "ConditionExpression": "attribute_not_exists(patient_id)",
    }}
    update = {"Update": {
        "TableName": tables["patients"],
        "Key": {"patient_id": reading["patient_id"]},
        "UpdateExpression": expression,
        "ConditionExpression": condition,
        "ExpressionAttributeNames": {"#status": "status"},
        "ExpressionAttributeValues": values,
    }}
    db.meta.client.transact_write_items(
        TransactItems=[put, update, *alert_changes]
    )


def _classify_existing(db, tables, reading):
    stored = db.Table(tables["readings"]).get_item(
        Key={"patient_id": reading["patient_id"], "reading_time": reading["timestamp"]},
        ConsistentRead=True,
    ).get("Item")
    if stored is None:
        return None
    if stored.get("reading_id") != reading["reading_id"]:
        raise writer.ReadingCollision
    return False


def write_reading(tables, reading):
    """Store an accepted current reading with its alert effects in one transaction."""
    db = writer.get_dynamodb_resource()
    patient_table = db.Table(tables["patients"])
    history_table = db.Table(tables["readings"])
    for attempt in range(MAX_TRANSACTION_ATTEMPTS):
        patient = patient_table.get_item(
            Key={"patient_id": reading["patient_id"]}, ConsistentRead=True
        ).get("Item", {})
        if patient.get("latest_reading_at", "") >= reading["timestamp"]:
            return writer.write_reading(
                {"patients": tables["patients"], "readings": tables["readings"]},
                reading,
            )

        # A normal reading cannot qualify an alert, so its debounce update
        # needs only the patient snapshot. Avoid a history query on the common
        # path while retaining the same query for abnormal rule windows.
        previous = (
            _previous_readings(
                history_table, reading, max(0, config.DEBOUNCE_ABNORMAL_READINGS - 1)
            )
            if alerts.evaluate_reading(reading) else []
        )
        try:
            _new_reading_transaction(db, tables, reading, patient, previous)
            return True
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "TransactionCanceledException":
                raise
            existing = _classify_existing(db, tables, reading)
            if existing is not None:
                return existing
            reasons = exc.response.get("CancellationReasons", [])
            # A failed alert condition is a real write failure. Only a
            # conflicting history key, changed patient snapshot, or DynamoDB
            # transaction conflict can settle after another attempt.
            if any(reason.get("Code") == "ConditionalCheckFailed" for reason in reasons[2:]):
                raise
            retryable = any(reason.get("Code") == "TransactionConflict" for reason in reasons)
            retryable |= any(
                reason.get("Code") == "ConditionalCheckFailed" for reason in reasons[:2]
            )
            if not retryable:
                raise
            if attempt == MAX_TRANSACTION_ATTEMPTS - 1:
                raise RuntimeError("reading transaction did not settle after retries") from exc
            time.sleep(random.uniform(0, min(0.25, 0.01 * 2**attempt)))
