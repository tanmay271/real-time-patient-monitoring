"""Lifecycle actions for alerts exposed by the API."""

import base64
import binascii
import json
import re
from datetime import timezone

from botocore.exceptions import ClientError


_ALERT_ID = re.compile(r"a-[0-9a-f]{32}")
_RESPONSE_FIELDS = (
    "alert_id",
    "patient_id",
    "rule",
    "severity",
    "status",
    "created_at",
    "acknowledged_by",
    "acknowledged_at",
    "resolved_at",
)


class _DuplicateKey(ValueError):
    pass


def _object_without_duplicate_keys(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise _DuplicateKey("duplicate key")
        value[key] = item
    return value


def _error(status_code, code, message):
    return status_code, {"error": {"code": code, "message": message}}


def _actor(event):
    if not isinstance(event, dict):
        return None
    request_context = event.get("requestContext")
    if not isinstance(request_context, dict):
        return None
    authorizer = request_context.get("authorizer")
    if not isinstance(authorizer, dict):
        return None
    jwt = authorizer.get("jwt")
    if not isinstance(jwt, dict):
        return None
    claims = jwt.get("claims")
    if not isinstance(claims, dict):
        return None
    for claim in ("email", "sub"):
        value = claims.get(claim)
        if isinstance(value, str) and value:
            return value
    return None


def _action(event):
    body = event.get("body")
    if not isinstance(body, str):
        return None
    if event.get("isBase64Encoded") is True:
        try:
            body = base64.b64decode(body, validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            return None
    try:
        parsed = json.loads(body, object_pairs_hook=_object_without_duplicate_keys)
    except (json.JSONDecodeError, _DuplicateKey, TypeError, ValueError, RecursionError):
        return None
    if not isinstance(parsed, dict) or set(parsed) != {"action"}:
        return None
    action = parsed.get("action")
    return action if action in ("acknowledge", "resolve") else None


def _response_item(item):
    return {field: item.get(field) for field in _RESPONSE_FIELDS}


def patch_alert(event, table, now):
    """Apply one conditional acknowledgement or resolution update."""
    actor = _actor(event)
    if actor is None:
        return _error(401, "UNAUTHENTICATED", "authentication is required")

    path_parameters = event.get("pathParameters")
    alert_id = path_parameters.get("alert_id") if isinstance(path_parameters, dict) else None
    if not isinstance(alert_id, str) or _ALERT_ID.fullmatch(alert_id) is None:
        return _error(404, "NOT_FOUND", "alert not found")

    action = _action(event)
    if action is None:
        return _error(400, "INVALID_ACTION", "action must be acknowledge or resolve")

    timestamp = now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if action == "acknowledge":
        condition = "attribute_exists(alert_id) AND #status = :required_status"
        update = "SET #status = :next_status, acknowledged_by = :actor, acknowledged_at = :timestamp"
        values = {
            ":required_status": "active",
            ":next_status": "acknowledged",
            ":actor": actor,
            ":timestamp": timestamp,
        }
        transition_message = "acknowledge requires an active alert"
    else:
        condition = "attribute_exists(alert_id) AND #status = :required_status"
        update = "SET #status = :next_status, resolved_at = :timestamp"
        values = {
            ":required_status": "acknowledged",
            ":next_status": "resolved",
            ":timestamp": timestamp,
        }
        transition_message = "resolve requires an acknowledged alert"

    try:
        result = table.update_item(
            Key={"alert_id": alert_id},
            ConditionExpression=condition,
            UpdateExpression=update,
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues=values,
            ReturnValues="ALL_NEW",
        )
        return 200, _response_item(result["Attributes"])
    except ClientError as exc:
        error = exc.response.get("Error", {})
        if error.get("Code") != "ConditionalCheckFailedException":
            raise
        existing = table.get_item(Key={"alert_id": alert_id}, ConsistentRead=True).get("Item")
        if existing is None:
            return _error(404, "NOT_FOUND", "alert not found")
        return _error(400, "INVALID_ALERT_TRANSITION", transition_message)
