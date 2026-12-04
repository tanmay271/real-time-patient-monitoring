"""Consecutive-reading rules for the synthetic alert settings."""

from dataclasses import dataclass
from decimal import Decimal

from ingest import config
from ingest.alerts import evaluate_reading


@dataclass(frozen=True)
class DebounceResult:
    patient_updates: dict
    eligible_rules: list
    ready_to_resolve: bool


def advance_debounce(patient, reading, preceding_readings):
    """Evaluate the next accepted reading for one patient.

    Supply the preceding accepted readings for this patient in newest-first
    order, up to N - 1. The patient snapshot contains the counters before this
    reading. Apply the returned counters with the current-state update.

    The counters describe the patient's overall streak. Rule eligibility also
    checks that the same rule qualified in each reading of the window.
    """
    matches = evaluate_reading(reading)
    if not matches:
        normal = Decimal(patient.get("consecutive_normal", 0)) + 1
        return DebounceResult(
            {"consecutive_abnormal": Decimal(0), "consecutive_normal": normal},
            [],
            normal >= config.DEBOUNCE_NORMAL_READINGS,
        )

    abnormal = Decimal(patient.get("consecutive_abnormal", 0)) + 1
    needed = config.DEBOUNCE_ABNORMAL_READINGS - 1
    window = preceding_readings[:needed]
    eligible_rules = []
    if abnormal > needed and len(window) == needed:
        consecutive_rules = {match["rule"] for match in matches}
        for previous in window:
            consecutive_rules.intersection_update(
                match["rule"] for match in evaluate_reading(previous)
            )
        eligible_rules = [match for match in matches if match["rule"] in consecutive_rules]

    return DebounceResult(
        {"consecutive_abnormal": abnormal, "consecutive_normal": Decimal(0)},
        eligible_rules,
        False,
    )
