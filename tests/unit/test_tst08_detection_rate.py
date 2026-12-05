"""Checks for TST-08: the SC-2 detection-rate measurement.

The measurement itself is scripts/measure_detection_rate.py (the deterministic
SIM-02 scenarios, recorded in docs/evidence/TST-08-detection-rate.txt). These tests
run a small version of it so CI catches a change that breaks detection, and
they pin the behaviours the evidence reports. moto only; no AWS calls.
"""

import importlib.util
import sys
from pathlib import Path

import pytest
from moto import mock_aws

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "measure_detection_rate.py"


@pytest.fixture
def measure(monkeypatch):
    for name in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    for name in ("ingest", "ingest.alert_store", "ingest.alerts", "ingest.config",
                 "ingest.debounce", "ingest.validation"):
        sys.modules.pop(name, None)
    spec = importlib.util.spec_from_file_location("tst08_measure", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with mock_aws():
        yield module


def test_every_injected_emergency_is_detected_at_the_demo_run_length(measure):
    results = measure.run_set(runs=1, iterations=10)
    injected, detected, rate, false_positives = measure.summarise(results)
    assert injected == 3
    assert detected == 3
    assert rate >= measure.TARGET
    assert false_positives == 0


def test_normal_runs_raise_no_alert(measure):
    results = measure.run_set(runs=1, iterations=10, scenarios=["normal"])
    assert results["normal"]["false_positives"] == 0
    assert results["normal"]["readings_to_alert"] == []


def test_measurement_calls_the_production_ingestion_handler(measure, monkeypatch):
    simulator = measure._load_simulator()
    batches, _ = measure.simulate(simulator, "normal", 1, seed=0)
    _, _, alerts = measure._create_tables("tst08-handler-entry")
    actual = measure.handler.lambda_handler
    calls = []

    def traced(event, context):
        calls.append(event)
        return actual(event, context)

    monkeypatch.setattr(measure.handler, "lambda_handler", traced)
    assert measure.detect(batches, alerts) == []
    assert len(calls) == 1


@pytest.mark.parametrize("scenario,rule", [
    ("falling_oxygen", "low_spo2"),
    ("high_heart_rate", "high_heart_rate"),
    ("fever", "fever"),
])
def test_each_scenario_raises_exactly_one_alert_for_p002(measure, scenario, rule):
    simulator = measure._load_simulator()
    batches, now = measure.simulate(simulator, scenario, 10, seed=7)
    _, _, table = measure._create_tables(f"tst08-one-{scenario}")
    created = measure.detect(batches, table)
    assert [(item["patient_id"], item["rule"]) for item, _ in created] == [("P002", rule)]
    assert table.scan()["Count"] == 1


def test_alert_needs_two_consecutive_qualifying_readings(measure):
    # With 2 iterations the scenario value qualifies only on the last reading,
    # so debounce (N=2) never fires. The evidence reports this limit.
    results = measure.run_set(runs=1, iterations=2, scenarios=list(measure.EXPECTED))
    assert all(stats["detected"] == 0 for stats in results.values())
    results = measure.run_set(runs=1, iterations=3, scenarios=list(measure.EXPECTED))
    assert all(stats["detected"] == 1 for stats in results.values())


def test_the_episode_alert_keeps_its_first_severity(measure):
    # The critical value arrives on the last iteration, after the warning
    # alert is already active, so suppression keeps one warning row.
    results = measure.run_set(runs=1, iterations=10, scenarios=list(measure.EXPECTED))
    for stats in results.values():
        assert stats["severities"] == {"warning": 1}


def test_same_seeds_give_the_same_result(measure):
    first = measure.run_set(runs=1, iterations=10, seed_start=40)
    second = measure.run_set(runs=1, iterations=10, seed_start=40)
    assert first == second


def test_command_line_report_and_exit_code(measure, capsys):
    assert measure.main(["--runs", "1", "--iterations", "10"]) == 0
    out = capsys.readouterr().out
    assert "detection rate: 100.0%" in out
    assert "SC-2 target >= 95%: MET" in out
    assert "False-positive alert rows (all scenarios, including normal): 0" in out


def test_command_line_reports_not_met_with_a_nonzero_exit(measure, capsys):
    assert measure.main(["--runs", "1", "--iterations", "2"]) == 1
    assert "SC-2 target >= 95%: NOT MET" in capsys.readouterr().out


def test_false_positive_alert_fails_the_measurement(measure, monkeypatch):
    results = {
        scenario: {"runs": 1, "detected": int(scenario != "normal"),
                   "false_positives": int(scenario == "normal"),
                   "readings_to_alert": [], "severities": {}}
        for scenario in measure.SCENARIOS
    }
    monkeypatch.setattr(measure, "run_set", lambda *args, **kwargs: results)
    assert measure.main(["--runs", "1"]) == 1


def test_invalid_arguments_are_usage_errors(measure):
    with pytest.raises(SystemExit) as error:
        measure.main(["--runs", "0"])
    assert error.value.code == 2


def test_script_never_targets_a_real_account():
    text = SCRIPT.read_text(encoding="utf-8")
    assert "mock_aws" in text
    assert "endpoint_url" not in text
    assert "profile_name" not in text
