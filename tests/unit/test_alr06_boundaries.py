"""Boundary coverage for the project's synthetic alert rules."""

from decimal import Decimal
from pathlib import Path

import pytest


@pytest.fixture
def alert_modules(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "src"))
    from ingest import alerts, config, debounce

    return alerts, config, debounce


def _reading(**vitals):
    return {
        "heart_rate": 78,
        "spo2": 97,
        "temperature_c": Decimal("36.5"),
        "systolic_bp": 125,
        "diastolic_bp": 82,
        **vitals,
    }


@pytest.mark.parametrize(
    "offset,position",
    [
        pytest.param(-1, 0, id="below"),
        pytest.param(0, 1, id="at"),
        pytest.param(1, 2, id="above"),
    ],
)
@pytest.mark.parametrize(
    "field,setting,rule,step,expected_severities",
    [
        pytest.param(
            "spo2", "SPO2_WARNING_AT_OR_BELOW", "low_spo2", 1,
            ("warning", "warning", None), id="spo2-warning",
        ),
        pytest.param(
            "spo2", "SPO2_CRITICAL_AT_OR_BELOW", "low_spo2", 1,
            ("critical", "critical", "warning"), id="spo2-critical",
        ),
        pytest.param(
            "heart_rate", "HEART_RATE_WARNING_AT_OR_ABOVE", "high_heart_rate", 1,
            (None, "warning", "warning"), id="heart-rate-warning",
        ),
        pytest.param(
            "heart_rate", "HEART_RATE_CRITICAL_AT_OR_ABOVE", "high_heart_rate", 1,
            ("warning", "critical", "critical"), id="heart-rate-critical",
        ),
        pytest.param(
            "temperature_c", "TEMPERATURE_C_WARNING_AT_OR_ABOVE", "fever",
            Decimal("0.1"), (None, "warning", "warning"), id="temperature-warning",
        ),
        pytest.param(
            "temperature_c", "TEMPERATURE_C_CRITICAL_AT_OR_ABOVE", "fever",
            Decimal("0.1"), ("warning", "critical", "critical"),
            id="temperature-critical",
        ),
        pytest.param(
            "systolic_bp", "SYSTOLIC_BP_WARNING_AT_OR_ABOVE", "abnormal_bp", 1,
            (None, "warning", "warning"), id="systolic-warning",
        ),
        pytest.param(
            "systolic_bp", "SYSTOLIC_BP_CRITICAL_AT_OR_ABOVE", "abnormal_bp", 1,
            ("warning", "critical", "critical"), id="systolic-critical",
        ),
        pytest.param(
            "diastolic_bp", "DIASTOLIC_BP_WARNING_AT_OR_ABOVE", "abnormal_bp", 1,
            (None, "warning", "warning"), id="diastolic-warning",
        ),
        pytest.param(
            "diastolic_bp", "DIASTOLIC_BP_CRITICAL_AT_OR_ABOVE", "abnormal_bp", 1,
            ("warning", "critical", "critical"), id="diastolic-critical",
        ),
    ],
)
def test_vital_threshold(
    alert_modules, field, setting, rule, step, expected_severities, offset, position
):
    alerts, config, _ = alert_modules
    reading = _reading(**{field: getattr(config, setting) + step * offset})
    severity = expected_severities[position]
    expected = [] if severity is None else [{"rule": rule, "severity": severity}]

    assert alerts.evaluate_reading(reading) == expected


@pytest.mark.parametrize(
    "offset,should_trigger",
    [
        pytest.param(-1, False, id="below"),
        pytest.param(0, True, id="at"),
        pytest.param(1, True, id="above"),
    ],
)
def test_combination_threshold(alert_modules, offset, should_trigger):
    alerts, config, _ = alert_modules
    qualifying_vitals = [
        ("spo2", config.SPO2_WARNING_AT_OR_BELOW),
        ("heart_rate", config.HEART_RATE_WARNING_AT_OR_ABOVE),
        ("temperature_c", config.TEMPERATURE_C_WARNING_AT_OR_ABOVE),
        ("systolic_bp", config.SYSTOLIC_BP_WARNING_AT_OR_ABOVE),
    ]
    count = config.COMBINATION_MIN_WARNING_RULES + offset
    results = alerts.evaluate_reading(_reading(**dict(qualifying_vitals[:count])))
    combined = [result for result in results if result["rule"] == "combination"]
    expected = [{"rule": "combination", "severity": "warning"}] if should_trigger else []

    assert len(results) - len(combined) == count
    assert combined == expected


@pytest.mark.parametrize(
    "offset,qualifies",
    [
        pytest.param(-1, False, id="below"),
        pytest.param(0, True, id="at"),
        pytest.param(1, True, id="above"),
    ],
)
def test_abnormal_debounce_threshold(alert_modules, offset, qualifies):
    _, config, debounce = alert_modules
    count = config.DEBOUNCE_ABNORMAL_READINGS + offset
    reading = _reading(spo2=config.SPO2_WARNING_AT_OR_BELOW)
    result = debounce.advance_debounce(
        {"consecutive_abnormal": Decimal(count - 1)},
        reading,
        [reading] * min(count - 1, config.DEBOUNCE_ABNORMAL_READINGS - 1),
    )
    expected = [{"rule": "low_spo2", "severity": "warning"}] if qualifies else []

    assert result.patient_updates["consecutive_abnormal"] == Decimal(count)
    assert result.eligible_rules == expected


@pytest.mark.parametrize(
    "offset,ready_to_resolve",
    [
        pytest.param(-1, False, id="below"),
        pytest.param(0, True, id="at"),
        pytest.param(1, True, id="above"),
    ],
)
def test_normal_debounce_threshold(alert_modules, offset, ready_to_resolve):
    _, config, debounce = alert_modules
    count = config.DEBOUNCE_NORMAL_READINGS + offset
    result = debounce.advance_debounce(
        {"consecutive_normal": Decimal(count - 1)}, _reading(), []
    )

    assert result.patient_updates["consecutive_normal"] == Decimal(count)
    assert result.ready_to_resolve is ready_to_resolve
