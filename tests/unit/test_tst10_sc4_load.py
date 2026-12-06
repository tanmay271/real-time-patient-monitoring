"""Offline unit tests for the TST-10 load harness (no AWS calls)."""

import importlib.util
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from ingest import validation

_LOAD_SPEC = importlib.util.spec_from_file_location(
    "tst10_load_test",
    REPO_ROOT / "tests" / "load" / "load_test.py",
)
load_test = importlib.util.module_from_spec(_LOAD_SPEC)
sys.modules["tst10_load_test"] = load_test
_LOAD_SPEC.loader.exec_module(load_test)


def test_generated_batches_pass_ingest_validation_and_never_collide():
    now = datetime(2026, 12, 5, 18, 0, 0, tzinfo=UTC)
    planned = 1020  # 30s * 34 req/s
    base = load_test.compute_base_timestamp(now, planned, offset_seconds=None)

    seen_keys = set()
    for idx in range(planned):
        raw = load_test.build_batch(idx, base, batch_size=3).decode("utf-8")
        valid, errors = validation.validate_batch(raw, now=now)
        assert errors == []
        assert len(valid) == 3
        for item in valid:
            key = (item["patient_id"], item["timestamp"])
            assert key not in seen_keys
            seen_keys.add(key)


def test_stop_conditions_trigger_on_throttle_and_error_burst():
    stop = load_test.StopConditions(
        max_throttles=0,
        max_consecutive_errors=5,
        max_error_rate=0.10,
        min_samples_for_rate=20,
    )

    # First 429 triggers immediate stop when max_throttles == 0
    throttle = load_test.RequestOutcome(ok=False, status=429, latency_ms=25.0)
    reason = load_test._evaluate_stop_condition(
        throttle,
        throttles=1,
        consecutive_errors=1,
        total_requests=1,
        error_count=1,
        stop=stop,
    )
    assert reason is not None and "429" in reason

    # 5 consecutive non-throttle errors trigger stop
    err500 = load_test.RequestOutcome(ok=False, status=500, latency_ms=25.0)
    reason = load_test._evaluate_stop_condition(
        err500,
        throttles=0,
        consecutive_errors=5,
        total_requests=10,
        error_count=5,
        stop=stop,
    )
    assert reason is not None and "consecutive" in reason

    forbidden = load_test.RequestOutcome(ok=False, status=403, latency_ms=25.0)
    reason = load_test._evaluate_stop_condition(
        forbidden,
        throttles=0,
        consecutive_errors=1,
        total_requests=1,
        error_count=1,
        stop=stop,
    )
    assert reason == "authorization failed (HTTP 403)"


def test_report_redacts_api_url_and_calculates_sc4():
    summary = load_test.LoadSummary(
        started_at="2026-12-05T18:00:00Z",
        ended_at="2026-12-05T18:00:30Z",
        elapsed_seconds=30.0,
        target_rps=34.0,
        batch_size=3,
        total_requests=1020,
        http_200=1020,
        readings_sent=3060,
        accepted=3060,
        latencies_ms=[40.0, 50.0, 60.0],
        quota_info="ConcurrentExecutions=1000, UnreservedConcurrentExecutions=1000",
    )
    report = load_test.format_report(summary, load_test.StopConditions())
    assert "102.00 readings/s" in report
    assert "SC-4 (~100 r/s)     : MET" in report

    summary.rejected = 1
    assert not summary.sc4_met


def test_load_test_refuses_duplicate_patient_keys_and_missing_quota(monkeypatch):
    common = dict(
        api_url="https://example.test",
        target_rps=34.0,
        duration_seconds=30.0,
        workers=32,
        timeout_seconds=5.0,
        profile=None,
        stop=load_test.StopConditions(),
        check_quota=True,
        timestamp_offset_seconds=None,
    )
    with pytest.raises(ValueError, match="distinct patients"):
        load_test.run_load_test(batch_size=4, **common)

    class SessionWithoutQuota:
        def get_credentials(self):
            return object()

    monkeypatch.setattr(load_test.botocore.session, "Session", lambda profile: SessionWithoutQuota())
    monkeypatch.setattr(
        load_test, "check_lambda_concurrency_quota", lambda session: "unavailable (AccessDeniedException)"
    )
    with pytest.raises(RuntimeError, match="quota check unavailable"):
        load_test.run_load_test(batch_size=3, **common)
