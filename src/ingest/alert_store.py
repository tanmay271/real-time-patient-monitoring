"""Store alert episodes in the alerts table."""

from datetime import UTC, datetime
from uuid import NAMESPACE_URL, uuid5

from boto3.dynamodb.conditions import Attr, Key


def _has_active_alert(table, patient_rule):
    pages = table.meta.client.get_paginator("query").paginate(
        TableName=table.name,
        IndexName="GSI1",
        KeyConditionExpression=Key("patient_rule").eq(patient_rule) & Key("status").eq("active"),
        ProjectionExpression="alert_id",
    )
    for page in pages:
        for hit in page["Items"]:
            # The index can still show a row after its status has changed.
            row = table.get_item(Key=hit, ConsistentRead=True).get("Item", {})
            if row.get("status") == "active":
                return True
    return False


def create_alert(table, *, patient_id, episode_reading_id, match):
    """Create an active alert for a qualified rule and return the stored item.

    Return None when the rule already has an active alert or the episode was
    already recorded. Use the same episode reading ID on retries and repeated
    calls for that episode, so a delayed GSI update cannot create another row.
    """
    rule = match["rule"]
    patient_rule = f"{patient_id}#{rule}"
    if _has_active_alert(table, patient_rule):
        return None

    episode_uuid = uuid5(NAMESPACE_URL, f"{patient_rule}#{episode_reading_id}")
    item = {
        "alert_id": f"a-{episode_uuid.hex}",
        "patient_id": patient_id,
        "rule": rule,
        "severity": match["severity"],
        "status": "active",
        "patient_rule": patient_rule,
        "created_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "acknowledged_by": None,
        "acknowledged_at": None,
        "resolved_at": None,
    }
    try:
        table.put_item(Item=item, ConditionExpression=Attr("alert_id").not_exists())
    except table.meta.client.exceptions.ConditionalCheckFailedException:
        return None
    return item
