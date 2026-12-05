"""Acceptance tests for SIM-04: `--pause-device`, one device stops, others continue.

Derived from docs/architecture.md section 8 (SIM-04) and section 2.5
(connection state: connected < 15 s, delayed 15-30 s, disconnected > 30 s).
The simulator runs in-process with a fake clock and a fake sender, so no AWS
call, no network access and no real waiting happens. Synthetic data only.
"""

import importlib.util
import json
import subprocess
import sys
import types
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SIMULATOR_PATH = REPO_ROOT / "simulator" / "simulator.py"
CONNECTION_STATE_PATH = REPO_ROOT / "src" / "api" / "connection_state.py"
DEVICES = ["DEV-P001-01", "DEV-P002-01", "DEV-P003-01"]
START = datetime(2026, 12, 5, 12, 0, 0, tzinfo=UTC)


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


connection_state = _load("sim04_connection_state", CONNECTION_STATE_PATH)


@pytest.fixture
def simulator():
    return _load("sim04_simulator", SIMULATOR_PATH)


@pytest.fixture
def run(simulator, monkeypatch):
    """Run main() with a fake clock and capture each batch as sent.

    Returns (batches, stderr_text, clock) where batches[i] is
    (send_time, batch) and clock() is the fake time after the run.
    """
    state = {"now": START}
    sent = []

    def fake_sleep(seconds):
        state["now"] += timedelta(seconds=seconds)

    def fake_send_batch(api_url, batch, batch_number, profile=None):
        sent.append((state["now"], json.loads(json.dumps(batch))))

    monkeypatch.setattr(simulator, "_now_utc", lambda: state["now"])
    monkeypatch.setattr(simulator.time, "sleep", fake_sleep)
    monkeypatch.setitem(sys.modules, "sender", types.SimpleNamespace(send_batch=fake_send_batch))

    def _run(*args, capsys):
        simulator.main(["--api-url", "https://example.invalid", *args])
        return sent, capsys.readouterr().err, state["now"]

    return _run


def _cli(*args):
    return subprocess.run(
        [sys.executable, str(SIMULATOR_PATH), "--interval", "0", *args],
        capture_output=True, text=True, timeout=60, check=False,
    )


def _devices(batch):
    return [row["device_id"] for row in batch["readings"]]


# --- stdout mode (no AWS) ----------------------------------------------------

@pytest.mark.parametrize("device", DEVICES)
def test_paused_device_is_absent_from_every_batch_and_others_continue(device):
    result = _cli("--iterations", "3", "--pause-device", device)
    assert result.returncode == 0, result.stderr
    batches = [json.loads(line) for line in result.stdout.splitlines()]
    assert len(batches) == 3
    for batch in batches:
        assert _devices(batch) == [d for d in DEVICES if d != device]


def test_pause_after_sends_full_batches_first():
    result = _cli("--iterations", "4", "--pause-device", "DEV-P002-01", "--pause-after", "2")
    assert result.returncode == 0, result.stderr
    batches = [json.loads(line) for line in result.stdout.splitlines()]
    assert [len(batch["readings"]) for batch in batches] == [3, 3, 2, 2]
    assert "DEV-P002-01" not in _devices(batches[2]) + _devices(batches[3])


def test_pause_note_goes_to_stderr_once_and_stdout_stays_json():
    result = _cli("--iterations", "4", "--pause-device", "DEV-P002-01", "--pause-after", "1")
    assert result.returncode == 0
    assert result.stderr.strip() == "DEV-P002-01 paused from batch 2; the other devices continue."
    for line in result.stdout.splitlines():
        json.loads(line)


def test_without_pause_every_batch_still_has_three_devices():
    result = _cli("--iterations", "2")
    assert result.returncode == 0
    assert result.stderr == ""
    for line in result.stdout.splitlines():
        assert _devices(json.loads(line)) == DEVICES


def test_pause_after_beyond_the_run_never_pauses():
    result = _cli("--iterations", "2", "--pause-device", "DEV-P001-01", "--pause-after", "5")
    assert result.returncode == 0
    assert result.stderr == ""
    assert [len(json.loads(line)["readings"]) for line in result.stdout.splitlines()] == [3, 3]


