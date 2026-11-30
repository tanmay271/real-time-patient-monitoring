"""Educational project settings, not clinical guidance.

This is the single place to change alert thresholds and debounce values.
"""

from decimal import Decimal


SPO2_WARNING_AT_OR_BELOW = 92  # Educational project setting: percent.
SPO2_CRITICAL_AT_OR_BELOW = 89  # Educational project setting: percent.
HEART_RATE_WARNING_AT_OR_ABOVE = 110  # Educational project setting: bpm.
HEART_RATE_CRITICAL_AT_OR_ABOVE = 130  # Educational project setting: bpm.
TEMPERATURE_C_WARNING_AT_OR_ABOVE = Decimal("38.0")  # Educational project setting: degrees Celsius; Decimal keeps comparisons exact at the boundary.
TEMPERATURE_C_CRITICAL_AT_OR_ABOVE = Decimal("39.0")  # Educational project setting: degrees Celsius; Decimal keeps comparisons exact at the boundary.
SYSTOLIC_BP_WARNING_AT_OR_ABOVE = 140  # Educational project setting: mmHg; systolic and diastolic contribute to one abnormal_bp warning rule.
SYSTOLIC_BP_CRITICAL_AT_OR_ABOVE = 160  # Educational project setting: mmHg; systolic and diastolic contribute to one abnormal_bp rule.
DIASTOLIC_BP_WARNING_AT_OR_ABOVE = 90  # Educational project setting: mmHg; systolic and diastolic contribute to one abnormal_bp warning rule.
DIASTOLIC_BP_CRITICAL_AT_OR_ABOVE = 100  # Educational project setting: mmHg; systolic and diastolic contribute to one abnormal_bp rule.
COMBINATION_MIN_WARNING_RULES = 2  # Educational project setting: warning rules.
DEBOUNCE_ABNORMAL_READINGS = 2  # Educational project setting: consecutive qualifying readings (N).
DEBOUNCE_NORMAL_READINGS = 3  # Educational project setting: consecutive normal readings (M).
