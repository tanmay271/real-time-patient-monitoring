"""Measure SC-1 from synthetic reading generation to the dashboard API response.

The reading is sent one of two ways, chosen with --via:

  api     POST /readings on the HTTP API, signed with SigV4. Needs an
          execute-api:Invoke grant on that route, which infra/README.md
          ("Ingestion route protection") leaves with the account owner.
  lambda  Invoke the ingest function directly with the same API Gateway
          proxy event. Measures the same ingestion code and the same read
          path, and excludes only the API Gateway hop in front of it.

Either way the clock starts before the reading is built and stops on the
first GET /patients response that shows it, so the read path is unchanged.

Synthetic data only. This is not a medical device. Browser rendering after
the response is outside the measurement.
"""

import argparse
import http.client
import json
import math
import os
import random
import statistics
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import botocore.session
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.exceptions import BotoCoreError, ClientError


TARGET_SECONDS = 5.0
POLL_INTERVAL_SECONDS = 3.0
TIMEOUT_SECONDS = 30.0
MIN_SPACING_SECONDS = 10.0

_HTTP_TIMEOUT_SECONDS = 10
_PATIENTS = ("P001", "P002", "P003")
_POST_COUNTS = {"accepted": 1, "rejected": 0, "duplicate": 0}
_POLL_ERRORS = (OSError, http.client.HTTPException, ValueError)


def _utc_now():
    return datetime.now(UTC)


def _utc_text(value, timespec="microseconds"):
    if value.utcoffset() is None:
        raise ValueError("Expected a timezone-aware timestamp")
    return value.astimezone(UTC).isoformat(timespec=timespec).replace("+00:00", "Z")


def build_reading(patient_id, heart_rate, now_utc):
    if patient_id not in _PATIENTS:
        raise ValueError("Expected a synthetic patient ID")
    if type(heart_rate) is not int or not 30 <= heart_rate <= 220:
        raise ValueError("heart_rate must be an integer between 30 and 220")

    return {
        "reading_id": f"r-{uuid.uuid4().hex}",
        "patient_id": patient_id,
        "device_id": f"DEV-{patient_id}-01",
        "timestamp": _utc_text(now_utc, timespec="seconds"),
        "heart_rate": heart_rate,
        "spo2": 98,
        "temperature_c": 36.8,
        "systolic_bp": 118,
        "diastolic_bp": 76,
    }


def ingest_event(reading, trial):
    """Return the API Gateway v2 proxy event POST /readings would deliver."""
    return {
        "version": "2.0",
        "routeKey": "POST /readings",
        "rawPath": "/readings",
        "headers": {"content-type": "application/json"},
        "requestContext": {
            "requestId": f"sc1-trial-{trial}",
            "http": {"method": "POST", "path": "/readings"},
        },
        "body": json.dumps({"readings": [reading]}),
        "isBase64Encoded": False,
    }


def lambda_response_body(payload):
    """Return the JSON body of an ingest function response payload."""
    envelope = json.loads(payload)
    if envelope.get("statusCode") != 200:
        raise ValueError("ingest function did not return 200")
    return json.loads(envelope["body"])


def reading_visible(patients, reading):
    return any(
        patient.get("patient_id") == reading["patient_id"]
        and patient.get("latest_reading_at") == reading["timestamp"]
        and patient.get("heart_rate") == reading["heart_rate"]
        for patient in patients
    )


def _request_error(route, exc):
    if isinstance(exc, urllib.error.HTTPError) and type(exc.code) is int:
        if 100 <= exc.code <= 599:
            return f"{route} returned HTTP {exc.code}"
    return f"{route} request failed"


