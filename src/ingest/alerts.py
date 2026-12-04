"""Alert rule evaluation for one validated reading (ALR-02).

All thresholds come from ``ingest.config`` and are educational project
settings, not clinical guidance. This module only decides which rules a single
reading meets and at what severity. Debounce (ALR-03), alert creation with
duplicate-active suppression (ALR-04) and the lifecycle (ALR-05) build on it.
"""

from decimal import Decimal

from ingest import config

WARNING = "warning"
CRITICAL = "critical"

# Rule identifiers from docs/architecture.md section 2.4, in evaluation order.
LOW_SPO2 = "low_spo2"
HIGH_HEART_RATE = "high_heart_rate"
FEVER = "fever"
ABNORMAL_BP = "abnormal_bp"
COMBINATION = "combination"

VITAL_RULES = (LOW_SPO2, HIGH_HEART_RATE, FEVER, ABNORMAL_BP)
RULES = VITAL_RULES + (COMBINATION,)


def _low_spo2(reading):
    spo2 = reading["spo2"]
    if spo2 <= config.SPO2_CRITICAL_AT_OR_BELOW:
        return CRITICAL
    if spo2 <= config.SPO2_WARNING_AT_OR_BELOW:
        return WARNING
    return None


def _high_heart_rate(reading):
    heart_rate = reading["heart_rate"]
    if heart_rate >= config.HEART_RATE_CRITICAL_AT_OR_ABOVE:
        return CRITICAL
    if heart_rate >= config.HEART_RATE_WARNING_AT_OR_ABOVE:
        return WARNING
    return None


def _fever(reading):
    # str() first so a float such as 38.0 compares as Decimal("38.0") exactly.
    temperature = Decimal(str(reading["temperature_c"]))
    if temperature >= config.TEMPERATURE_C_CRITICAL_AT_OR_ABOVE:
        return CRITICAL
    if temperature >= config.TEMPERATURE_C_WARNING_AT_OR_ABOVE:
        return WARNING
    return None


def _abnormal_bp(reading):
    systolic = reading["systolic_bp"]
    diastolic = reading["diastolic_bp"]
    if (
        systolic >= config.SYSTOLIC_BP_CRITICAL_AT_OR_ABOVE
        or diastolic >= config.DIASTOLIC_BP_CRITICAL_AT_OR_ABOVE
    ):
        return CRITICAL
    if (
        systolic >= config.SYSTOLIC_BP_WARNING_AT_OR_ABOVE
        or diastolic >= config.DIASTOLIC_BP_WARNING_AT_OR_ABOVE
    ):
        return WARNING
    return None


_EVALUATORS = {
    LOW_SPO2: _low_spo2,
    HIGH_HEART_RATE: _high_heart_rate,
    FEVER: _fever,
    ABNORMAL_BP: _abnormal_bp,
}


def evaluate_reading(reading):
    """Return the rules one reading meets, as ``{"rule", "severity"}`` dicts.

    ``reading`` is a reading that passed ``validation.validate_batch``. The
    result is ordered as ``RULES`` and holds each rule at most once, at its
    highest severity. An empty list means the reading is normal.

    ``combination`` is added, at ``warning`` severity, when at least
    ``COMBINATION_MIN_WARNING_RULES`` vital rules are met at the same time. A
    rule met at ``critical`` also meets its warning threshold, so it counts.
    """
    results = []
    for rule in VITAL_RULES:
        severity = _EVALUATORS[rule](reading)
        if severity is not None:
            results.append({"rule": rule, "severity": severity})

    if len(results) >= config.COMBINATION_MIN_WARNING_RULES:
        results.append({"rule": COMBINATION, "severity": WARNING})
    return results
