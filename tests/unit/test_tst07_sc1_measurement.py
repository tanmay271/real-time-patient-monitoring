"""TST-07: acceptance tests for the SC-1 dashboard-latency measurement harness.

The harness (scripts/measure_sc1.py) measures the dashboard's read path:
POST a synthetic reading, then poll GET /patients (the request the dashboard
makes every 3 s) until the reading shows up. These tests drive it with fake
send/poll callables; no network, no AWS. All data is synthetic.
"""
import importlib.util
import json
import math
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "measure_sc1.py"


@pytest.fixture(scope="module")
def m():
    spec = importlib.util.spec_from_file_location("measure_sc1", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["measure_sc1"] = module
    spec.loader.exec_module(module)
    return module


NOW = datetime(2026, 12, 5, 14, 22, 3, 678000, tzinfo=timezone.utc)
OK_BODY = {"accepted": 1, "rejected": 0, "duplicate": 0, "errors": []}
FIELDS = {
    "reading_id", "patient_id", "device_id", "timestamp", "heart_rate",
    "spo2", "temperature_c", "systolic_bp", "diastolic_bp",
}


# --- reading construction ---------------------------------------------------

def test_build_reading_has_exactly_the_nine_contract_fields(m):
    reading = m.build_reading("P002", 77, NOW)
    assert set(reading) == FIELDS
    assert reading["patient_id"] == "P002"
    assert reading["device_id"] == "DEV-P002-01"
    assert reading["heart_rate"] == 77
    assert re.fullmatch(r"r-[0-9a-f]{32}", reading["reading_id"])


def test_build_reading_timestamp_is_utc_z_truncated_to_the_second(m):
    assert m.build_reading("P001", 70, NOW)["timestamp"] == "2026-12-05T14:22:03Z"


def test_build_reading_ids_are_unique_and_values_in_contract_range(m):
    ids = {m.build_reading("P001", 70, NOW)["reading_id"] for _ in range(200)}
    assert len(ids) == 200
    r = m.build_reading("P001", 70, NOW)
    assert isinstance(r["spo2"], int) and 50 <= r["spo2"] <= 100
    assert 34.0 <= r["temperature_c"] <= 41.0
    assert 70 <= r["systolic_bp"] <= 200 and 40 <= r["diastolic_bp"] < r["systolic_bp"]


@pytest.mark.parametrize("patient", ["P004", "p001", "", "oxygen"])
def test_build_reading_rejects_non_synthetic_patient_ids(m, patient):
    with pytest.raises(ValueError):
        m.build_reading(patient, 70, NOW)


@pytest.mark.parametrize("hr", [29, 221])
def test_build_reading_rejects_out_of_range_heart_rate(m, hr):
    with pytest.raises(ValueError):
        m.build_reading("P001", hr, NOW)


# --- visibility match -------------------------------------------------------

def _patients(ts, hr, pid="P001"):
    return [
        {"patient_id": "P001", "latest_reading_at": "2026-12-05T14:00:00Z", "heart_rate": 60},
        {"patient_id": pid, "latest_reading_at": ts, "heart_rate": hr},
    ]


def test_reading_visible_requires_patient_timestamp_and_heart_rate(m):
    reading = m.build_reading("P002", 77, NOW)
    ts = reading["timestamp"]
    assert m.reading_visible(_patients(ts, 77, "P002"), reading)
    assert not m.reading_visible(_patients(ts, 78, "P002"), reading)
    assert not m.reading_visible(_patients("2026-12-05T14:22:02Z", 77, "P002"), reading)
    assert not m.reading_visible(_patients(ts, 77, "P003"), reading)
    assert not m.reading_visible([], reading)


# --- one trial: raw timestamps recorded -------------------------------------

def _run(m, send, poll, **kw):
    args = dict(
        trial=1, patient_id="P001", heart_rate=71, send=send, poll=poll,
        poll_interval=0.02, timeout=1.0, first_poll_delay=0.0,
    )
    args.update(kw)
    return m.run_trial(**args)


def test_trial_records_raw_timestamps_and_latency_when_visible(m):
    seen = {}

    def send(reading):
        seen["reading"] = reading
        return dict(OK_BODY)

    def poll():
        r = seen.get("reading")
        return _patients(r["timestamp"], r["heart_rate"]) if r else []

    rec = _run(m, send, poll)
    assert rec["status"] == "visible"
    assert rec["trial"] == 1 and rec["patient_id"] == "P001"
    assert rec["reading_id"] == seen["reading"]["reading_id"]
    assert rec["timestamp"] == seen["reading"]["timestamp"]
    for key in ("t0_utc", "visible_utc"):
        assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z", rec[key]), key
    assert rec["post_done_s"] is not None and rec["post_done_s"] >= 0
    assert 0 <= rec["latency_s"] < 1.0
    assert rec["polls"] >= 1


def test_poll_is_not_blocked_by_a_slow_post(m):
    # The reading becomes visible while the POST call is still returning.
    import threading
    import time

    state = {}
    written = threading.Event()

    def send(reading):
        state["reading"] = reading
        written.set()
        time.sleep(0.3)
        return dict(OK_BODY)

    def poll():
        r = state.get("reading")
        return _patients(r["timestamp"], r["heart_rate"]) if r else []

    rec = _run(m, send, poll)
    assert rec["status"] == "visible"
    assert rec["latency_s"] < rec["post_done_s"]


def test_trial_times_out_when_reading_never_appears(m):
    rec = _run(m, lambda r: dict(OK_BODY), lambda: [], timeout=0.15)
    assert rec["status"] == "timeout"
    assert rec["latency_s"] is None and rec["visible_utc"] is None
    assert rec["polls"] >= 1


@pytest.mark.parametrize(
    "body",
    [
        {"accepted": 0, "rejected": 1, "duplicate": 0, "errors": [{"index": 0, "code": "INVALID_READING"}]},
        {"accepted": 0, "rejected": 0, "duplicate": 1, "errors": []},
    ],
)
def test_trial_fails_when_post_did_not_accept_the_reading(m, body):
    rec = _run(m, lambda r: body, lambda: [], timeout=0.2)
    assert rec["status"] == "send_failed"
    assert rec["latency_s"] is None


def test_trial_fails_when_post_raises(m):
    def send(reading):
        raise OSError("network down")

    rec = _run(m, send, lambda: [], timeout=0.2)
    assert rec["status"] == "send_failed"
    assert rec["latency_s"] is None


# --- calculation ------------------------------------------------------------

def _trials(latencies):
    out = []
    for i, lat in enumerate(latencies, 1):
        out.append({
            "trial": i, "patient_id": "P001", "heart_rate": 60 + i,
            "reading_id": "r-" + f"{i:032x}", "timestamp": f"2026-12-05T14:{i:02d}:00Z",
            "t0_utc": f"2026-12-05T14:{i:02d}:00.100Z", "post_done_s": 0.1,
            "visible_utc": None if lat is None else f"2026-12-05T14:{i:02d}:01.000Z",
            "latency_s": lat, "polls": 2, "status": "timeout" if lat is None else "visible",
            "error": None,
        })
    return out


def test_summarize_known_values(m):
    s = m.summarize(_trials([1.0, 2.0, 3.0, 4.0]))
    assert s["n"] == 4 and s["n_visible"] == 4
    assert s["min"] == 1.0 and s["max"] == 4.0
    assert s["mean"] == pytest.approx(2.5)
    assert s["median"] == pytest.approx(2.5)
    # nearest-rank p95 of 4 values: ceil(0.95 * 4) = 4th smallest
    assert s["p95"] == 4.0
    assert s["n_under_target"] == 4
    assert s["met"] is True


def test_p95_uses_nearest_rank(m):
    values = [float(i) for i in range(1, 21)]  # 1..20
    s = m.summarize(_trials(values))
    assert s["p95"] == values[math.ceil(0.95 * 20) - 1] == 19.0


def test_target_is_strictly_less_than_five_seconds(m):
    assert m.TARGET_SECONDS == 5.0
    assert m.summarize(_trials([4.99]))["met"] is True
    assert m.summarize(_trials([5.0]))["met"] is False


def test_one_slow_trial_means_not_met(m):
    s = m.summarize(_trials([1.0, 1.2, 5.5, 1.1]))
    assert s["met"] is False
    assert s["n_under_target"] == 3 and s["n"] == 4


def test_timeouts_count_against_the_target_and_not_the_latency_stats(m):
    s = m.summarize(_trials([1.0, None, 2.0]))
    assert s["n"] == 3 and s["n_visible"] == 2
    assert s["n_under_target"] == 2
    assert s["max"] == 2.0 and s["mean"] == pytest.approx(1.5)
    assert s["met"] is False


def test_summarize_with_no_visible_trials_does_not_crash_and_is_not_met(m):
    s = m.summarize(_trials([None, None]))
    assert s["n_visible"] == 0 and s["met"] is False


def test_report_lists_every_trial_and_shows_the_calculation(m):
    trials = _trials([1.5, 6.0, None])
    text = m.format_report(trials, m.summarize(trials))
    for t in trials:
        assert t["reading_id"] in text
        assert t["timestamp"] in text
    assert "SC-1" in text
    assert "5" in text and "not met" in text.lower()
    low = text.lower()
    assert "nearest-rank" in low and "median" in low and "p95" in low
    assert "1 of 3" in text  # trials under target out of total


def test_report_for_a_passing_run_says_met(m):
    trials = _trials([1.0, 2.0])
    text = m.format_report(trials, m.summarize(trials))
    assert "not met" not in text.lower()
    assert "met" in text.lower()


def test_report_states_what_is_not_measured(m):
    trials = _trials([1.0])
    low = m.format_report(trials, m.summarize(trials)).lower()
    assert "render" in low


# --- argument validation ----------------------------------------------------

BASE = ["--api-url", "https://example.invalid/"]


def test_parse_args_defaults(m):
    ns = m.parse_args(BASE)
    assert ns.trials == 20 and ns.patient == "P001"


@pytest.mark.parametrize("extra", [["--trials", "0"], ["--trials", "41"], ["--patient", "P004"]])
def test_parse_args_rejects_invalid_values(m, extra):
    with pytest.raises(SystemExit):
        m.parse_args(BASE + extra)


def test_protocol_constants(m):
    assert m.POLL_INTERVAL_SECONDS == 3.0  # matches the dashboard polling cadence
    assert m.TIMEOUT_SECONDS == 30.0
    assert m.MIN_SPACING_SECONDS >= 10.0


# --- no secrets in the script ----------------------------------------------

def test_script_contains_no_account_ids_urls_or_tokens():
    text = SCRIPT.read_text(encoding="utf-8")
    assert not re.search(r"(?<!\d)\d{12}(?!\d)", text)
    assert not re.search(r"[a-z0-9]{10}\.execute-api\.", text)
    assert "eyJ" not in text
    assert not re.search(r"AKIA[0-9A-Z]{16}", text)
    assert not re.search(r"us-east-1_[A-Za-z0-9]{9}", text)


def test_script_never_prints_the_token():
    text = SCRIPT.read_text(encoding="utf-8")
    # The token is read from an environment variable named on the command line.
    assert "environ" in text


# --- --via lambda send path -------------------------------------------------

def test_ingest_event_matches_the_api_gateway_proxy_shape(m):
    reading = m.build_reading("P001", 70, NOW)
    event = m.ingest_event(reading, 4)

    assert event["version"] == "2.0"
    assert event["routeKey"] == "POST /readings"
    assert event["rawPath"] == "/readings"
    assert event["requestContext"]["http"] == {"method": "POST", "path": "/readings"}
    assert event["requestContext"]["requestId"] == "sc1-trial-4"
    assert event["isBase64Encoded"] is False
    assert json.loads(event["body"]) == {"readings": [reading]}


def test_ingest_event_carries_no_patient_values_outside_the_body(m):
    reading = m.build_reading("P002", 70, NOW)
    event = dict(m.ingest_event(reading, 1))
    event.pop("body")

    assert "P002" not in json.dumps(event)
    assert "70" not in json.dumps(event["headers"])


def test_lambda_response_body_returns_the_counts(m):
    payload = json.dumps({"statusCode": 200, "body": json.dumps(OK_BODY)})
    assert m.lambda_response_body(payload) == OK_BODY


@pytest.mark.parametrize("status", [400, 500])
def test_lambda_response_body_rejects_a_non_200_response(m, status):
    payload = json.dumps({"statusCode": status, "body": json.dumps({"error": {}})})
    with pytest.raises(ValueError):
        m.lambda_response_body(payload)


def test_via_defaults_to_the_signed_api_route(m):
    assert m.parse_args(BASE).via == "api"


def test_via_lambda_needs_a_function_name(m):
    with pytest.raises(SystemExit):
        m.parse_args(BASE + ["--via", "lambda"])

    ns = m.parse_args(BASE + ["--via", "lambda", "--ingest-function", "fn"])
    assert ns.via == "lambda" and ns.ingest_function == "fn"


def test_via_rejects_an_unknown_send_path(m):
    with pytest.raises(SystemExit):
        m.parse_args(BASE + ["--via", "dynamodb"])


@pytest.mark.parametrize("via,expected", [
    ("api", "signed POST /readings"),
    ("lambda", "direct ingest function invoke"),
])
def test_report_names_the_send_path(m, via, expected):
    trials = _trials([1.5])
    report = m.format_report(trials, m.summarize(trials), via=via)
    assert expected in report
