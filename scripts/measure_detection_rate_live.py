"""Measure the TST-08 scenario set on a task-scoped deployed stack.

Invoke the stack's ingestion Lambda and inspect its DynamoDB alerts table.
Only use a fresh disposable stack. The stack is deleted after measurement.
"""

import argparse
import json
from datetime import UTC, datetime, timedelta

import boto3
from boto3.dynamodb.conditions import Key

import measure_detection_rate as measure


RESOURCE_IDS = ("PatientsTable", "ReadingsTable", "AlertsTable", "IngestFunction")


def resources(stack_name, cloudformation):
    return {
        logical_id: cloudformation.describe_stack_resource(
            StackName=stack_name, LogicalResourceId=logical_id
        )["StackResourceDetail"]["PhysicalResourceId"]
        for logical_id in RESOURCE_IDS
    }


def invoke_sender(lambda_client, function_name):
    def send(body):
        invocation = lambda_client.invoke(
            FunctionName=function_name,
            InvocationType="RequestResponse",
            Payload=json.dumps({"body": body}).encode("utf-8"),
        )
        response = json.load(invocation["Payload"])
        if invocation.get("FunctionError"):
            raise RuntimeError("ingestion Lambda returned a function error")
        return response

    return send


def run(stack_name):
    session = boto3.Session(region_name="us-east-1")
    caller = session.client("sts").get_caller_identity()["Arn"].rsplit("/", 1)[-1]
    if stack_name != f"patient-monitoring-{caller}-tst08":
        raise ValueError("stack must be the caller's disposable TST-08 stack")
    names = resources(stack_name, session.client("cloudformation"))
    dynamodb = session.resource("dynamodb")
    patients = dynamodb.Table(names["PatientsTable"])
    readings = dynamodb.Table(names["ReadingsTable"])
    alerts = dynamodb.Table(names["AlertsTable"])
    if alerts.scan(Limit=1)["Count"] or any(
        patients.get_item(Key={"patient_id": patient_id}).get("Item")
        or readings.query(KeyConditionExpression=Key("patient_id").eq(patient_id), Limit=1)["Count"]
        for patient_id in ("P001", "P002", "P003")
    ):
        raise RuntimeError("TST-08 requires a fresh, empty task stack")
    sender = invoke_sender(session.client("lambda"), names["IngestFunction"])
    simulator = measure._load_simulator()
    results = {}
    for index, scenario in enumerate(["normal", *measure.EXPECTED]):
        stats = {"runs": 1, "detected": 0, "false_positives": 0,
                 "readings_to_alert": [], "severities": {}}
        measure.START = datetime.now(UTC) + timedelta(seconds=index * 60 - 60)
        batches, _ = measure.simulate(simulator, scenario, 10, seed=0)
        created = measure.detect(batches, alerts, sender=sender)
        expected = measure.EXPECTED.get(scenario)
        for item, position in created:
            if expected and (item["patient_id"], item["rule"]) == expected:
                stats["detected"] = 1
                stats["readings_to_alert"].append(position)
                severity = item["severity"]
                stats["severities"][severity] = stats["severities"].get(severity, 0) + 1
            else:
                stats["false_positives"] += 1
        results[scenario] = stats
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--stack-name", required=True)
    args = parser.parse_args(argv)
    if not args.stack_name.endswith("-tst08"):
        parser.error("use only a task-scoped TST-08 stack")
    results = run(args.stack_name)
    print(measure._report(results, 1, 10, 0))
    _, _, rate, false_positives = measure.summarise(results)
    return 0 if rate >= measure.TARGET and false_positives == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
