"""Unit tests for ALR-02: rule evaluation for SpO2, heart rate, fever, BP and
combinations.

Derived from docs/architecture.md section 2.4, docs/table-design.md (the five
rule identifiers) and docs/data-dictionary.md. Test values are computed from
``ingest.config`` rather than copied from it, so tuning a threshold in ALR-01's
single file does not also require editing this file. All thresholds are
educational project settings, not clinical guidance.
"""
import ast
import copy
import importlib
import json
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_PATH = REPO_ROOT / "src"
ALERTS_PATH = SRC_PATH / "ingest" / "alerts.py"
MODULES = ("ingest.alerts", "ingest.validation", "ingest.config", "ingest")

TENTH = Decimal("0.1")


@pytest.fixture
def modules(monkeypatch):
    monkeypatch.syspath_prepend(str(SRC_PATH))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    for name in MODULES:
        sys.modules.pop(name, None)
    alerts = importlib.import_module("ingest.alerts")
    yield alerts, importlib.import_module("ingest.config")
    for name in MODULES:
        sys.modules.pop(name, None)


@pytest.fixture
def alerts(modules):
    return modules[0]


@pytest.fixture
def config(modules):
    return modules[1]


def normal_reading(**changes):
    reading = {
        "reading_id": "r-" + "0" * 32,
        "patient_id": "P001",
        "device_id": "DEV-P001-01",
        "timestamp": "2026-12-03T12:00:00Z",
        "heart_rate": 75,
        "spo2": 98,
        "temperature_c": Decimal("36.8"),
        "systolic_bp": 120,
        "diastolic_bp": 80,
    }
    reading.update(changes)
    return reading


def rules_of(results):
    return [result["rule"] for result in results]


def as_map(results):
    return {result["rule"]: result["severity"] for result in results}


# --- Contract shape ----------------------------------------------------------

def test_rule_identifiers_match_the_documented_five(alerts):
    assert alerts.RULES == (
        "low_spo2", "high_heart_rate", "fever", "abnormal_bp", "combination",
    )
    table_design = (REPO_ROOT / "docs" / "table-design.md").read_text(encoding="utf-8")
    for rule in alerts.RULES:
        assert f"- `{rule}`" in table_design


def test_severity_values_match_the_documented_two(alerts):
    assert (alerts.WARNING, alerts.CRITICAL) == ("warning", "critical")


def test_normal_baseline_is_below_every_threshold(alerts, config):
    reading = normal_reading()
    assert reading["spo2"] > config.SPO2_WARNING_AT_OR_BELOW
    assert reading["heart_rate"] < config.HEART_RATE_WARNING_AT_OR_ABOVE
    assert reading["temperature_c"] < config.TEMPERATURE_C_WARNING_AT_OR_ABOVE
    assert reading["systolic_bp"] < config.SYSTOLIC_BP_WARNING_AT_OR_ABOVE
    assert reading["diastolic_bp"] < config.DIASTOLIC_BP_WARNING_AT_OR_ABOVE
    assert alerts.evaluate_reading(reading) == []


def test_each_result_has_exactly_rule_and_severity(alerts, config):
    reading = normal_reading(spo2=config.SPO2_CRITICAL_AT_OR_BELOW,
                             heart_rate=config.HEART_RATE_WARNING_AT_OR_ABOVE)
    results = alerts.evaluate_reading(reading)
    assert results
    for result in results:
        assert set(result) == {"rule", "severity"}
        assert result["rule"] in alerts.RULES
        assert result["severity"] in (alerts.WARNING, alerts.CRITICAL)


def test_evaluation_does_not_modify_the_reading(alerts, config):
    reading = normal_reading(spo2=config.SPO2_CRITICAL_AT_OR_BELOW)
    before = copy.deepcopy(reading)
    alerts.evaluate_reading(reading)
    assert reading == before


# --- low_spo2: lower is worse ------------------------------------------------

