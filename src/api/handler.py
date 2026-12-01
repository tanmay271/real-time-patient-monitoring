"""Lambda handler for the current-state API routes."""

import json
import math
import os
import re
import time
from datetime import datetime, timezone
from decimal import Decimal

import boto3
from boto3.dynamodb.conditions import Key

from api.connection_state import derive_connection_state

_dynamodb_resource = None
_PATIENT_IDS = ("P001", "P002", "P003")
_TIMESTAMP_PATTERN = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", re.ASCII
)
_READING_STRING_FIELDS = ("reading_id", "patient_id", "device_id", "reading_time")
_READING_INTEGER_FIELDS = ("heart_rate", "spo2", "systolic_bp", "diastolic_bp")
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


def _readings_table():
    global _dynamodb_resource
    table_name = os.environ["READINGS_TABLE"]
    if _dynamodb_resource is None:
        _dynamodb_resource = boto3.resource("dynamodb")
    return _dynamodb_resource.Table(table_name)


def _as_reading_response_item(item):
    values = {}
    for field in _READING_STRING_FIELDS:
        value = item[field]
        if not isinstance(value, str):
            raise ValueError(f"invalid {field} attribute")
        values[field] = value
    if _TIMESTAMP_PATTERN.fullmatch(values["reading_time"]) is None:
        raise ValueError("invalid reading_time attribute")

    for field in _READING_INTEGER_FIELDS:
        value = item[field]
        if not isinstance(value, Decimal) or not value.is_finite():
            raise ValueError(f"invalid {field} attribute")
        if value != value.to_integral_value():
            raise ValueError(f"invalid {field} attribute")
        values[field] = int(value)

    temperature = item["temperature_c"]
    if not isinstance(temperature, Decimal) or not temperature.is_finite():
        raise ValueError("invalid temperature_c attribute")
    temperature_value = float(temperature)
    if not math.isfinite(temperature_value):
        raise ValueError("invalid temperature_c attribute")

    return {
        "reading_id": values["reading_id"],
        "patient_id": values["patient_id"],
        "device_id": values["device_id"],
        "timestamp": values["reading_time"],
        "heart_rate": values["heart_rate"],
        "spo2": values["spo2"],
        "systolic_bp": values["systolic_bp"],
        "diastolic_bp": values["diastolic_bp"],
        "temperature_c": temperature_value,
    }


def _invalid_query_param(message):
    return 400, {"error": {"code": "INVALID_QUERY_PARAM", "message": message}}


def _parse_reading_query(query):
    limit_value = query.get("limit", "100")
    if (
        not isinstance(limit_value, str)
        or re.fullmatch(r"[0-9]+", limit_value, flags=re.ASCII) is None
        or len(limit_value.lstrip("0")) > 3
    ):
        return None, None, None, _invalid_query_param(
            "limit must be between 1 and 500"
        )
    limit = int(limit_value)
    if not 1 <= limit <= 500:
        return None, None, None, _invalid_query_param(
            "limit must be between 1 and 500"
        )

    bounds = {}
    for name in ("start", "end"):
        value = query.get(name)
        if value is None:
            continue
        if not isinstance(value, str) or re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z",
            value,
            flags=re.ASCII,
        ) is None:
            return None, None, None, _invalid_query_param(
                f"{name} must be a valid UTC timestamp in YYYY-MM-DDTHH:MM:SSZ format"
            )
        try:
            bounds[name] = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=timezone.utc
            )
        except ValueError:
            return None, None, None, _invalid_query_param(
                f"{name} must be a valid UTC timestamp in YYYY-MM-DDTHH:MM:SSZ format"
            )

    if "start" in bounds and "end" in bounds and bounds["start"] > bounds["end"]:
        return None, None, None, _invalid_query_param("start must not be later than end")

    return limit, query.get("start"), query.get("end"), None


def _get_patient_readings(event):
    path_parameters = event.get("pathParameters")
    patient_id = (
        path_parameters.get("patient_id")
        if isinstance(path_parameters, dict)
        else None
    )
    if patient_id not in _PATIENT_IDS:
        return 404, {"error": {"code": "NOT_FOUND", "message": "patient not found"}}

    query = event.get("queryStringParameters")
    if query is None:
        query = {}
    if not isinstance(query, dict):
        return _invalid_query_param("query parameters must be an object")

    limit, start, end, error = _parse_reading_query(query)
    if error is not None:
        return error

    key_condition = Key("patient_id").eq(patient_id)
    if start is not None and end is not None:
        key_condition &= Key("reading_time").between(start, end)
    elif start is not None:
        key_condition &= Key("reading_time").gte(start)
    elif end is not None:
        key_condition &= Key("reading_time").lte(end)

    response = _readings_table().query(
        KeyConditionExpression=key_condition,
        ScanIndexForward=False,
        Limit=limit,
    )
    return 200, [_as_reading_response_item(item) for item in response["Items"]]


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
    """Handle the declared patient API routes."""
    started = time.perf_counter()
    route_key = event.get("routeKey") if isinstance(event, dict) else None
    if route_key == "GET /patients":
        route = "GET /patients"
    elif route_key == "GET /patients/{patient_id}/readings":
        route = "GET /patients/{patient_id}/readings"
    else:
        route = "unknown"
    status_code = 500
    error_type = None
    try:
        if route == "GET /patients/{patient_id}/readings":
            status_code, body = _get_patient_readings(event)
            return _response(status_code, body)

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
