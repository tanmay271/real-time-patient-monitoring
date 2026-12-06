"""TST-10 (SC-4): Sustained ingestion throughput load harness.

Targets ~100 readings/s (default 34 req/s x 3 patients/batch = 102 readings/s)
against POST /readings with AWS SigV4 signing. Enforces documented stop
conditions (throttling, consecutive errors, error-rate bursts, max duration)
and prints sanitized raw metrics + calculations suitable for docs/evidence/.

Uses only Python 3.13 stdlib + botocore (included with boto3). Never prints
credentials, AWS account IDs, or the full API invoke URL.
"""

from __future__ import annotations

import argparse
import http.client
import json
import math
import random
import signal
import sys
import threading
import time
import urllib.parse
import uuid
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import botocore.session
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.exceptions import BotoCoreError, ClientError

SERVICE = "execute-api"
REGION = "us-east-1"
PATIENT_IDS = ("P001", "P002", "P003")

# Normal baseline values within docs/data-dictionary.md limits so the load test
# measures ingestion throughput without generating spurious alert storms.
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

MAX_AGE_SECONDS = 7 * 86400
MAX_FUTURE_SECONDS = 5 * 60


@dataclass(frozen=True)
class StopConditions:
    max_throttles: int = 0
    max_consecutive_errors: int = 5
    max_error_rate: float = 0.10
    min_samples_for_rate: int = 20
    max_duration_seconds: float = 300.0


@dataclass
class RequestOutcome:
    ok: bool
    status: int | None
    latency_ms: float
    accepted: int = 0
    rejected: int = 0
    duplicate: int = 0
    conflict_errors: int = 0
    validation_errors: int = 0
    error_reason: str | None = None


@dataclass
class LoadSummary:
    started_at: str
    ended_at: str
    elapsed_seconds: float
    target_rps: float
    batch_size: int
    total_requests: int = 0
    http_200: int = 0
    status_counts: Counter = field(default_factory=Counter)
    network_errors: Counter = field(default_factory=Counter)
    readings_sent: int = 0
    accepted: int = 0
    rejected: int = 0
    duplicate: int = 0
    conflict_errors: int = 0
    validation_errors: int = 0
    latencies_ms: list[float] = field(default_factory=list)
    stop_reason: str = "completed"
    quota_info: str = "not checked"

    @property
    def accepted_readings_per_sec(self) -> float:
        if self.elapsed_seconds <= 0:
            return 0.0
        return self.accepted / self.elapsed_seconds

    @property
    def completed_rps(self) -> float:
        if self.elapsed_seconds <= 0:
            return 0.0
        return self.total_requests / self.elapsed_seconds

    @property
    def error_count(self) -> int:
        return self.total_requests - self.http_200

    @property
    def sc4_met(self) -> bool:
        return (
            self.stop_reason == "completed"
            and self.accepted_readings_per_sec >= 100.0
            and self.error_count == 0
            and self.rejected == 0
            and self.duplicate == 0
            and self.accepted == self.readings_sent
        )


def parse_readings_endpoint(api_url: str) -> tuple[str, int, str, str]:
    """Validate an HTTPS API base URL and return (host, port, path, full_url)."""
    parts = urllib.parse.urlsplit(api_url)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username is not None
        or parts.query
        or parts.fragment
        or any(char.isspace() or ord(char) < 32 for char in api_url)
    ):
        raise ValueError(
            "API URL must be a valid HTTPS base URL without query/fragment"
        )
    port = parts.port or 443
    if port == 0:
        raise ValueError("API URL port is invalid")
    base_path = parts.path.rstrip("/")
    path = f"{base_path}/readings"
    full_url = f"https://{parts.netloc}{path}"
    return parts.hostname, port, path, full_url


def _clamp(value: float, lower: float, upper: float) -> float:
    return max(lower, min(upper, value))


