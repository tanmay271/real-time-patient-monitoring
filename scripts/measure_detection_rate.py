"""Measure SC-2, the emergency detection rate, across an injected scenario set (TST-08).

Each simulator batch enters ingest.handler.lambda_handler, the same entry
point used by the deployed ingestion Lambda. Its writer persists readings,
advances debounce and creates alerts. Three DynamoDB tables are isolated for
each run with moto.

A run counts as detected when the expected alert row (P002 and the scenario's
rule) exists at the end of the run. Every other alert row is a false
positive. `normal` runs inject nothing and measure false positives only. Each
run starts with fresh patient counters and an empty alerts table, as
tests/test-plan.md requires.

No AWS account or network access is used: DynamoDB is mocked with moto and
the simulator runs in-process with a fake clock. All data is synthetic, and
thresholds are educational project settings, not clinical guidance.

Usage:
    python scripts/measure_detection_rate.py
    python scripts/measure_detection_rate.py --runs 1 --iterations 10
    python scripts/measure_detection_rate.py --sensitivity
"""

import argparse
import contextlib
import importlib.util
import io
import json
import os
import random
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

import boto3  # noqa: E402
from moto import mock_aws  # noqa: E402

from ingest import config, handler  # noqa: E402

TARGET = 0.95  # SC-2 target from docs/architecture.md section 1
EXPECTED = {
    "falling_oxygen": ("P002", "low_spo2"),
    "high_heart_rate": ("P002", "high_heart_rate"),
    "fever": ("P002", "fever"),
}
SCENARIOS = list(EXPECTED) + ["normal"]
START = datetime.now(UTC).replace(microsecond=0)
INTERVAL_SECONDS = 5


def _load_simulator():
    path = REPO_ROOT / "simulator" / "simulator.py"
    spec = importlib.util.spec_from_file_location("tst08_simulator", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _create_tables(name):
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    patients = dynamodb.create_table(
        TableName=f"{name}-patients",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "patient_id", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "patient_id", "KeyType": "HASH"}],
    )
    readings = dynamodb.create_table(
        TableName=f"{name}-readings",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "patient_id", "AttributeType": "S"},
            {"AttributeName": "reading_time", "AttributeType": "S"},
        ],
        KeySchema=[
            {"AttributeName": "patient_id", "KeyType": "HASH"},
            {"AttributeName": "reading_time", "KeyType": "RANGE"},
        ],
    )
    alerts = dynamodb.create_table(
        TableName=f"{name}-alerts",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": field, "AttributeType": "S"}
            for field in ("alert_id", "patient_rule", "status")
        ],
        KeySchema=[{"AttributeName": "alert_id", "KeyType": "HASH"}],
        GlobalSecondaryIndexes=[{
            "IndexName": "GSI1",
            "KeySchema": [
                {"AttributeName": "patient_rule", "KeyType": "HASH"},
                {"AttributeName": "status", "KeyType": "RANGE"},
            ],
            "Projection": {"ProjectionType": "ALL"},
        }],
    )
    os.environ.update({
        "PATIENTS_TABLE": patients.name,
        "READINGS_TABLE": readings.name,
        "ALERTS_TABLE": alerts.name,
        "AWS_DEFAULT_REGION": "us-east-1",
    })
    return patients, readings, alerts


def simulate(simulator, scenario, iterations, seed):
    """Return the simulator's batches (JSON lines) for one seeded run."""
    clock = {"now": START}
    simulator._now_utc = lambda: clock["now"]

    def sleep(seconds):
        clock["now"] += timedelta(seconds=seconds)

    simulator.time = SimpleNamespace(sleep=sleep)
    random.seed(seed)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        simulator.main([
            "--scenario", scenario,
            "--iterations", str(iterations),
            "--interval", str(INTERVAL_SECONDS),
        ])
    return out.getvalue().splitlines(), clock["now"]


def detect(batches, table, sender=None):
    """Invoke production ingestion and record new alert rows after each batch."""
    if sender is None:
        sender = lambda body: handler.lambda_handler({"body": body}, None)
    created = []
    seen = {item["alert_id"] for item in table.scan(ProjectionExpression="alert_id")["Items"]}
    for position, body in enumerate(batches, 1):
        with contextlib.redirect_stdout(io.StringIO()):
            response = sender(body)
        counts = json.loads(response["body"])
        if response["statusCode"] != 200 or counts != {
            "accepted": 3, "rejected": 0, "duplicate": 0, "errors": []
        }:
            raise RuntimeError(f"ingestion rejected a simulator batch: {counts}")
        for item in table.scan().get("Items", []):
            if item["alert_id"] not in seen:
                seen.add(item["alert_id"])
                created.append((item, position))
    return created


