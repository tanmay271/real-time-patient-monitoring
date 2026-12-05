"""Store alert episodes in the alerts table."""

from datetime import UTC, datetime
from uuid import NAMESPACE_URL, uuid5

from boto3.dynamodb.conditions import Attr, Key

from ingest.alerts import RULES


def _query_alert_keys(table, patient_rule, status):
    query = {
        "IndexName": "GSI1",
        "KeyConditionExpression": Key("patient_rule").eq(patient_rule) & Key("status").eq(status),
        "ProjectionExpression": "alert_id",
    }
    while True:
        page = table.query(**query)
        yield from page.get("Items", [])
        last_key = page.get("LastEvaluatedKey")
        if not last_key:
            return
        query["ExclusiveStartKey"] = last_key


def _has_active_alert(table, patient_rule):
    for status in ("active", "acknowledged"):
        for hit in _query_alert_keys(table, patient_rule, status):
            row = table.get_item(Key=hit, ConsistentRead=True).get("Item", {})
            if row.get("status") in ("active", "acknowledged"):
                return True
    return False


def create_alert(table, *, patient_id, episode_reading_id, match):
    """Create an active alert for a qualified rule and return the stored item.

    Return None when the rule has an active or acknowledged alert or the episode was
    already recorded. Use the same episode reading ID on retries and repeated
    calls for that episode, so a delayed GSI update cannot create another row.
    """
    rule = match["rule"]
    patient_rule = f"{patient_id}#{rule}"
    if _has_active_alert(table, patient_rule):
        return None

    item = build_alert_item(patient_id, episode_reading_id, match)
    try:
        table.put_item(Item=item, ConditionExpression=Attr("alert_id").not_exists())
    except table.meta.client.exceptions.ConditionalCheckFailedException:
        return None
    return item


def build_alert_item(patient_id, episode_reading_id, match):
    """Build an alert row for a transactional ingestion write."""
    patient_rule = f"{patient_id}#{match['rule']}"
    episode_uuid = uuid5(NAMESPACE_URL, f"{patient_rule}#{episode_reading_id}")
    return {
        "alert_id": f"a-{episode_uuid.hex}",
        "patient_id": patient_id,
        "rule": match["rule"],
        "severity": match["severity"],
        "status": "active",
        "patient_rule": patient_rule,
        "created_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "acknowledged_by": None,
        "acknowledged_at": None,
        "resolved_at": None,
    }


def resolve_patient_alerts(table, patient_id):
    """Resolve acknowledged alerts after the caller confirms debounce readiness.

    Thresholds and lifecycle rules are educational project settings, not clinical guidance.
    Return the IDs of the alerts this call resolved. The GSI1 read is eventually
    consistent, so a just-acknowledged alert can be missed; a later call made
    while the patient stays normal resolves it. Call this only for a patient
    whose normal streak is current.
    """
    resolved_ids = []
    for rule in RULES:
        for hit in _query_alert_keys(table, f"{patient_id}#{rule}", "acknowledged"):
            try:
                table.update_item(
                    Key=hit,
                    UpdateExpression="SET #status = :resolved, resolved_at = :now",
                    ConditionExpression="attribute_exists(alert_id) AND #status = :acknowledged",
                    ExpressionAttributeNames={"#status": "status"},
                    ExpressionAttributeValues={
                        ":resolved": "resolved",
                        ":now": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        ":acknowledged": "acknowledged",
                    },
                )
            except table.meta.client.exceptions.ConditionalCheckFailedException:
                continue
            resolved_ids.append(hit["alert_id"])
    return resolved_ids
