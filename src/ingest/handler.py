"""Skeleton handler for the ingestion Lambda."""

import json
import os
import base64
import binascii
import time

from ingest import alert_pipeline, validation, writer


def table_names():
    """Return the DynamoDB table names configured for ingestion."""
    tables = {
        "patients": os.environ["PATIENTS_TABLE"],
        "readings": os.environ["READINGS_TABLE"],
    }

    alerts_table = os.environ.get("ALERTS_TABLE")
    if alerts_table:
        tables["alerts"] = alerts_table

    return tables


ROUTE = "POST /readings"


def _request_id(event, context):
    """Lambda request ID, falling back to the gateway's (same as the API Lambda)."""
    request_id = getattr(context, "aws_request_id", None) if context is not None else None
    if request_id:
        return request_id
    request_context = event.get("requestContext") if isinstance(event, dict) else None
    if isinstance(request_context, dict):
        return request_context.get("requestId")
    return None


def lambda_handler(event, context):
    """Validate an ingestion batch and persist each valid reading.

    A reading whose write reports a duplicate (ING-04) counts toward
    "duplicate", not "accepted", so accepted + rejected + duplicate equals the
    number submitted. Exactly one structured JSON log line is printed per
    request (docs/architecture.md 2.5 and 13): request ID, route, status code,
    the counts tallied so far (0/0/0 on a 400), duration, and on a 500 the
    exception class name only. Never a patient value, ID, timestamp, the body
    or an exception message.
    """
    started = time.perf_counter()
    status_code = 500
    error_type = None
    accepted = rejected = duplicates = 0
    try:
        body_text = event.get("body")
        if event.get("isBase64Encoded"):
            try:
                body_text = base64.b64decode(body_text, validate=True).decode("utf-8")
            except (binascii.Error, UnicodeDecodeError, TypeError, ValueError):
                raise validation.BatchError("request body must be valid base64-encoded UTF-8") from None

        valid_readings, errors = validation.validate_batch(body_text)
        rejected = len(errors)
        tables = table_names()
        invalid_indices = {error["index"] for error in errors}
        valid_indices = (
            index for index in range(len(valid_readings) + len(errors))
            if index not in invalid_indices
        )
        for index, reading in zip(valid_indices, valid_readings):
            try:
                debounce_result = None

                if "alerts" in tables:
                    debounce_result = alert_pipeline.prepare_debounce(
                        tables, reading
                    )
                    stored = writer.write_reading(
                        tables,
                        reading,
                        debounce_result.patient_updates,
                    )
                else:
                    stored = writer.write_reading(tables, reading)

                if stored:
                    accepted += 1
                else:
                    duplicates += 1

                if (
                    debounce_result is not None
                    and alert_pipeline.is_current_reading(tables, reading)
                ):
                    alert_pipeline.create_eligible_alerts(
                        tables,
                        reading,
                        debounce_result,
                    )
            except writer.ReadingCollision:
                errors.append({
                    "index": index,
                    "code": "READING_TIME_CONFLICT",
                    "message": "a reading already exists for this patient and timestamp",
                })
                rejected += 1
        errors.sort(key=lambda error: error["index"])
        response = {
            "accepted": accepted,
            "rejected": rejected,
            "duplicate": duplicates,
            "errors": errors,
        }
        status_code = 200
    except validation.BatchError as exc:
        response = {"error": {"code": "INVALID_BATCH", "message": exc.message}}
        status_code = 400
    except Exception as exc:
        error_type = type(exc).__name__
        response = {"error": {"code": "INTERNAL_ERROR", "message": "unexpected failure"}}
        status_code = 500
    finally:
        record = {
            "request_id": _request_id(event, context),
            "route": ROUTE,
            "status_code": status_code,
            "accepted": accepted,
            "rejected": rejected,
            "duplicate": duplicates,
            "duration_ms": max(0, int((time.perf_counter() - started) * 1000)),
        }
        if error_type is not None:
            record["error_type"] = error_type
        print(json.dumps(record, separators=(",", ":")))

    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(response),
    }
