"""Validation for synthetic reading batches sent to the ingestion endpoint."""

import json
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation


class BatchError(Exception):
    """Raised when the request body cannot represent a valid batch envelope."""

    def __init__(self, message):
        self.message = message
        super().__init__(message)


READING_ID_PATTERN = re.compile(r"r-[0-9a-f]{32}")
DEVICE_ID_PATTERN = re.compile(r"DEV-(P001|P002|P003)-[0-9]{2}")
TIMESTAMP_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
PATIENT_IDS = frozenset(("P001", "P002", "P003"))
READING_FIELDS = (
    "reading_id",
    "patient_id",
    "device_id",
    "timestamp",
    "heart_rate",
    "spo2",
    "temperature_c",
    "systolic_bp",
    "diastolic_bp",
)

# Validity limits from docs/data-dictionary.md.
INTEGER_RANGES = {
    "heart_rate": (30, 220),
    "spo2": (50, 100),
    "systolic_bp": (70, 200),
    "diastolic_bp": (40, 120),
}
TEMPERATURE_MIN = Decimal("34.0")
TEMPERATURE_MAX = Decimal("41.0")

# Freshness window for a reading timestamp. The past bound matches the readings
# retention window in docs/table-design.md, so a reading older than this would
# be stored with expires_at already behind it. The future allowance covers
# ordinary clock drift between a simulator host and Lambda; anything further
# ahead is a wrong clock or a replayed batch, not a late arrival.
MAX_FUTURE_SKEW = timedelta(minutes=5)
MAX_AGE = timedelta(days=7)
_FUTURE_REQUIREMENT = (
    "must not be more than "
    f"{int(MAX_FUTURE_SKEW.total_seconds() // 60)} minutes in the future"
)
_AGE_REQUIREMENT = f"must not be more than {MAX_AGE.days} days in the past"


# Marks an integer literal too long to be any valid field. It never reaches
# valid_readings: each of the nine fields is type-checked, so the sentinel fails
# whichever field it was parsed into (the four integer fields require an int,
# temperature_c a Decimal, the rest a str), and a tenth field is refused
# outright. Every batch carrying one therefore yields an error, not a reading.
_OVERSIZED_INTEGER = object()


def _parse_int(text):
    if len(text) > 18:
        return _OVERSIZED_INTEGER
    return int(text)


def _reject_json_constant(_value):
    raise ValueError("non-standard JSON constant")


def _reading_error(index, field, requirement):
    return f"readings[{index}].{field} {requirement}"


def _validate_reading(reading, index, now):
    if not isinstance(reading, dict):
        return f"readings[{index}] must be an object"

    for field in READING_FIELDS:
        if field not in reading:
            return _reading_error(index, field, "is required")
    unexpected = set(reading) - set(READING_FIELDS)
    if unexpected:
        return f"readings[{index}] contains an unexpected field"

    reading_id = reading["reading_id"]
    if not isinstance(reading_id, str) or not READING_ID_PATTERN.fullmatch(reading_id):
        return _reading_error(index, "reading_id", "must match r- followed by 32 lowercase hexadecimal characters")

    patient_id = reading["patient_id"]
    if not isinstance(patient_id, str) or patient_id not in PATIENT_IDS:
        return _reading_error(index, "patient_id", "must be P001, P002, or P003")

    device_id = reading["device_id"]
    if (
        not isinstance(device_id, str)
        or not DEVICE_ID_PATTERN.fullmatch(device_id)
        or not device_id.startswith(f"DEV-{patient_id}-")
    ):
        return _reading_error(index, "device_id", "must match DEV-<patient_id>-NN for the same patient")

    timestamp = reading["timestamp"]
    if not isinstance(timestamp, str) or not TIMESTAMP_PATTERN.fullmatch(timestamp):
        return _reading_error(index, "timestamp", "must be a valid YYYY-MM-DDTHH:MM:SSZ timestamp")
    try:
        reading_time = datetime.strptime(timestamp, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc
        )
    except ValueError:
        return _reading_error(index, "timestamp", "must be a valid YYYY-MM-DDTHH:MM:SSZ timestamp")
    if reading_time - now > MAX_FUTURE_SKEW:
        return _reading_error(index, "timestamp", _FUTURE_REQUIREMENT)
    if now - reading_time > MAX_AGE:
        return _reading_error(index, "timestamp", _AGE_REQUIREMENT)

    for field, (minimum, maximum) in INTEGER_RANGES.items():
        value = reading[field]
        if type(value) is not int:
            return _reading_error(index, field, "must be an integer")
        if not minimum <= value <= maximum:
            return _reading_error(index, field, f"must be between {minimum} and {maximum}")

    temperature = reading["temperature_c"]
    if not isinstance(temperature, Decimal) or not temperature.is_finite():
        return _reading_error(index, "temperature_c", "must be a finite number with exactly one decimal place")
    if temperature.as_tuple().exponent != -1:
        return _reading_error(index, "temperature_c", "must have exactly one decimal place")
    try:
        if not TEMPERATURE_MIN <= temperature <= TEMPERATURE_MAX:
            return _reading_error(index, "temperature_c", "must be between 34.0 and 41.0")
    except InvalidOperation:
        return _reading_error(index, "temperature_c", "must be between 34.0 and 41.0")

    if reading["diastolic_bp"] >= reading["systolic_bp"]:
        return _reading_error(index, "diastolic_bp", "must be less than systolic_bp")
    return None


def validate_batch(body_text, now=None):
    """Return valid reading dictionaries and per-reading validation errors.

    `now` is the timezone-aware UTC instant the freshness window is measured
    against; it defaults to the current time and is injectable for tests.
    """
    if now is None:
        now = datetime.now(timezone.utc)
    if not isinstance(body_text, str) or not body_text.strip():
        raise BatchError("request body must be a non-empty JSON object")
    try:
        body = json.loads(
            body_text,
            parse_float=Decimal,
            parse_constant=_reject_json_constant,
            parse_int=_parse_int,
        )
    except (ValueError, InvalidOperation, RecursionError):
        raise BatchError("request body must be valid JSON") from None

    if not isinstance(body, dict):
        raise BatchError("request body must be a JSON object")
    if "readings" not in body:
        raise BatchError("readings is required")
    readings = body["readings"]
    if not isinstance(readings, list):
        raise BatchError("readings must be an array")
    if not 1 <= len(readings) <= 50:
        raise BatchError("readings must contain between 1 and 50 items")

    valid_readings = []
    errors = []
    for index, reading in enumerate(readings):
        message = _validate_reading(reading, index, now)
        if message is None:
            valid_readings.append(reading)
        else:
            errors.append({"index": index, "code": "INVALID_READING", "message": message})
    return valid_readings, errors