def spo2_cases(config):
    warning = config.SPO2_WARNING_AT_OR_BELOW
    critical = config.SPO2_CRITICAL_AT_OR_BELOW
    return [
        (warning + 1, None),
        (warning, "warning"),
        (critical + 1, "warning"),
        (critical, "critical"),
        (critical - 1, "critical"),
    ]


@pytest.mark.parametrize("position", range(5))
def test_low_spo2_severity_by_position(alerts, config, position):
    value, expected = spo2_cases(config)[position]
    results = as_map(alerts.evaluate_reading(normal_reading(spo2=value)))
    assert results.get("low_spo2") == expected
    assert set(results) <= {"low_spo2"}


# --- high_heart_rate: higher is worse ----------------------------------------

def heart_rate_cases(config):
    warning = config.HEART_RATE_WARNING_AT_OR_ABOVE
    critical = config.HEART_RATE_CRITICAL_AT_OR_ABOVE
    return [
        (warning - 1, None),
        (warning, "warning"),
        (critical - 1, "warning"),
        (critical, "critical"),
        (critical + 1, "critical"),
    ]


@pytest.mark.parametrize("position", range(5))
def test_high_heart_rate_severity_by_position(alerts, config, position):
    value, expected = heart_rate_cases(config)[position]
    results = as_map(alerts.evaluate_reading(normal_reading(heart_rate=value)))
    assert results.get("high_heart_rate") == expected
    assert set(results) <= {"high_heart_rate"}


# --- fever: one decimal place, compared exactly ------------------------------

def fever_cases(config):
    warning = config.TEMPERATURE_C_WARNING_AT_OR_ABOVE
    critical = config.TEMPERATURE_C_CRITICAL_AT_OR_ABOVE
    return [
        (warning - TENTH, None),
        (warning, "warning"),
        (critical - TENTH, "warning"),
        (critical, "critical"),
        (critical + TENTH, "critical"),
    ]


@pytest.mark.parametrize("position", range(5))
def test_fever_severity_by_position(alerts, config, position):
    value, expected = fever_cases(config)[position]
    results = as_map(alerts.evaluate_reading(normal_reading(temperature_c=value)))
    assert results.get("fever") == expected
    assert set(results) <= {"fever"}


@pytest.mark.parametrize("position", range(5))
def test_fever_gives_the_same_answer_for_a_float(alerts, config, position):
    value, expected = fever_cases(config)[position]
    results = as_map(alerts.evaluate_reading(normal_reading(temperature_c=float(value))))
    assert results.get("fever") == expected


def test_float_temperature_meets_a_threshold_not_exactly_representable(alerts, config, monkeypatch):
    # float 38.3 is stored as 38.2999...; it must still meet a 38.3 threshold.
    monkeypatch.setattr(config, "TEMPERATURE_C_WARNING_AT_OR_ABOVE", Decimal("38.3"))
    reading = normal_reading(temperature_c=38.3)
    assert as_map(alerts.evaluate_reading(reading)) == {"fever": "warning"}


# --- abnormal_bp: systolic OR diastolic --------------------------------------

def bp_cases(config):
    sys_w = config.SYSTOLIC_BP_WARNING_AT_OR_ABOVE
    sys_c = config.SYSTOLIC_BP_CRITICAL_AT_OR_ABOVE
    dia_w = config.DIASTOLIC_BP_WARNING_AT_OR_ABOVE
    dia_c = config.DIASTOLIC_BP_CRITICAL_AT_OR_ABOVE
    low_dia = 70  # below every diastolic threshold and below every systolic value used
    return [
        # systolic alone (diastolic normal)
        ("systolic below warning", sys_w - 1, low_dia, None),
        ("systolic at warning", sys_w, low_dia, "warning"),
        ("systolic below critical", sys_c - 1, low_dia, "warning"),
        ("systolic at critical", sys_c, low_dia, "critical"),
        ("systolic above critical", sys_c + 1, low_dia, "critical"),
        # diastolic alone (systolic below its warning threshold where possible)
        ("diastolic below warning", sys_w - 1, dia_w - 1, None),
        ("diastolic at warning", sys_w - 1, dia_w, "warning"),
        ("diastolic below critical", sys_w - 1, dia_c - 1, "warning"),
        ("diastolic at critical", sys_w - 1, dia_c, "critical"),
        ("diastolic above critical", sys_w - 1, dia_c + 1, "critical"),
        # mixed: the worse side decides
        ("systolic warning, diastolic critical", sys_w, dia_c, "critical"),
        ("systolic critical, diastolic warning", sys_c, dia_w, "critical"),
        ("both at warning", sys_w, dia_w, "warning"),
    ]


