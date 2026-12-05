import argparse
import json
import random
import sys
import time
import uuid
from datetime import UTC, datetime

PATIENT_IDS = ["P001", "P002", "P003"]
DEVICE_IDS = [f"DEV-{patient_id}-01" for patient_id in PATIENT_IDS]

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


def without_device(batch: dict, device_id: str) -> dict:
    """Return the batch minus one device's reading, as if that device stopped."""
    return {"readings": [row for row in batch["readings"] if row["device_id"] != device_id]}


def _non_negative_int(text: str) -> int:
    value = int(text)
    if value < 0:
        raise argparse.ArgumentTypeError("must be 0 or more")
    return value


# Scenario thresholds are educational project settings, not clinical guidance.
SCENARIO_TARGETS = {
    "falling_oxygen": ("spo2", 89),
    "high_heart_rate": ("heart_rate", 130),
    "fever": ("temperature_c", 39.0),
}


def main(argv=None) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--scenario",
        choices=["normal", *SCENARIO_TARGETS],
        default="normal",
    )
    parser.add_argument("--iterations", type=int, default=1)
    parser.add_argument("--interval", type=float, default=5.0)
    parser.add_argument("--api-url")
    parser.add_argument("--profile")
    parser.add_argument(
        "--pause-device",
        choices=DEVICE_IDS,
        help="stop sending this device's readings; the other devices continue",
    )
    parser.add_argument(
        "--pause-after",
        type=_non_negative_int,
        default=None,
        help="batches sent with every device before --pause-device stops (default 0)",
    )
    args = parser.parse_args(argv)
    if args.pause_after is not None and not args.pause_device:
        parser.error("--pause-after needs --pause-device")
    pause_after = args.pause_after or 0

    target = SCENARIO_TARGETS.get(args.scenario)
    for iteration in range(args.iterations):
        batch = generate_batch()
        if target:
            field, threshold = target
            reading = next(row for row in batch["readings"] if row["patient_id"] == "P002")
            baseline = BASELINES["P002"][field]
            value = baseline + (threshold - baseline) * (iteration + 1) / args.iterations
            reading[field] = round(value, 1) if field == "temperature_c" else round(value)

        if args.pause_device and iteration >= pause_after:
            if iteration == pause_after:
                print(
                    f"{args.pause_device} paused from batch {iteration + 1}; "
                    "the other devices continue.",
                    file=sys.stderr,
                )
            batch = without_device(batch, args.pause_device)

        if args.api_url:
            import sender

            sender.send_batch(
                args.api_url, batch, iteration + 1, profile=args.profile
            )
        else:
            print(json.dumps(batch))
        if iteration < args.iterations - 1:
            time.sleep(args.interval)


if __name__ == "__main__":
    main()
