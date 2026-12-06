"""Measure SC-3 from a first critical reading to its stored alert row.

Run only against a fresh, isolated TST-09 stack. Values and thresholds are
synthetic educational project settings, not medical guidance.
"""

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import boto3
from boto3.dynamodb.conditions import Key
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.exceptions import BotoCoreError, ClientError


REGION = "us-east-1"
PATIENT_IDS = ("P001", "P002", "P003")
RULE = "low_spo2"
INTERVAL_SECONDS = 5.0  # Simulator default, documented in simulator/README.md.
TARGET_SECONDS = 10.0  # SC-3 in docs/architecture.md.
POLL_SECONDS = 0.1


class MeasurementError(Exception):
    """A sanitized failure that does not contain account or patient data."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, new_url):
        return None


@dataclass(frozen=True)
class Trial:
    patient_id: str
    first_generated_utc: str
    second_generated_utc: str
    observed_utc: str | None
    alert_created_at: str | None
    elapsed_seconds: float
    observed: bool

    @property
    def met(self):
        return self.observed and self.elapsed_seconds < TARGET_SECONDS


def _utc_text(moment):
    return moment.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _reading(patient_id, moment):
    return {
        "reading_id": "r-" + uuid.uuid4().hex,
        "patient_id": patient_id,
        "device_id": f"DEV-{patient_id}-01",
        "timestamp": moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "heart_rate": 72,
        "spo2": 89,
        "temperature_c": 36.7,
        "systolic_bp": 118,
        "diastolic_bp": 76,
    }


def _assert_alert(row, patient_id):
    if not row:
        return False
    if (
        row.get("patient_id") != patient_id
        or row.get("rule") != RULE
        or row.get("severity") != "critical"
        or row.get("status") != "active"
        or not isinstance(row.get("created_at"), str)
    ):
        raise MeasurementError("stored alert did not match the critical rule")
    return True


def measure_one(patient_id, send, find_alert, *, clock=time.perf_counter,
                utcnow=lambda: datetime.now(UTC), sleep=time.sleep):
    """Include the five-second debounce interval in the measured delay."""
    started = clock()
    first_time = utcnow()
    send(_reading(patient_id, first_time))
    if find_alert(patient_id):
        raise MeasurementError("alert appeared before the second qualifying reading")

    remaining = INTERVAL_SECONDS - (clock() - started)
    if remaining > 0:
        sleep(remaining)
    second_time = utcnow()
    if second_time.strftime("%Y-%m-%dT%H:%M:%SZ") == first_time.strftime("%Y-%m-%dT%H:%M:%SZ"):
        raise MeasurementError("the two readings need distinct UTC seconds")
    send(_reading(patient_id, second_time))

    while True:
        row = find_alert(patient_id)
        elapsed = clock() - started
        if _assert_alert(row, patient_id):
            return Trial(patient_id, _utc_text(first_time), _utc_text(second_time),
                         _utc_text(utcnow()), row["created_at"], elapsed, True)
        if elapsed >= TARGET_SECONDS:
            return Trial(patient_id, _utc_text(first_time), _utc_text(second_time),
                         None, None, elapsed, False)
        sleep(min(POLL_SECONDS, TARGET_SECONDS - elapsed))


def _stack_resources(session, stack_name):
    cloudformation = session.client("cloudformation")
    stack = cloudformation.describe_stacks(StackName=stack_name)["Stacks"][0]
    if stack["StackStatus"] != "CREATE_COMPLETE":
        raise MeasurementError("task stack is not ready")
    api_url = next((item["OutputValue"] for item in stack.get("Outputs", [])
                    if item["OutputKey"] == "ApiBaseUrl"), None)
    if not api_url or not api_url.startswith("https://"):
        raise MeasurementError("task stack has no HTTPS API output")
    names = {}
    for logical_id in ("PatientsTable", "ReadingsTable", "AlertsTable"):
        detail = cloudformation.describe_stack_resource(
            StackName=stack_name, LogicalResourceId=logical_id
        )["StackResourceDetail"]
        names[logical_id] = detail["PhysicalResourceId"]
    return api_url.rstrip("/") + "/readings", names


def _require_empty(patients, readings, alerts):
    for patient_id in PATIENT_IDS:
        if patients.get_item(Key={"patient_id": patient_id}, ConsistentRead=True).get("Item"):
            raise MeasurementError("TST-09 needs a fresh stack without patient state")
        if readings.query(KeyConditionExpression=Key("patient_id").eq(patient_id), Limit=1).get("Count"):
            raise MeasurementError("TST-09 needs a fresh stack without reading history")
        if alerts.query(
            IndexName="GSI1",
            KeyConditionExpression=(Key("patient_rule").eq(f"{patient_id}#{RULE}")
                                    & Key("status").eq("active")),
            Limit=1,
        ).get("Count"):
            raise MeasurementError("TST-09 needs a fresh stack without active alerts")


def _alert_lookup(alerts):
    def find(patient_id):
        page = alerts.query(
            IndexName="GSI1",
            KeyConditionExpression=(Key("patient_rule").eq(f"{patient_id}#{RULE}")
                                    & Key("status").eq("active")),
            Limit=1,
        )
        hits = page.get("Items", [])
        if not hits:
            return None
        return alerts.get_item(Key={"alert_id": hits[0]["alert_id"]},
                               ConsistentRead=True).get("Item")
    return find


def _api_sender(api_url, credentials):
    opener = urllib.request.build_opener(_NoRedirect())

    def send(reading):
        body = json.dumps({"readings": [reading]}, separators=(",", ":")).encode("utf-8")
        request = AWSRequest(method="POST", url=api_url, data=body,
                             headers={"Content-Type": "application/json"})
        SigV4Auth(credentials.get_frozen_credentials(), "execute-api", REGION).add_auth(request)
        http_request = urllib.request.Request(api_url, data=body,
                                               headers=dict(request.headers.items()), method="POST")
        try:
            with opener.open(http_request, timeout=5) as response:
                status = response.status
                payload = json.load(response)
        except urllib.error.HTTPError as exc:
            raise MeasurementError(f"POST /readings returned HTTP {exc.code}") from None
        except (urllib.error.URLError, TimeoutError, ValueError):
            raise MeasurementError("POST /readings failed or returned invalid JSON") from None
        if (status != 200 or payload.get("accepted") != 1
                or payload.get("rejected") != 0 or payload.get("duplicate") != 0
                or payload.get("errors") != []):
            raise MeasurementError("POST /readings did not accept the critical reading")
    return send


def format_report(trials):
    lines = ["TST-09 SC-3 alert creation delay", "Target: < 10 s from first critical reading to stored alert row",
             "Path: signed POST /readings, then GSI1 query and consistent alert GetItem"]
    for trial in trials:
        lines.extend([
            f"{trial.patient_id}: first={trial.first_generated_utc} second={trial.second_generated_utc}",
            f"  observed={trial.observed_utc or 'not observed'} created_at={trial.alert_created_at or 'none'}",
            f"  elapsed={trial.elapsed_seconds:.3f} s result={'MET' if trial.met else 'NOT MET'}",
        ])
    lines.append("SC-3: " + ("MET" if len(trials) == len(PATIENT_IDS) and all(t.met for t in trials)
                               else "NOT MET"))
    return "\n".join(lines)


def run(stack_name, profile):
    session = boto3.Session(profile_name=profile, region_name=REGION)
    caller = session.client("sts").get_caller_identity()["Arn"].rsplit("/", 1)[-1]
    if stack_name != f"patient-monitoring-{caller}-tst09":
        raise MeasurementError("use only your own isolated TST-09 stack")
    api_url, names = _stack_resources(session, stack_name)
    dynamodb = session.resource("dynamodb")
    patients = dynamodb.Table(names["PatientsTable"])
    readings = dynamodb.Table(names["ReadingsTable"])
    alerts = dynamodb.Table(names["AlertsTable"])
    _require_empty(patients, readings, alerts)
    credentials = session.get_credentials()
    if credentials is None:
        raise MeasurementError("AWS signing credentials are unavailable")
    send = _api_sender(api_url, credentials)
    find_alert = _alert_lookup(alerts)
    return [measure_one(patient_id, send, find_alert) for patient_id in PATIENT_IDS]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--stack-name", required=True)
    parser.add_argument("--profile")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    if not args.stack_name.endswith("-tst09"):
        parser.error("use only a task-scoped TST-09 stack")
    try:
        trials = run(args.stack_name, args.profile)
    except MeasurementError as exc:
        print(f"Measurement stopped: {exc}", file=sys.stderr)
        return 2
    except (BotoCoreError, ClientError) as exc:
        code = getattr(exc, "response", {}).get("Error", {}).get("Code", type(exc).__name__)
        print(f"Measurement stopped: AWS {code}", file=sys.stderr)
        return 2
    report = format_report(trials)
    print(report)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(report + "\n", encoding="utf-8")
    return 0 if all(trial.met for trial in trials) else 1


if __name__ == "__main__":
    raise SystemExit(main())