@pytest.mark.parametrize(
    "args",
    [
        ["--pause-device", "DEV-P004-01"],
        ["--pause-device", "P002"],
        ["--pause-device", "DEV-P002-01", "--pause-after", "-1"],
        ["--pause-device", "DEV-P002-01", "--pause-after", "two"],
        ["--pause-after", "2"],
        ["--pause-after", "0"],
    ],
    ids=["unknown-device", "patient-id-not-device", "negative", "not-a-number", "after-without-device", "zero-after-without-device"],
)
def test_invalid_pause_options_are_rejected_with_a_usage_error(args):
    result = _cli("--iterations", "1", *args)
    assert result.returncode == 2
    assert result.stdout == ""
    assert "usage:" in result.stderr
    assert "Traceback" not in result.stderr


# --- scenarios still work --------------------------------------------------------

def test_pausing_the_scenario_patient_does_not_crash():
    result = _cli("--scenario", "falling_oxygen", "--iterations", "3", "--pause-device", "DEV-P002-01")
    assert result.returncode == 0, result.stderr
    for line in result.stdout.splitlines():
        assert "DEV-P002-01" not in _devices(json.loads(line))


def test_scenario_still_drives_p002_when_another_device_is_paused():
    result = _cli("--scenario", "falling_oxygen", "--iterations", "10", "--pause-device", "DEV-P001-01")
    assert result.returncode == 0, result.stderr
    last = json.loads(result.stdout.splitlines()[-1])
    p002 = next(row for row in last["readings"] if row["patient_id"] == "P002")
    assert p002["spo2"] == 89
    assert _devices(last) == ["DEV-P002-01", "DEV-P003-01"]


# --- AWS mode: what reaches the sender ------------------------------------------

def test_api_mode_never_sends_the_paused_device(run, capsys):
    sent, err, _ = run("--iterations", "5", "--interval", "5",
                       "--pause-device", "DEV-P003-01", "--pause-after", "2", capsys=capsys)
    assert [_devices(batch) for _, batch in sent] == [DEVICES, DEVICES] + [DEVICES[:2]] * 3
    assert "DEV-P003-01 paused from batch 3" in err


def test_other_devices_keep_updating_after_the_pause(run, capsys):
    sent, _, _ = run("--iterations", "6", "--interval", "5",
                     "--pause-device", "DEV-P002-01", capsys=capsys)
    for device in ("DEV-P001-01", "DEV-P003-01"):
        rows = [row for _, batch in sent for row in batch["readings"] if row["device_id"] == device]
        assert len(rows) == 6
        assert len({row["reading_id"] for row in rows}) == 6
        times = [row["timestamp"] for row in rows]
        assert times == sorted(times) and len(set(times)) == 6


# --- acceptance: disconnected within the window, others stay connected -----------

def _state_at(sent, device, now):
    latest = max(row["timestamp"] for _, batch in sent for row in batch["readings"]
                 if row["device_id"] == device)
    return connection_state.derive_connection_state(latest, now)


def test_paused_patient_becomes_disconnected_while_the_others_stay_connected(run, capsys):
    """Pause P002 after 2 batches at the default 5 s interval, then check the
    connection state the API derives at each later send time."""
    sent, _, _ = run("--iterations", "12", "--interval", "5",
                     "--pause-device", "DEV-P002-01", "--pause-after", "2", capsys=capsys)
    last_p002 = START + timedelta(seconds=5)  # batch 2

    states = []
    for send_time, _ in sent[2:]:
        seen = [(t, b) for t, b in sent if t <= send_time]
        assert _state_at(seen, "DEV-P001-01", send_time) == "connected"
        assert _state_at(seen, "DEV-P003-01", send_time) == "connected"
        states.append(((send_time - last_p002).total_seconds(), _state_at(seen, "DEV-P002-01", send_time)))

    assert states[0] == (5.0, "connected")
    assert (15.0, "delayed") in states and (30.0, "delayed") in states
    assert (35.0, "disconnected") in states
    first_disconnected = next(age for age, state in states if state == "disconnected")
    assert first_disconnected == 35.0  # first send time past the 30 s window
    order = [state for _, state in states]
    assert order == sorted(order, key=["connected", "delayed", "disconnected"].index)
