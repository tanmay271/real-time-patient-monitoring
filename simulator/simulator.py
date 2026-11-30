import argparse
import json
import random
import time
import uuid
from datetime import UTC, datetime, timezone
from os import read
from typing import Literal

PATIENT_IDS = ["P001", "P002", "P003"]

BASELINES = {
    "P001": {
        "heart_rate": 72,
        "spo2": 98,
        "temperature_c": 36.7,
        "systolic_bp": 120,
        "diastolic_bp": 80,
    },
    "P002": {
        "heart_rate": 78,
        "spo2": 97,
        "temperature_c": 36.5,
        "systolic_bp": 125,
        "diastolic_bp": 82,
    },
    "P003": {
        "heart_rate": 68,
        "spo2": 99,
        "temperature_c": 36.9,
        "systolic_bp": 115,
        "diastolic_bp": 75,
    },
}


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _now_iso() -> str:
    return _now_utc().strftime("%Y-%m-%dT%H:%M:%SZ")


def _clamp(value: float, lower: float, upper: float) -> int | float:
    return max(lower, min(upper, value))


def generate_reading(patient_id: str) -> dict:
    baseline = BASELINES[patient_id]
    heart_rate = int(_clamp(baseline["heart_rate"] + random.randint(-4, 4), 30, 220))
    spo2 = int(_clamp(baseline["spo2"] + random.randint(-1, 1), 50, 100))
    systolic_bp = int(_clamp(baseline["systolic_bp"] + random.randint(-4, 4), 70, 200))
    diastolic_bp = int(
        _clamp(baseline["diastolic_bp"] + random.randint(-3, 3), 40, 120)
    )
    diastolic_bp = min(diastolic_bp, systolic_bp - 1)

    temperature_c = baseline["temperature_c"] + random.uniform(-0.2, 0.2)
    temperature_c = round(float(_clamp(temperature_c, 34.0, 41.0)), 1)

    return {
        "reading_id": "r-" + uuid.uuid4().hex,
        "patient_id": patient_id,
        "device_id": f"DEV-{patient_id}-01",
        "timestamp": _now_iso(),
        "heart_rate": heart_rate,
        "spo2": spo2,
        "temperature_c": temperature_c,
        "systolic_bp": systolic_bp,
        "diastolic_bp": diastolic_bp,
    }


def generate_batch() -> dict:
    return {"readings": [generate_reading(patient_id) for patient_id in PATIENT_IDS]}


def run_normal_scenario(
    iterations: int, interval: float, randomize_interval: bool = False
) -> list[dict[str, list]]:
    readings = []

    for i in range(iterations):
        batch = generate_batch()
        print(json.dumps(batch))
        readings.append(batch)

        if randomize_interval and i < iterations - 1:
            time.sleep(random.uniform(interval * 0.5, interval * 1.5))
        elif i < iterations - 1:
            time.sleep(interval)

    return readings


def values_to_critical_threshold(
    start: float, end: float, iterations: int
) -> list[int | float]:
    total = start - end if start > end else end - start

    if isinstance(start, float) or isinstance(end, float):
        total += round(number=random.uniform(0, end - 34.0 if start > end else 41.0 - end), ndigits=1)

        cuts = sorted([round(number=random.uniform(0, total), ndigits=1) for _ in range(iterations - 1)])
        points = [0, *cuts, total]

        return [
            -(points[i + 1] - points[i]) if start > end else points[i + 1] - points[i]
            for i in range(iterations)
        ]
    elif isinstance(start, int) and isinstance(end, int):
        total = int(total) + iterations
        cuts = sorted(random.sample(range(1, total), iterations - 1))

        points = [0, *cuts, total]

        return [
            -(points[i + 1] - points[i] - random.choice([0, 1]))
            if start > end
            else points[i + 1] - points[i] - random.choice([0, 1])
            for i in range(iterations)
        ]


def run_scenario(
    iterations: int,
    interval: float,
    field: Literal["spo2", "heart_rate", "temperature_c"],
    critical_threshold: float,
    patient: str = "P002",
    randomize_interval: bool = False,
) -> list[dict[str, list]]:
    readings = []

    shift_vals = values_to_critical_threshold(
        BASELINES[patient][field], critical_threshold, iterations
    )
    prev_field_val = BASELINES[patient][field]

    for i in range(iterations):
        batch = {"readings": []}

        for patient_id in PATIENT_IDS:
            if patient_id == patient:
                reading = generate_reading(patient_id)
                reading[field] = round(number=prev_field_val + shift_vals[i], ndigits=1)
                prev_field_val = reading[field]

                batch["readings"].append(reading)
            else:
                batch["readings"].append(generate_reading(patient_id))

        readings.append(batch)
        print(json.dumps(batch, indent=2))

        if randomize_interval and i < iterations - 1:
            time.sleep(random.uniform(interval * 0.5, interval * 1.5))
        elif i < iterations - 1:
            time.sleep(interval)

    return readings


def main(argv=None) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--scenario",
        choices=["normal", "falling_oxygen", "high_heart_rate", "fever"],
        default="normal",
    )
    parser.add_argument("--iterations", type=int, default=1)
    parser.add_argument("--interval", type=float, default=5.0)
    args = parser.parse_args(argv)

    match args.scenario:
        case "normal":
            run_normal_scenario(args.iterations, args.interval)
        case "falling_oxygen":
            run_scenario(
                iterations=args.iterations,
                interval=args.interval,
                field="spo2",
                critical_threshold=89,
            )
        case "high_heart_rate":
            run_scenario(
                iterations=args.iterations,
                interval=args.interval,
                field="heart_rate",
                critical_threshold=130,
            )
        case "fever":
            run_scenario(
                iterations=args.iterations,
                interval=args.interval,
                field="temperature_c",
                critical_threshold=39.0,
            )


if __name__ == "__main__":
    main()