def run_set(runs, iterations, seed_start=0, scenarios=SCENARIOS):
    """Return per-scenario results for `runs` seeded runs of each scenario."""
    simulator = _load_simulator()
    results = {}
    counter = 0
    for scenario in scenarios:
        stats = {"runs": 0, "detected": 0, "false_positives": 0, "readings_to_alert": [], "severities": {}}
        for offset in range(runs):
            batches, _ = simulate(simulator, scenario, iterations, seed_start + offset)
            counter += 1
            tables = _create_tables(f"tst08-{counter}")
            created = detect(batches, tables[2])
            for table in tables:
                table.delete()
            expected = EXPECTED.get(scenario)
            stats["runs"] += 1
            hit = False
            for item, position in created:
                if expected and (item["patient_id"], item["rule"]) == expected:
                    hit = True
                    stats["readings_to_alert"].append(position)
                    stats["severities"][item["severity"]] = stats["severities"].get(item["severity"], 0) + 1
                else:
                    stats["false_positives"] += 1
            stats["detected"] += int(hit)
        results[scenario] = stats
    return results


def summarise(results):
    injected = sum(results[s]["runs"] for s in EXPECTED if s in results)
    detected = sum(results[s]["detected"] for s in EXPECTED if s in results)
    false_positives = sum(stats["false_positives"] for stats in results.values())
    rate = detected / injected if injected else 0.0
    return injected, detected, rate, false_positives


def _report(results, runs, iterations, seed_start):
    lines = [
        "SC-2 emergency detection rate (TST-08)",
        f"Runs per scenario: {runs}; iterations per run: {iterations}; "
        f"interval: {INTERVAL_SECONDS} s (fake clock); seeds {seed_start}..{seed_start + runs - 1}",
        f"Debounce: alert after {config.DEBOUNCE_ABNORMAL_READINGS} consecutive qualifying readings",
        "",
        f"{'scenario':<16}{'runs':>6}{'detected':>10}{'rate':>9}{'false pos':>11}  readings until alert  severity",
    ]
    for scenario, stats in results.items():
        expected = scenario in EXPECTED
        rate = f"{stats['detected'] / stats['runs']:.1%}" if expected else "n/a"
        delays = stats["readings_to_alert"]
        delay = f"{min(delays)}-{max(delays)}" if delays else "-"
        severity = ", ".join(f"{k} {v}" for k, v in sorted(stats["severities"].items())) or "-"
        lines.append(
            f"{scenario:<16}{stats['runs']:>6}{stats['detected'] if expected else '-':>10}"
            f"{rate:>9}{stats['false_positives']:>11}  {delay:<21} {severity}"
        )
    injected, detected, rate, false_positives = summarise(results)
    verdict = "MET" if rate >= TARGET else "NOT MET"
    lines += [
        "",
        f"Injected emergencies: {injected}; detected: {detected}; detection rate: {rate:.1%}",
        f"False-positive alert rows (all scenarios, including normal): {false_positives}",
        f"SC-2 target >= {TARGET:.0%}: {verdict}",
    ]
    return "\n".join(lines)


def _sensitivity(runs, seed_start, lengths):
    lines = [
        "",
        "Sensitivity to run length (the scenario reaches its critical value on the last iteration)",
        f"{'iterations':>10}  " + "  ".join(f"{s:>15}" for s in EXPECTED),
    ]
    for iterations in lengths:
        results = run_set(runs, iterations, seed_start, scenarios=list(EXPECTED))
        cells = [f"{results[s]['detected']}/{results[s]['runs']}" for s in EXPECTED]
        lines.append(f"{iterations:>10}  " + "  ".join(f"{cell:>15}" for cell in cells))
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--runs", type=int, default=1, help="runs per scenario (default 1)")
    parser.add_argument("--iterations", type=int, default=10, help="batches per run (default 10, as in SIM-02)")
    parser.add_argument("--seed-start", type=int, default=0)
    parser.add_argument("--sensitivity", action="store_true",
                        help="also report detection for run lengths 2 to 5 and 20")
    args = parser.parse_args(argv)
    if args.runs < 1 or args.iterations < 1:
        parser.error("--runs and --iterations must be 1 or more")

    for name in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE"):
        os.environ.pop(name, None)
    with mock_aws():
        results = run_set(args.runs, args.iterations, args.seed_start)
        print(_report(results, args.runs, args.iterations, args.seed_start))
        if args.sensitivity:
            print(_sensitivity(min(args.runs, 20), args.seed_start, (2, 3, 4, 5, 20)))
    _, _, rate, false_positives = summarise(results)
    return 0 if rate >= TARGET and false_positives == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