@pytest.mark.parametrize("position", range(13))
def test_abnormal_bp_severity_by_case(alerts, config, position):
    name, systolic, diastolic, expected = bp_cases(config)[position]
    assert diastolic < systolic, name  # a validated reading always has this
    reading = normal_reading(systolic_bp=systolic, diastolic_bp=diastolic)
    results = as_map(alerts.evaluate_reading(reading))
    assert results.get("abnormal_bp") == expected, name
    assert set(results) <= {"abnormal_bp"}, name


def test_abnormal_bp_is_one_rule_even_when_both_sides_qualify(alerts, config):
    reading = normal_reading(systolic_bp=config.SYSTOLIC_BP_CRITICAL_AT_OR_ABOVE,
                             diastolic_bp=config.DIASTOLIC_BP_CRITICAL_AT_OR_ABOVE)
    assert rules_of(alerts.evaluate_reading(reading)) == ["abnormal_bp"]


# --- combination -------------------------------------------------------------

def warning_changes(config):
    return {
        "low_spo2": {"spo2": config.SPO2_WARNING_AT_OR_BELOW},
        "high_heart_rate": {"heart_rate": config.HEART_RATE_WARNING_AT_OR_ABOVE},
        "fever": {"temperature_c": config.TEMPERATURE_C_WARNING_AT_OR_ABOVE},
        "abnormal_bp": {"systolic_bp": config.SYSTOLIC_BP_WARNING_AT_OR_ABOVE},
    }


def critical_changes(config):
    return {
        "low_spo2": {"spo2": config.SPO2_CRITICAL_AT_OR_BELOW},
        "high_heart_rate": {"heart_rate": config.HEART_RATE_CRITICAL_AT_OR_ABOVE},
        "fever": {"temperature_c": config.TEMPERATURE_C_CRITICAL_AT_OR_ABOVE},
        "abnormal_bp": {"systolic_bp": config.SYSTOLIC_BP_CRITICAL_AT_OR_ABOVE},
    }


VITAL_PAIRS = [
    ("low_spo2", "high_heart_rate"),
    ("low_spo2", "fever"),
    ("low_spo2", "abnormal_bp"),
    ("high_heart_rate", "fever"),
    ("high_heart_rate", "abnormal_bp"),
    ("fever", "abnormal_bp"),
]


@pytest.mark.parametrize("rule", ["low_spo2", "high_heart_rate", "fever", "abnormal_bp"])
def test_one_warning_rule_alone_is_not_a_combination(alerts, config, rule):
    results = alerts.evaluate_reading(normal_reading(**warning_changes(config)[rule]))
    assert rules_of(results) == [rule]


@pytest.mark.parametrize("pair", VITAL_PAIRS, ids=lambda pair: "+".join(pair))
def test_every_pair_of_warning_rules_adds_combination(alerts, config, pair):
    changes = {}
    for rule in pair:
        changes.update(warning_changes(config)[rule])
    results = alerts.evaluate_reading(normal_reading(**changes))
    assert as_map(results) == {pair[0]: "warning", pair[1]: "warning", "combination": "warning"}


def test_all_four_rules_add_one_combination(alerts, config):
    changes = {}
    for rule_changes in warning_changes(config).values():
        changes.update(rule_changes)
    results = alerts.evaluate_reading(normal_reading(**changes))
    assert rules_of(results) == list(alerts.RULES)
    assert rules_of(results).count("combination") == 1


