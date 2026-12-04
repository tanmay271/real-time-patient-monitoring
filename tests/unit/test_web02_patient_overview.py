"""Acceptance tests for WEB-02: patient overview polling GET /patients every 3 s.

The data, polling and view-model modules are executed with plain Node (no npm
packages, no network). The JSX wiring is checked statically; the production
build is exercised by the frontend job in CI.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC = REPO_ROOT / "frontend" / "src"
PATIENTS_JS = SRC / "api" / "patients.js"
POLLING_JS = SRC / "api" / "polling.js"
OVERVIEW_JS = SRC / "pages" / "overview.js"
OVERVIEW_JSX = SRC / "pages" / "PatientOverview.jsx"
CARD_JSX = SRC / "components" / "PatientCard.jsx"
APP_JSX = SRC / "App.jsx"

MISSING = "—"
IDS = ["P001", "P002", "P003"]


def read(path):
    return path.read_text(encoding="utf-8")


def run_node(module_path, body):
    """Import a module as `m`, run `body`, and return what it passes to done()."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not on PATH")
    assert module_path.is_file(), module_path
    script = (
        f"const m = await import({json.dumps(module_path.as_uri())});\n"
        "const done = (v) => process.stdout.write(JSON.stringify(v));\n"
        f"{body}\n"
    )
    result = subprocess.run(
        [node, "--input-type=module", "-"],
        input=script,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout, "the script finished without reporting a result"
    return json.loads(result.stdout)


def patient(patient_id, **overrides):
    item = {
        "patient_id": patient_id,
        "device_id": f"DEV-{patient_id}-01",
        "latest_reading_at": "2026-11-17T14:22:03Z",
        "heart_rate": 72,
        "spo2": 98,
        "temperature_c": 38.0,
        "systolic_bp": 118,
        "diastolic_bp": 76,
        "status": "normal",
        "connection_state": "connected",
    }
    item.update(overrides)
    return item


# --- GET /patients client ---


def test_fetch_requests_patients_without_caching():
    result = run_node(
        PATIENTS_JS,
        """
        const calls = [];
        const signal = new AbortController().signal;
        const body = await m.fetchPatients("https://api.example.test", {
          signal,
          fetchImpl: async (url, init) => {
            calls.push({
              url,
              method: init.method ?? "GET",
              cache: init.cache,
              sameSignal: init.signal === signal,
            });
            return { ok: true, status: 200, json: async () => [{ patient_id: "P001" }] };
          },
        });
        done({ calls, body, ids: m.PATIENT_IDS });
        """,
    )
    assert result["calls"] == [
        {
            "url": "https://api.example.test/patients",
            "method": "GET",
            "cache": "no-store",
            "sameSignal": True,
        }
    ]
    assert result["body"] == [{"patient_id": "P001"}]
    assert result["ids"] == IDS


@pytest.mark.parametrize(
    "response",
    [
        '{ ok: false, status: 500, json: async () => ({ error: { code: "INTERNAL_ERROR" } }) }',
        "{ ok: false, status: 401, json: async () => [] }",
        "{ ok: true, status: 200, json: async () => ({}) }",
        "{ ok: true, status: 200, json: async () => null }",
        '{ ok: true, status: 200, json: async () => { throw new SyntaxError("x"); } }',
    ],
)
def test_fetch_rejects_unusable_responses(response):
    result = run_node(
        PATIENTS_JS,
        f"""
        let rejected = false;
        try {{
          await m.fetchPatients("https://api.example.test", {{
            fetchImpl: async () => ({response}),
          }});
        }} catch {{
          rejected = true;
        }}
        done(rejected);
        """,
    )
    assert result is True


# --- Polling ---

# A manual clock: timers run only when advance() reaches them.
CLOCK = """
let time = 0;
let nextId = 1;
const timers = new Map();
const clock = {
  now: () => time,
  setTimer: (fn, ms) => {
    const id = nextId++;
    timers.set(id, { fn, at: time + ms });
    return id;
  },
  clearTimer: (id) => timers.delete(id),
};
const flush = () => new Promise((resolve) => setImmediate(resolve));
async function advance(ms) {
  const end = time + ms;
  await flush();
  for (;;) {
    const due = [...timers.entries()]
      .filter(([, t]) => t.at <= end)
      .sort((a, b) => a[1].at - b[1].at || a[0] - b[0])[0];
    if (!due) break;
    timers.delete(due[0]);
    time = due[1].at;
    due[1].fn();
    await flush();
  }
  time = end;
}
// A request that stays pending until resolved or aborted.
const requests = [];
const pendingLoad = (signal) =>
  new Promise((resolve, reject) => {
    requests.push({ at: time, signal, resolve, reject });
    signal.addEventListener("abort", () => reject(new Error("aborted")));
  });
"""


def run_polling(body):
    return run_node(POLLING_JS, CLOCK + body)


def test_interval_and_timeout_constants():
    result = run_node(POLLING_JS, "done([m.POLL_INTERVAL_MS, m.REQUEST_TIMEOUT_MS]);")
    assert result == [3000, 10000]


def test_polls_immediately_then_every_three_seconds_with_fresh_values():
    result = run_polling(
        """
        const starts = [];
        const seen = [];
        let n = 0;
        const stop = m.startPolling({
          ...clock,
          load: async () => { starts.push(time); return ++n; },
          onData: (value) => seen.push(value),
        });
        await advance(0);
        const first = [...starts];
        await advance(2999);
        const early = starts.length;
        await advance(1);
        await advance(6000);
        stop();
        done({ first, early, starts, seen });
        """
    )
    assert result["first"] == [0]
    assert result["early"] == 1
    assert result["starts"] == [0, 3000, 6000, 9000]
    assert result["seen"] == [1, 2, 3, 4]


def test_interval_is_measured_from_the_start_of_the_previous_request():
    result = run_polling(
        """
        const stop = m.startPolling({ ...clock, load: pendingLoad, onData: () => {} });
        await advance(1000);
        requests[0].resolve(1);
        await advance(2000);
        stop();
        done(requests.map((r) => r.at));
        """
    )
    assert result == [0, 3000]


def test_requests_never_overlap_and_a_slow_one_is_followed_at_once():
    result = run_polling(
        """
        const seen = [];
        const stop = m.startPolling({
          ...clock, load: pendingLoad, onData: (v) => seen.push(v),
        });
        await advance(7000);
        const whilePending = requests.length;
        requests[0].resolve("slow");
        await advance(0);
        const after = requests.map((r) => r.at);
        stop();
        done({ whilePending, after, seen });
        """
    )
    assert result == {"whilePending": 1, "after": [0, 7000], "seen": ["slow"]}


def test_a_failed_request_does_not_stop_polling():
    result = run_polling(
        """
        const seen = [];
        let n = 0;
        const stop = m.startPolling({
          ...clock,
          load: async () => {
            n += 1;
            if (n === 2) throw new Error("offline");
            return n;
          },
          onData: (v) => seen.push(v),
          onError: () => seen.push("failed"),
        });
        await advance(6000);
        stop();
        done(seen);
        """
    )
    assert result == [1, "failed", 3]


def test_a_timed_out_poll_reports_one_error_and_stopping_reports_none():
    result = run_polling(
        """
        const seen = [];
        const stop = m.startPolling({
          ...clock, load: pendingLoad, onData: (v) => seen.push(v),
          onError: () => seen.push("failed"),
        });
        await advance(10000);
        stop();
        await advance(0);
        done({ seen, calls: requests.length });
        """
    )
    assert result == {"seen": ["failed"], "calls": 2}


def test_a_throwing_consumer_does_not_stop_polling():
    result = run_polling(
        """
        let n = 0;
        const stop = m.startPolling({
          ...clock,
          load: async () => ++n,
          onData: () => { throw new Error("render"); },
        });
        await advance(6000);
        stop();
        done(n);
        """
    )
    assert result == 3


def test_a_hung_request_is_aborted_after_the_timeout_and_polling_recovers():
    result = run_polling(
        """
        const seen = [];
        const stop = m.startPolling({
          ...clock, load: pendingLoad, onData: (v) => seen.push(v),
        });
        await advance(9999);
        const before = requests[0].signal.aborted;
        await advance(1);
        const after = requests[0].signal.aborted;
        const starts = requests.map((r) => r.at);
        requests[1].resolve("back");
        await advance(0);
        const secondAborted = requests[1].signal.aborted;
        await advance(20000);
        stop();
        done({ before, after, starts, seen, secondAborted });
        """
    )
    assert result == {
        "before": False,
        "after": True,
        "starts": [0, 10000],
        "seen": ["back"],
        "secondAborted": False,
    }


def test_stop_aborts_the_request_and_leaves_nothing_scheduled():
    result = run_polling(
        """
        const seen = [];
        const stop = m.startPolling({
          ...clock, load: pendingLoad, onData: (v) => seen.push(v),
        });
        await advance(0);
        stop();
        requests[0].resolve("late");
        await advance(60000);
        done({
          aborted: requests[0].signal.aborted,
          calls: requests.length,
          timers: timers.size,
          seen,
        });
        """
    )
    assert result == {"aborted": True, "calls": 1, "timers": 0, "seen": []}


def test_stop_between_polls_cancels_the_next_one():
    result = run_polling(
        """
        let n = 0;
        const stop = m.startPolling({ ...clock, load: async () => ++n, onData: () => {} });
        await advance(1000);
        stop();
        await advance(60000);
        done({ calls: n, timers: timers.size });
        """
    )
    assert result == {"calls": 1, "timers": 0}


def test_default_timers_work():
    result = run_node(
        POLLING_JS,
        """
        let n = 0;
        await new Promise((resolve) => {
          const stop = m.startPolling({
            intervalMs: 10,
            load: async () => ++n,
            onData: (v) => { if (v === 3) { stop(); resolve(); } },
          });
        });
        done(n);
        """,
    )
    assert result == 3


# --- All three patients visible ---


def cards(value):
    return run_node(OVERVIEW_JS, f"done(m.toOverviewCards({json.dumps(value)}));")


@pytest.mark.parametrize("value", [None, []])
def test_three_patients_are_listed_before_any_data(value):
    result = cards(value)
    assert [card["patient_id"] for card in result] == IDS
    for card in result:
        assert card["device_id"] == MISSING
        assert card["status"] == MISSING
        assert [vital["value"] for vital in card["vitals"]] == [MISSING] * 5


def test_cards_show_every_vital_with_its_unit_in_patient_order():
    result = cards(
        [
            patient("P003", status="critical", spo2=88),
            patient("P001"),
            patient("P002", status="warning", temperature_c=37.2),
        ]
    )
    assert [card["patient_id"] for card in result] == IDS
    assert [card["status"] for card in result] == ["normal", "warning", "critical"]
    assert result[0]["device_id"] == "DEV-P001-01"
    assert [(v["field"], v["label"], v["value"]) for v in result[0]["vitals"]] == [
        ("heart_rate", "Heart rate", "72 bpm"),
        ("spo2", "SpO2", "98%"),
        ("temperature_c", "Temperature", "38.0 °C"),
        ("systolic_bp", "Systolic BP", "118 mmHg"),
        ("diastolic_bp", "Diastolic BP", "76 mmHg"),
    ]
    assert result[1]["vitals"][2]["value"] == "37.2 °C"
    assert result[2]["vitals"][1]["value"] == "88%"


def test_incomplete_patients_stay_visible_with_placeholders():
    result = cards(
        [
            patient("P001"),
            {"patient_id": "P002", "connection_state": "unknown"},
            patient(
                "P003",
                connection_state="unknown",
                device_id=None,
                status=None,
                heart_rate=None,
                spo2="98",
                temperature_c=None,
                systolic_bp=118.5,
            ),
        ]
    )
    assert [card["patient_id"] for card in result] == IDS
    assert result[0]["vitals"][0]["value"] == "72 bpm"
    assert result[1]["status"] == MISSING
    assert [v["value"] for v in result[1]["vitals"]] == [MISSING] * 5
    assert result[2]["device_id"] == MISSING
    assert [v["value"] for v in result[2]["vitals"]] == [MISSING] * 4 + ["76 mmHg"]


def test_unexpected_items_are_ignored():
    result = cards([None, 7, "P001", patient("P999"), patient("P002")])
    assert [card["patient_id"] for card in result] == IDS
    assert result[0]["status"] == MISSING
    assert result[1]["status"] == "normal"


def test_overview_uses_the_api_connection_state_and_utc_reading_time():
    result = cards([
        patient("P001", connection_state="connected"),
        patient("P002", connection_state="delayed"),
        patient("P003", connection_state="disconnected"),
    ])
    assert [card["connection_state"] for card in result] == [
        "Connected", "Delayed", "Disconnected",
    ]
    assert all(card["latest_reading_at"] == "2026-11-17T14:22:03Z" for card in result)


@pytest.mark.parametrize("timestamp", [
    None, "2026-02-30T14:22:03Z", "2026-11-17T14:22:03+01:00",
])
def test_invalid_device_state_or_reading_time_uses_the_missing_fallback(timestamp):
    result = cards([patient("P001", connection_state="unknown", latest_reading_at=timestamp)])
    assert result[0]["connection_state"] == MISSING
    assert result[0]["latest_reading_at"] is None


# --- Wiring ---


def test_app_renders_the_overview_when_the_base_url_is_configured():
    text = read(APP_JSX)
    assert "<PatientOverview" in text
    assert "getApiBaseUrl" in text
    assert "not configured" in text


def test_overview_page_polls_and_renders_a_card_per_patient():
    text = read(OVERVIEW_JSX)
    for name in ("startPolling", "fetchPatients", "toOverviewCards", "useEffect"):
        assert name in text
    assert "<PatientCard" in text
    assert re.search(r"\.map\(", text)


def test_card_shows_patient_status_and_vitals():
    text = read(CARD_JSX)
    for name in ("patient_id", "device_id", "status", "vitals"):
        assert name in text


def test_refresh_never_reloads_the_page():
    for path in (APP_JSX, OVERVIEW_JSX, CARD_JSX, PATIENTS_JS, POLLING_JS):
        text = read(path)
        assert "location.reload" not in text, path
        assert 'http-equiv="refresh"' not in text, path


def test_frontend_readme_describes_polling():
    text = read(REPO_ROOT / "frontend" / "README.md")
    assert "3 s" in text
    assert "API-07" in text