def run_trial(
    *, trial, patient_id, heart_rate, send, poll, poll_interval, timeout,
    first_poll_delay=0.0, now=None, monotonic=time.monotonic, sleep=time.sleep,
):
    if poll_interval <= 0 or timeout < 0 or first_poll_delay < 0:
        raise ValueError("Expected a positive poll interval and nonnegative delays")

    now = _utc_now if now is None else now
    started_at = monotonic()
    t0 = now()
    reading = build_reading(patient_id, heart_rate, t0)
    deadline = started_at + timeout
    post_result = None
    send_failed = threading.Event()

    def send_reading():
        nonlocal post_result
        try:
            body = send(reading)
        except Exception as exc:
            post_result = (None, _request_error("POST /readings", exc))
        else:
            done_s = monotonic() - started_at
            accepted = isinstance(body, dict) and all(
                type(body.get(key)) is int and body[key] == value
                for key, value in _POST_COUNTS.items()
            )
            error = None if accepted else "POST /readings did not accept the reading"
            post_result = (done_s, error)
        if post_result[1] is not None:
            send_failed.set()

    worker = threading.Thread(target=send_reading, daemon=True)
    worker.start()

    next_poll = started_at + first_poll_delay
    polls = 0
    latency_s = visible_utc = poll_error = None
    while not send_failed.is_set():
        current = monotonic()
        if current >= deadline:
            break
        delay = min(next_poll, deadline) - current
        if delay > 0:
            if sleep is time.sleep:
                send_failed.wait(delay)
            else:
                sleep(delay)
            continue

        polls += 1
        try:
            patients = poll()
        except _POLL_ERRORS as exc:
            received_at = monotonic()
            poll_error = _request_error("GET /patients", exc)
        else:
            received_at = monotonic()
            poll_error = None
            if received_at < deadline and reading_visible(patients, reading):
                latency_s = received_at - started_at
                visible_utc = _utc_text(now())
                break

        # Keep the original poll phase and skip ticks missed during a slow GET.
        next_poll += poll_interval
        if next_poll < received_at:
            next_poll += math.ceil((received_at - next_poll) / poll_interval) * poll_interval

    # Finish checking the POST after polling stops, without changing the observed latency.
    worker.join(max(0.0, deadline - monotonic()))
    if post_result is None:
        post_done_s = None
        status, error = "timeout", "POST /readings did not complete before timeout"
    else:
        post_done_s, error = post_result
        if error is not None:
            status = "send_failed"
        elif post_done_s > timeout:
            status, error = "timeout", "POST /readings did not complete before timeout"
        elif latency_s is None:
            status, error = "timeout", poll_error
        else:
            status = "visible"

    return {
        "trial": trial,
        "patient_id": patient_id,
        "heart_rate": heart_rate,
        "reading_id": reading["reading_id"],
        "timestamp": reading["timestamp"],
        "t0_utc": _utc_text(t0),
        "post_done_s": post_done_s,
        "visible_utc": visible_utc if status == "visible" else None,
        "latency_s": latency_s if status == "visible" else None,
        "polls": polls,
        "status": status,
        "error": error,
    }


def summarize(trials):
    latencies = sorted(trial["latency_s"] for trial in trials if trial["status"] == "visible")
    n_visible = len(latencies)
    n_under_target = sum(latency < TARGET_SECONDS for latency in latencies)
    n = len(trials)
    return {
        "n": n,
        "n_visible": n_visible,
        "n_under_target": n_under_target,
        "min": latencies[0] if n_visible else None,
        "median": statistics.median(latencies) if n_visible else None,
        "mean": statistics.mean(latencies) if n_visible else None,
        "max": latencies[-1] if n_visible else None,
        "p95": latencies[math.ceil(0.95 * n_visible) - 1] if n_visible else None,
        "met": n_visible > 0 and n_visible == n and n_under_target == n,
    }


def format_report(trials, summary, via="api"):
    sent = {
        "api": "signed POST /readings on the HTTP API",
        "lambda": "a direct ingest function invoke with the API Gateway proxy event",
    }[via]
    lines = [
        f"SC-1 on the dashboard API read path (target < {TARGET_SECONDS:g} s)",
        f"Reading sent through: {sent}.",
    ]
    fields = (
        "trial", "reading_id", "timestamp", "t0_utc", "post_done_s", "visible_utc",
        "latency_s", "polls", "status", "error",
    )
    for trial in trials:
        values = ("n/a" if trial[key] is None else trial[key] for key in fields)
        lines.append(" ".join(f"{key}={value}" for key, value in zip(fields, values)))

    stats = ", ".join(f"{key}={summary[key]}" for key in ("min", "median", "mean", "max", "p95"))
    verdict = "met" if summary["met"] else "not met"
    lines.extend([
        "",
        "Latency = first matching GET /patients response time minus T0 (monotonic seconds).",
        "post_done_s is the elapsed time from T0 to the POST response.",
        f"Statistics in seconds over {summary['n_visible']} visible trials ({stats}).",
        "Nearest-rank p95 is the ceil(0.95 * visible trials)-th smallest visible latency.",
        f"{summary['n_under_target']} of {summary['n']} trials under {TARGET_SECONDS:g} s.",
        f"SC-1 on the API read path was {verdict}.",
        "Not measured: browser render time after the response.",
    ])
    return "\n".join(lines)


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        # Argparse's default errors can echo arbitrary input values.
        self.print_usage(sys.stderr)
        self.exit(2, "Invalid arguments. See --help for usage.\n")