def generate_reading(patient_id: str, timestamp_iso: str) -> dict:
    baseline = BASELINES[patient_id]
    heart_rate = int(_clamp(baseline["heart_rate"] + random.randint(-4, 4), 30, 220))
    spo2 = int(_clamp(baseline["spo2"] + random.randint(-1, 1), 50, 100))
    systolic_bp = int(_clamp(baseline["systolic_bp"] + random.randint(-4, 4), 70, 200))
    diastolic_bp = int(
        _clamp(baseline["diastolic_bp"] + random.randint(-3, 3), 40, 120)
    )
    diastolic_bp = min(diastolic_bp, systolic_bp - 1)
    # Keep as float rounded to 1 decimal place so JSON always carries ".X" (exponent == -1).
    temperature_c = round(
        float(
            _clamp(baseline["temperature_c"] + random.uniform(-0.2, 0.2), 34.0, 41.0)
        ),
        1,
    )

    return {
        "reading_id": f"r-{uuid.uuid4().hex}",
        "patient_id": patient_id,
        "device_id": f"DEV-{patient_id}-01",
        "timestamp": timestamp_iso,
        "heart_rate": heart_rate,
        "spo2": spo2,
        "temperature_c": temperature_c,
        "systolic_bp": systolic_bp,
        "diastolic_bp": diastolic_bp,
    }


def compute_base_timestamp(
    now_utc: datetime, planned_batches: int, offset_seconds: int | None
) -> datetime:
    """Choose a starting UTC timestamp so stepping +1s/batch avoids collisions and freshness limits."""
    if offset_seconds is None:
        offset = planned_batches + 60
    else:
        offset = offset_seconds
    if offset >= MAX_AGE_SECONDS - 300:
        raise ValueError(
            "Planned batch count/offset exceeds 7-day validation retention window"
        )
    base = now_utc - timedelta(seconds=offset)
    end_ts = base + timedelta(seconds=max(0, planned_batches - 1))
    if (end_ts - now_utc).total_seconds() > MAX_FUTURE_SECONDS - 30:
        raise ValueError(
            "Timestamp progression would exceed +5 minute future skew limit"
        )
    return base


