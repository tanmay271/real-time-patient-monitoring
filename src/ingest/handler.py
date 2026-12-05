"""Skeleton handler for the ingestion Lambda."""

import json
import os
import base64
import binascii

from ingest import validation, writer


def table_names():
    """Return the DynamoDB table names configured for ingestion."""
    return {
        "patients": os.environ["PATIENTS_TABLE"],
        "readings": os.environ["READINGS_TABLE"],
    }


def lambda_handler(event, context):
    """Validate an ingestion batch and persist each valid reading.

    Response counts and the structured log line are finalised in ING-06;
    duplicate stays 0 until ING-04.
    """
    try:
        body_text = event.get("body")
        if event.get("isBase64Encoded"):
            try:
                body_text = base64.b64decode(body_text, validate=True).decode("utf-8")
            except (binascii.Error, UnicodeDecodeError, TypeError, ValueError):
                raise validation.BatchError("request body must be valid base64-encoded UTF-8") from None

        valid_readings, errors = validation.validate_batch(body_text)
        tables = table_names()
        accepted = 0
        duplicates = 0
        invalid_indices = {error["index"] for error in errors}
        valid_indices = (
            index for index in range(len(valid_readings) + len(errors))
            if index not in invalid_indices
        )
        for index, reading in zip(valid_indices, valid_readings):
            try:
                if writer.write_reading(tables, reading):
                    accepted += 1
                else:
                    duplicates += 1
            except writer.ReadingCollision:
                errors.append({
                    "index": index,
                    "code": "READING_TIME_CONFLICT",
                    "message": "a reading already exists for this patient and timestamp",
                })
        response = {
            "accepted": accepted,
            "rejected": len(errors),
            "duplicate": duplicates,
            "errors": errors,
        }
        status_code = 200
    except validation.BatchError as exc:
        response = {"error": {"code": "INVALID_BATCH", "message": exc.message}}
        status_code = 400
    except Exception as exc:
        # ING-06 owns the per-request log line. This is only so an otherwise
        # unexplained 500 leaves something to search for: the exception type
        # alone, never its message, the body, a patient id or a vital sign.
        print(json.dumps({"error_type": type(exc).__name__}, separators=(",", ":")))
        response = {"error": {"code": "INTERNAL_ERROR", "message": "unexpected failure"}}
        status_code = 500

    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(response),
    }