def parse_args(argv):
    parser = _ArgumentParser(prog="measure_sc1.py", description=__doc__, allow_abbrev=False)
    parser.add_argument("--api-url", required=True, help="HTTPS API base URL")
    parser.add_argument(
        "--token-env", default="SC1_ID_TOKEN", help="environment variable holding the Cognito ID token",
    )
    parser.add_argument("--profile", help="AWS credential profile")
    parser.add_argument(
        "--via", choices=("api", "lambda"), default="api",
        help="send the reading through the signed HTTP API route or the ingest function (default api)",
    )
    parser.add_argument(
        "--ingest-function",
        help="ingest function name, required with --via lambda",
    )
    parser.add_argument("--trials", type=int, default=20, metavar="1-40", help="number of trials (default 20)")
    parser.add_argument("--patient", choices=_PATIENTS, default="P001", help="synthetic patient (default P001)")
    parser.add_argument("--output", type=Path, help="path for a copy of the report")
    args = parser.parse_args(argv)
    if args.via == "lambda" and not args.ingest_function:
        parser.exit(2, "--via lambda needs --ingest-function.\n")
    if not 1 <= args.trials <= 40:
        parser.exit(2, "--trials must be between 1 and 40.\n")
    if not args.token_env or "=" in args.token_env or "\0" in args.token_env:
        parser.exit(2, "--token-env must be an environment variable name.\n")

    try:
        parts = urllib.parse.urlsplit(args.api_url)
        if (
            parts.scheme != "https"
            or not parts.hostname
            or parts.username is not None
            or parts.port == 0
            or "?" in args.api_url
            or "#" in args.api_url
            or any(char.isspace() or ord(char) < 32 for char in args.api_url)
        ):
            raise ValueError
    except ValueError:
        parser.exit(2, "--api-url must be an HTTPS API base URL.\n")
    return args


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _read_json(opener, request):
    try:
        response = opener.open(request, timeout=_HTTP_TIMEOUT_SECONDS)
    except urllib.error.HTTPError as exc:
        exc.close()
        raise
    with response:
        if response.status != 200:
            raise urllib.error.HTTPError(None, response.status, None, None, None)
        return json.loads(response.read())


def main(argv=None):
    args = parse_args(argv)
    try:
        token = os.environ[args.token_env]
    except KeyError:
        token = ""
    if not token.strip():
        print(
            "Set the Cognito ID token environment variable (default SC1_ID_TOKEN, configurable with --token-env).",
            file=sys.stderr,
        )
        return 1

    try:
        credentials = botocore.session.Session(profile=args.profile).get_credentials()
    except (BotoCoreError, ClientError, OSError, ValueError):
        credentials = None
    if credentials is None:
        print("Could not load AWS credentials. Check the default credential chain or --profile.", file=sys.stderr)
        return 1

    base_url = args.api_url.rstrip("/")
    patients_url = base_url + "/patients"
    readings_url = base_url + "/readings"
    opener = urllib.request.build_opener(_NoRedirect())

    def send_signed(reading, trial):
        body = json.dumps({"readings": [reading]}).encode("utf-8")
        signed_request = AWSRequest(
            method="POST", url=readings_url, data=body, headers={"Content-Type": "application/json"},
        )
        SigV4Auth(credentials.get_frozen_credentials(), "execute-api", "us-east-1").add_auth(signed_request)
        request = urllib.request.Request(
            readings_url, data=body, method="POST", headers=dict(signed_request.headers.items()),
        )
        return _read_json(opener, request)

    if args.via == "lambda":
        try:
            lambda_client = botocore.session.Session(
                profile=args.profile
            ).create_client("lambda", region_name="us-east-1")
        except (BotoCoreError, ClientError, OSError, ValueError):
            print("Could not create a Lambda client for --via lambda.", file=sys.stderr)
            return 1

        def send_direct(reading, trial):
            response = lambda_client.invoke(
                FunctionName=args.ingest_function,
                Payload=json.dumps(ingest_event(reading, trial)).encode("utf-8"),
            )
            if response.get("FunctionError"):
                raise ValueError("ingest function raised an error")
            return lambda_response_body(response["Payload"].read())

        send = send_direct
    else:
        send = send_signed

    def poll():
        request = urllib.request.Request(patients_url, headers={"Authorization": f"Bearer {token}"})
        patients = _read_json(opener, request)
        if not isinstance(patients, list) or not all(isinstance(patient, dict) for patient in patients):
            raise ValueError("Expected a patients array")
        return patients

    trials = []
    for trial in range(1, args.trials + 1):
        if trials:
            previous_timestamp = datetime.fromisoformat(trials[-1]["timestamp"])
            earliest_timestamp = previous_timestamp + timedelta(seconds=MIN_SPACING_SECONDS)
            while (remaining := (earliest_timestamp - _utc_now()).total_seconds()) > 0:
                time.sleep(remaining)

        trials.append(run_trial(
            trial=trial,
            patient_id=args.patient,
            heart_rate=59 + trial,
            send=lambda reading, trial=trial: send(reading, trial),
            poll=poll,
            poll_interval=POLL_INTERVAL_SECONDS,
            timeout=TIMEOUT_SECONDS,
            first_poll_delay=random.uniform(0, POLL_INTERVAL_SECONDS),
        ))

    summary = summarize(trials)
    report = format_report(trials, summary, via=args.via)
    print(report)
    if args.output is not None:
        try:
            args.output.write_text(report + "\n", encoding="utf-8")
        except (OSError, ValueError):
            print("Could not write the report to --output.", file=sys.stderr)
            return 1
    return 0 if summary["met"] else 1


if __name__ == "__main__":
    sys.exit(main())