def build_batch(
    batch_index: int, base_timestamp: datetime, batch_size: int = 3
) -> bytes:
    """Build one JSON-encoded batch with a unique 1-second timestamp per batch."""
    ts = (base_timestamp + timedelta(seconds=batch_index)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    readings = [
        generate_reading(PATIENT_IDS[i % len(PATIENT_IDS)], ts)
        for i in range(batch_size)
    ]
    return json.dumps({"readings": readings}, separators=(",", ":")).encode("utf-8")


def check_lambda_concurrency_quota(session: botocore.session.Session) -> str:
    """Query account-wide Lambda concurrency settings without exposing account IDs."""
    try:
        client = session.create_client("lambda", region_name=REGION)
        limit = client.get_account_settings().get("AccountLimit", {})
        concurrent = limit.get("ConcurrentExecutions")
        unreserved = limit.get("UnreservedConcurrentExecutions")
        return (
            f"ConcurrentExecutions={concurrent}, "
            f"UnreservedConcurrentExecutions={unreserved}"
        )
    except (BotoCoreError, ClientError, OSError) as exc:
        code = (
            getattr(exc, "response", {})
            .get("Error", {})
            .get("Code", type(exc).__name__)
        )
        return f"unavailable ({code}; confirm account quota before running)"


class _KeepAliveSignerClient:
    """Thread-local HTTPS keep-alive client with per-request SigV4 signing."""

    def __init__(
        self,
        host: str,
        port: int,
        path: str,
        full_url: str,
        credentials,
        timeout: float,
    ) -> None:
        self.host = host
        self.port = port
        self.path = path
        self.full_url = full_url
        self.credentials = credentials
        self.timeout = timeout
        self._cred_lock = threading.Lock()
        self._local = threading.local()

    def _get_connection(self) -> http.client.HTTPSConnection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = http.client.HTTPSConnection(
                self.host, self.port, timeout=self.timeout
            )
            self._local.conn = conn
        return conn

    def _reset_connection(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass
            self._local.conn = None

    def _sign_headers(self, body: bytes) -> dict[str, str]:
        with self._cred_lock:
            frozen = self.credentials.get_frozen_credentials()
        req = AWSRequest(
            method="POST",
            url=self.full_url,
            data=body,
            headers={"Content-Type": "application/json"},
        )
        SigV4Auth(frozen, SERVICE, REGION).add_auth(req)
        return dict(req.headers.items())

    def post_batch(self, body: bytes) -> RequestOutcome:
        headers = self._sign_headers(body)
        conn = self._get_connection()
        started = time.perf_counter()
        try:
            conn.request("POST", self.path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            latency_ms = (time.perf_counter() - started) * 1000.0
            status = resp.status
        except (http.client.HTTPException, OSError, TimeoutError) as exc:
            latency_ms = (time.perf_counter() - started) * 1000.0
            self._reset_connection()
            return RequestOutcome(
                ok=False,
                status=None,
                latency_ms=latency_ms,
                error_reason=type(exc).__name__,
            )

        if status != 200:
            return RequestOutcome(ok=False, status=status, latency_ms=latency_ms)

        try:
            payload = json.loads(raw)
            accepted = int(payload.get("accepted", 0))
            rejected = int(payload.get("rejected", 0))
            duplicate = int(payload.get("duplicate", 0))
            errors = payload.get("errors") or []
            conflicts = sum(
                1 for e in errors if e.get("code") == "READING_TIME_CONFLICT"
            )
            val_errs = sum(1 for e in errors if e.get("code") == "INVALID_READING")
        except (ValueError, TypeError, AttributeError):
            return RequestOutcome(
                ok=False,
                status=status,
                latency_ms=latency_ms,
                error_reason="InvalidResponseJSON",
            )

        return RequestOutcome(
            ok=True,
            status=status,
            latency_ms=latency_ms,
            accepted=accepted,
            rejected=rejected,
            duplicate=duplicate,
            conflict_errors=conflicts,
            validation_errors=val_errs,
        )


def _evaluate_stop_condition(
    outcome: RequestOutcome,
    throttles: int,
    consecutive_errors: int,
    total_requests: int,
    error_count: int,
    stop: StopConditions,
) -> str | None:
    if outcome.status in (429, 503) and throttles > stop.max_throttles:
        return f"HTTP {outcome.status} stop condition reached (count={throttles})"
    if outcome.status in (401, 403):
        return f"authorization failed (HTTP {outcome.status})"
    if consecutive_errors >= stop.max_consecutive_errors:
        return f"consecutive error threshold reached ({consecutive_errors})"
    if (
        total_requests >= stop.min_samples_for_rate
        and (error_count / total_requests) > stop.max_error_rate
    ):
        rate_pct = (error_count / total_requests) * 100.0
        return f"error rate threshold exceeded ({rate_pct:.1f}% > {stop.max_error_rate * 100.0:.1f}%)"
    return None


def _percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    rank = (pct / 100.0) * (len(sorted_values) - 1)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return sorted_values[low]
    return sorted_values[low] + (sorted_values[high] - sorted_values[low]) * (
        rank - low
    )


def format_report(summary: LoadSummary, stop: StopConditions) -> str:
    sorted_lat = sorted(summary.latencies_ms)
    p50 = _percentile(sorted_lat, 50)
    p95 = _percentile(sorted_lat, 95)
    p99 = _percentile(sorted_lat, 99)
    lat_min = sorted_lat[0] if sorted_lat else 0.0
    lat_max = sorted_lat[-1] if sorted_lat else 0.0
    lat_mean = (sum(sorted_lat) / len(sorted_lat)) if sorted_lat else 0.0

    status_str = (
        ", ".join(f"{k}:{v}" for k, v in sorted(summary.status_counts.items()))
        or "none"
    )
    net_err_str = (
        ", ".join(f"{k}:{v}" for k, v in sorted(summary.network_errors.items()))
        or "none"
    )
    verdict = "MET" if summary.sc4_met else "NOT MET"

    lines = [
        "=== TST-10 (SC-4) Ingestion Load Test Report ===",
        f"Lambda quota check  : {summary.quota_info}",
        f"Unit definition     : {summary.target_rps:.1f} req/s x {summary.batch_size} readings/req "
        f"= {summary.target_rps * summary.batch_size:.1f} readings/s",
        "Stop conditions     : "
        f"max_throttles={stop.max_throttles} (HTTP 429/503), "
        f"max_consecutive_errors={stop.max_consecutive_errors}, "
        f"max_error_rate={stop.max_error_rate:.0%} (after {stop.min_samples_for_rate} req), "
        f"max_duration={stop.max_duration_seconds:.0f}s",
        f"Started (UTC)       : {summary.started_at}",
        f"Ended (UTC)         : {summary.ended_at}",
        f"Elapsed             : {summary.elapsed_seconds:.3f} s",
        f"Run status          : {summary.stop_reason}",
        "",
        "--- Request & Reading Counts ---",
        f"Total requests      : {summary.total_requests}",
        f"HTTP 200 OK         : {summary.http_200}",
        f"HTTP status counts  : {status_str}",
        f"Network/JSON errors : {net_err_str}",
        f"Readings submitted  : {summary.readings_sent}",
        f"Readings accepted   : {summary.accepted}",
        f"Readings rejected   : {summary.rejected} "
        f"(conflicts={summary.conflict_errors}, invalid={summary.validation_errors})",
        f"Readings duplicate  : {summary.duplicate}",
        "",
        "--- Latency (ms) ---",
        f"min={lat_min:.1f}  mean={lat_mean:.1f}  p50={p50:.1f}  p95={p95:.1f}  p99={p99:.1f}  max={lat_max:.1f}",
        "",
        "--- Throughput Calculation ---",
        f"Completed req/s     : {summary.total_requests} / {summary.elapsed_seconds:.3f} = {summary.completed_rps:.2f} req/s",
        f"Accepted readings/s : {summary.accepted} / {summary.elapsed_seconds:.3f} = {summary.accepted_readings_per_sec:.2f} readings/s",
        f"SC-4 (~100 r/s)     : {verdict}",
    ]
    return "\n".join(lines)


def run_load_test(
    api_url: str,
    target_rps: float,
    duration_seconds: float,
    batch_size: int,
    workers: int,
    timeout_seconds: float,
    profile: str | None,
    stop: StopConditions,
    check_quota: bool,
    timestamp_offset_seconds: int | None,
) -> LoadSummary:
    if duration_seconds < 1 or duration_seconds > stop.max_duration_seconds:
        raise ValueError(
            f"duration must be between 1 and {stop.max_duration_seconds} seconds"
        )
    if target_rps <= 0:
        raise ValueError("target_rps must be positive")
    if not 1 <= batch_size <= len(PATIENT_IDS):
        raise ValueError("batch_size must be between 1 and 3 distinct patients")

    host, port, path, full_url = parse_readings_endpoint(api_url)
    session = botocore.session.Session(profile=profile)
    credentials = session.get_credentials()
    if credentials is None:
        raise RuntimeError(
            "No AWS credentials found. Configure AWS_PROFILE or --profile."
        )

    quota_info = (
        check_lambda_concurrency_quota(session)
        if check_quota
        else "skipped (--skip-quota-check)"
    )
    if check_quota and quota_info.startswith("unavailable"):
        raise RuntimeError(f"Lambda concurrency quota check {quota_info}")

    planned_batches = max(1, int(math.ceil(target_rps * duration_seconds)))
    now_utc = datetime.now(UTC)
    base_ts = compute_base_timestamp(now_utc, planned_batches, timestamp_offset_seconds)

    client = _KeepAliveSignerClient(
        host=host,
        port=port,
        path=path,
        full_url=full_url,
        credentials=credentials,
        timeout=timeout_seconds,
    )

    summary = LoadSummary(
        started_at=now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        ended_at="",
        elapsed_seconds=0.0,
        target_rps=target_rps,
        batch_size=batch_size,
        quota_info=quota_info,
    )

    stop_event = threading.Event()
    lock = threading.Lock()
    throttles = 0
    consecutive_errors = 0

    def handle_sigint(_signum, _frame) -> None:
        with lock:
            if summary.stop_reason == "completed":
                summary.stop_reason = "interrupted by user (SIGINT)"
        stop_event.set()

    prev_sigint = signal.signal(signal.SIGINT, handle_sigint)

    def record_outcome(fut: Future[RequestOutcome]) -> None:
        nonlocal throttles, consecutive_errors
        outcome = fut.result()
        with lock:
            summary.total_requests += 1
            summary.latencies_ms.append(outcome.latency_ms)
            if outcome.status is not None:
                summary.status_counts[outcome.status] += 1
            if outcome.error_reason is not None:
                summary.network_errors[outcome.error_reason] += 1

            if outcome.ok:
                summary.http_200 += 1
                summary.accepted += outcome.accepted
                summary.rejected += outcome.rejected
                summary.duplicate += outcome.duplicate
                summary.conflict_errors += outcome.conflict_errors
                summary.validation_errors += outcome.validation_errors
                consecutive_errors = 0
            else:
                consecutive_errors += 1
                if outcome.status in (429, 503):
                    throttles += 1

            reason = _evaluate_stop_condition(
                outcome=outcome,
                throttles=throttles,
                consecutive_errors=consecutive_errors,
                total_requests=summary.total_requests,
                error_count=summary.error_count,
                stop=stop,
            )
            if reason is not None and not stop_event.is_set():
                summary.stop_reason = f"stopped: {reason}"
                stop_event.set()

    interval = 1.0 / target_rps
    t0 = time.perf_counter()
    futures: list[Future[RequestOutcome]] = []

    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for idx in range(planned_batches):
                if stop_event.is_set():
                    break
                scheduled = t0 + idx * interval
                delay = scheduled - time.perf_counter()
                if delay > 0:
                    stop_event.wait(delay)
                    if stop_event.is_set():
                        break
                body = build_batch(idx, base_ts, batch_size=batch_size)
                with lock:
                    summary.readings_sent += batch_size
                fut = pool.submit(client.post_batch, body)
                fut.add_done_callback(record_outcome)
                futures.append(fut)

            for fut in futures:
                fut.result()
    finally:
        signal.signal(signal.SIGINT, prev_sigint)

    summary.elapsed_seconds = max(0.001, time.perf_counter() - t0)
    summary.ended_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="TST-10 (SC-4) ingestion load harness")
    parser.add_argument(
        "--api-url",
        default=None,
        help="HTTPS base invoke URL (or set API_URL env var; never logged or saved)",
    )
    parser.add_argument("--profile", default=None, help="AWS profile name")
    parser.add_argument(
        "--target-rps", type=float, default=34.0, help="HTTP requests/s (default: 34)"
    )
    parser.add_argument(
        "--batch-size", type=int, default=3, help="Readings per request (default: 3)"
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=30.0,
        help="Test duration in seconds (default: 30)",
    )
    parser.add_argument(
        "--workers", type=int, default=32, help="Concurrent HTTP workers (default: 32)"
    )
    parser.add_argument(
        "--timeout", type=float, default=5.0, help="Per-request HTTP timeout in seconds"
    )
    parser.add_argument(
        "--max-throttles",
        type=int,
        default=0,
        help="Stop after > N 429/503 responses (default: 0)",
    )
    parser.add_argument("--max-consecutive-errors", type=int, default=5)
    parser.add_argument("--max-error-rate", type=float, default=0.10)
    parser.add_argument("--max-duration", type=float, default=300.0)
    parser.add_argument(
        "--timestamp-offset-seconds",
        type=int,
        default=None,
        help="Seconds before now to start batch timestamps (default: planned_batches + 60)",
    )
    parser.add_argument("--skip-quota-check", action="store_true")
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional path to save the sanitized report (e.g. docs/evidence/TST-10-load-test.txt)",
    )
    args = parser.parse_args(argv)

    import os

    api_url = args.api_url or os.environ.get("API_URL")
    if not api_url:
        parser.error("Provide --api-url or set API_URL")

    stop = StopConditions(
        max_throttles=args.max_throttles,
        max_consecutive_errors=args.max_consecutive_errors,
        max_error_rate=args.max_error_rate,
        max_duration_seconds=args.max_duration,
    )

    try:
        summary = run_load_test(
            api_url=api_url,
            target_rps=args.target_rps,
            duration_seconds=args.duration,
            batch_size=args.batch_size,
            workers=args.workers,
            timeout_seconds=args.timeout,
            profile=args.profile,
            stop=stop,
            check_quota=not args.skip_quota_check,
            timestamp_offset_seconds=args.timestamp_offset_seconds,
        )
    except (ValueError, RuntimeError) as exc:
        print(f"Load test cannot start: {exc}", file=sys.stderr)
        return 2
    report = format_report(summary, stop)
    print(report)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(report + "\n", encoding="utf-8")
    return 0 if summary.sc4_met else 1


if __name__ == "__main__":
    raise SystemExit(main())
