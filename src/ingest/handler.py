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
        for reading in valid_readings:
            writer.write_reading(tables, reading)
        response = {
            "accepted": len(valid_readings),
            "rejected": len(errors),
            "duplicate": 0,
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
