"""Lambda handler for the current-state API routes."""

import json
import os
import time
from datetime import datetime, timezone
from decimal import Decimal

import boto3

from api.connection_state import derive_connection_state

_dynamodb_resource = None
_PATIENT_IDS = ("P001", "P002", "P003")
_STRING_FIELDS = ("patient_id", "device_id", "latest_reading_at", "status")
_INTEGER_FIELDS = ("heart_rate", "spo2", "systolic_bp", "diastolic_bp")
_TEMPERATURE_FIELD = "temperature_c"
_RESPONSE_FIELDS = (
    "patient_id",
    "device_id",
    "latest_reading_at",
    "heart_rate",
    "spo2",
    "temperature_c",
    "systolic_bp",
    "diastolic_bp",
    "status",
)
_VALID_STATUSES = {"normal", "warning", "critical"}


def _utc_now():
    """Return the current timezone-aware UTC time."""
    return datetime.now(timezone.utc)


def _patients_table():
    global _dynamodb_resource
    table_name = os.environ["PATIENTS_TABLE"]
    if _dynamodb_resource is None:
        _dynamodb_resource = boto3.resource("dynamodb")
    return _dynamodb_resource.Table(table_name)


def _as_response_item(item, now):
    values = {}
    for field in _RESPONSE_FIELDS:
        value = item[field]
        if field in _STRING_FIELDS and not isinstance(value, str):
            raise ValueError(f"invalid {field} attribute")
        if field in _INTEGER_FIELDS:
            if not isinstance(value, Decimal) or value != value.to_integral_value():
                raise ValueError(f"invalid {field} attribute")
            values[field] = int(value)
        elif field == _TEMPERATURE_FIELD:
            if not isinstance(value, Decimal):
                raise ValueError("invalid temperature_c attribute")
            values[field] = float(value)
        else:
            values[field] = value

    if values["status"] not in _VALID_STATUSES:
        raise ValueError("invalid status attribute")
    values["connection_state"] = derive_connection_state(
        values["latest_reading_at"], now
    )
    return values


def _response(status_code, body):
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body, separators=(",", ":")),
    }


def _request_id(event, context):
    if context is not None:
        request_id = getattr(context, "aws_request_id", None)
        if request_id:
            return request_id
    request_context = event.get("requestContext", {}) if isinstance(event, dict) else {}
    if isinstance(request_context, dict):
        return request_context.get("requestId")
    return None


def lambda_handler(event, context):
    """Handle the declared GET /patients route."""
    started = time.perf_counter()
    route = (
        "GET /patients"
        if isinstance(event, dict) and event.get("routeKey") == "GET /patients"
        else "unknown"
    )
    status_code = 500
    error_type = None
    try:
        now = _utc_now()
        if route != "GET /patients":
            raise RuntimeError("unknown route")

        items = _patients_table().scan(ConsistentRead=True)["Items"]
        by_patient = {
            item.get("patient_id"): item
            for item in items
            if item.get("patient_id") in _PATIENT_IDS
        }
        if set(by_patient) != set(_PATIENT_IDS):
            raise ValueError("incomplete current state")

        body = [
            _as_response_item(by_patient[patient_id], now)
            for patient_id in _PATIENT_IDS
        ]
        status_code = 200
        return _response(status_code, body)
    except Exception as exc:
        error_type = type(exc).__name__
        return _response(
            500,
            {"error": {"code": "INTERNAL_ERROR", "message": "unexpected failure"}},
        )
    finally:
        record = {
            "request_id": _request_id(event, context),
            "route": route,
            "status_code": status_code,
            "duration_ms": max(0, int((time.perf_counter() - started) * 1000)),
        }
        if error_type is not None:
            record["error_type"] = error_type
        print(json.dumps(record, separators=(",", ":")))