def test_a_critical_rule_counts_toward_combination(alerts, config):
    changes = dict(critical_changes(config)["low_spo2"])
    changes.update(warning_changes(config)["fever"])
    results = alerts.evaluate_reading(normal_reading(**changes))
    assert as_map(results) == {"low_spo2": "critical", "fever": "warning", "combination": "warning"}


def test_combination_is_warning_even_when_every_rule_is_critical(alerts, config):
    changes = {}
    for rule_changes in critical_changes(config).values():
        changes.update(rule_changes)
    results = as_map(alerts.evaluate_reading(normal_reading(**changes)))
    assert results["combination"] == "warning"
    for rule in ("low_spo2", "high_heart_rate", "fever", "abnormal_bp"):
        assert results[rule] == "critical"


def test_results_follow_the_documented_rule_order(alerts, config):
    changes = dict(warning_changes(config)["abnormal_bp"])
    changes.update(warning_changes(config)["low_spo2"])
    results = alerts.evaluate_reading(normal_reading(**changes))
    assert rules_of(results) == ["low_spo2", "abnormal_bp", "combination"]


# --- one-file tuning (ALR-01) ------------------------------------------------

def test_thresholds_are_read_from_config_at_call_time(alerts, config, monkeypatch):
    reading = normal_reading(spo2=95)
    assert alerts.evaluate_reading(reading) == []
    monkeypatch.setattr(config, "SPO2_WARNING_AT_OR_BELOW", 95)
    assert as_map(alerts.evaluate_reading(reading)) == {"low_spo2": "warning"}


def test_combination_minimum_is_read_from_config(alerts, config, monkeypatch):
    reading = normal_reading(**warning_changes(config)["fever"])
    monkeypatch.setattr(config, "COMBINATION_MIN_WARNING_RULES", 1)
    assert rules_of(alerts.evaluate_reading(reading)) == ["fever", "combination"]


def test_alerts_module_has_no_threshold_literals():
    """Changing a threshold must mean editing config.py only (ALR-01)."""
    tree = ast.parse(ALERTS_PATH.read_text(encoding="utf-8"))
    numbers = [
        node.value for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, (int, float))
        and not isinstance(node.value, bool)
    ]
    assert numbers == []
    decimal_strings = [
        node.args[0].value for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and getattr(node.func, "id", None) == "Decimal"
        and node.args and isinstance(node.args[0], ast.Constant)
    ]
    assert decimal_strings == []


# --- end to end with the real validator --------------------------------------

def test_readings_that_passed_validation_evaluate_as_expected(modules, config):
    alerts, _ = modules
    validation = importlib.import_module("ingest.validation")
    now = datetime(2026, 12, 3, 12, 0, 5, tzinfo=timezone.utc)
    critical_spo2 = normal_reading(patient_id="P002", device_id="DEV-P002-01",
                                   reading_id="r-" + "1" * 32,
                                   spo2=config.SPO2_CRITICAL_AT_OR_BELOW)
    fever_and_hr = normal_reading(patient_id="P003", device_id="DEV-P003-01",
                                  reading_id="r-" + "2" * 32,
                                  heart_rate=config.HEART_RATE_WARNING_AT_OR_ABOVE,
                                  temperature_c=config.TEMPERATURE_C_WARNING_AT_OR_ABOVE)
    batch = [normal_reading(), critical_spo2, fever_and_hr]
    body = json.dumps({"readings": batch}, default=str)
    # temperature_c must be a JSON number, not a string.
    for reading in batch:
        body = body.replace(f'"{reading["temperature_c"]}"', str(reading["temperature_c"]))

    valid, errors = validation.validate_batch(body, now=now)
    assert errors == []
    assert [alerts.evaluate_reading(reading) for reading in valid] == [
        [],
        [{"rule": "low_spo2", "severity": "critical"}],
        [
            {"rule": "high_heart_rate", "severity": "warning"},
            {"rule": "fever", "severity": "warning"},
            {"rule": "combination", "severity": "warning"},
        ],
    ]
