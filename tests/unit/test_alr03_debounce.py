"""Debounce coverage using the existing single-reading evaluator."""

from decimal import Decimal
from pathlib import Path

import pytest


@pytest.fixture
def debounce(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "src"))
    from ingest import debounce

    monkeypatch.setattr(debounce.config, "DEBOUNCE_ABNORMAL_READINGS", 2)
    monkeypatch.setattr(debounce.config, "DEBOUNCE_NORMAL_READINGS", 3)
    return debounce


def _reading(**vitals):
    return {
        "heart_rate": 78,
        "spo2": 97,
        "temperature_c": Decimal("36.5"),
        "systolic_bp": 125,
        "diastolic_bp": 82,
        **vitals,
    }


def _advance_series(debounce, readings):
    patient = {}
    preceding = []
    for reading in readings:
        result = debounce.advance_debounce(patient, reading, preceding)
        patient = result.patient_updates
        preceding.insert(0, reading)
        yield result


def test_same_rule_qualifies_on_second_reading_at_current_severity(debounce):
    warning = _reading(spo2=debounce.config.SPO2_WARNING_AT_OR_BELOW)
    critical = _reading(spo2=debounce.config.SPO2_CRITICAL_AT_OR_BELOW)
    first, second = _advance_series(debounce, [warning, critical])

    assert first.eligible_rules == []
    assert second.eligible_rules == [{"rule": "low_spo2", "severity": "critical"}]
    assert second.patient_updates == {"consecutive_abnormal": 2, "consecutive_normal": 0}
    assert all(isinstance(value, Decimal) for value in second.patient_updates.values())
    assert not second.ready_to_resolve


def test_alternating_rules_do_not_share_a_streak(debounce):
    low_spo2 = _reading(spo2=debounce.config.SPO2_WARNING_AT_OR_BELOW)
    high_heart_rate = _reading(heart_rate=debounce.config.HEART_RATE_WARNING_AT_OR_ABOVE)
    _, switched, repeated = _advance_series(debounce, [low_spo2, high_heart_rate, high_heart_rate])

    assert switched.patient_updates["consecutive_abnormal"] == 2
    assert switched.eligible_rules == []
    assert repeated.eligible_rules == [{"rule": "high_heart_rate", "severity": "warning"}]


def test_combination_can_continue_when_constituent_rules_change(debounce):
    config = debounce.config
    low_spo2 = {"spo2": config.SPO2_WARNING_AT_OR_BELOW}
    first = _reading(**low_spo2, heart_rate=config.HEART_RATE_WARNING_AT_OR_ABOVE)
    second = _reading(**low_spo2, temperature_c=config.TEMPERATURE_C_WARNING_AT_OR_ABOVE)

    _, result = _advance_series(debounce, [first, second])
    assert result.eligible_rules == [
        {"rule": "low_spo2", "severity": "warning"},
        {"rule": "combination", "severity": "warning"},
    ]


def test_recovery_needs_three_uninterrupted_normal_readings(debounce):
    normal = _reading()
    abnormal = _reading(spo2=debounce.config.SPO2_WARNING_AT_OR_BELOW)
    results = list(_advance_series(debounce, [normal, normal, abnormal, normal, normal, normal, normal]))

    assert [result.patient_updates["consecutive_normal"] for result in results] == [1, 2, 0, 1, 2, 3, 4]
    assert [result.ready_to_resolve for result in results] == [False, False, False, False, False, True, True]
    assert results[3].patient_updates["consecutive_abnormal"] == 0


def test_normal_reading_restarts_abnormal_streak(debounce):
    abnormal = _reading(spo2=debounce.config.SPO2_WARNING_AT_OR_BELOW)
    first, interrupted, third, fourth = _advance_series(debounce, [abnormal, _reading(), abnormal, abnormal])

    assert [result.patient_updates["consecutive_abnormal"] for result in (first, interrupted, third, fourth)] == [1, 0, 1, 2]
    assert third.eligible_rules == []
    assert fourth.eligible_rules == [{"rule": "low_spo2", "severity": "warning"}]


def test_counters_without_enough_rule_history_cannot_qualify(debounce):
    patient = {"consecutive_abnormal": Decimal(4), "consecutive_normal": Decimal(0)}
    abnormal = _reading(spo2=debounce.config.SPO2_WARNING_AT_OR_BELOW)
    result = debounce.advance_debounce(patient, abnormal, [])

    assert result.eligible_rules == []
    assert result.patient_updates["consecutive_abnormal"] == 5
    assert patient["consecutive_abnormal"] == 4


@pytest.mark.parametrize("abnormal_limit,normal_limit", [(1, 1), (3, 2)])
def test_uses_configured_limits(debounce, monkeypatch, abnormal_limit, normal_limit):
    monkeypatch.setattr(debounce.config, "DEBOUNCE_ABNORMAL_READINGS", abnormal_limit)
    monkeypatch.setattr(debounce.config, "DEBOUNCE_NORMAL_READINGS", normal_limit)
    abnormal = _reading(spo2=debounce.config.SPO2_WARNING_AT_OR_BELOW)
    results = list(_advance_series(debounce, [abnormal] * abnormal_limit + [_reading()] * normal_limit))

    assert all(not result.eligible_rules for result in results[:abnormal_limit - 1])
    assert results[abnormal_limit - 1].eligible_rules == [{"rule": "low_spo2", "severity": "warning"}]
    assert all(not result.ready_to_resolve for result in results[:-1])
    assert results[-1].ready_to_resolve
