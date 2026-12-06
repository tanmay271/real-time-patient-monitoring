"""SC-3 measurement clock and payload checks without AWS calls."""

import importlib.util
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from ingest import validation

SPEC = importlib.util.spec_from_file_location("tst09_measure", ROOT / "scripts" / "measure_alert_delay.py")
measure = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = measure
SPEC.loader.exec_module(measure)


class FakeTime:
    def __init__(self):
        self.elapsed = 0.0
        self.start = datetime(2026, 12, 5, 18, 0, 0, tzinfo=UTC)

    def clock(self):
        return self.elapsed

    def utcnow(self):
        return self.start + timedelta(seconds=self.elapsed)

    def sleep(self, seconds):
        self.elapsed += seconds


def test_critical_reading_is_valid_and_two_readings_define_the_delay():
    fake = FakeTime()
    sent = []

    def send(reading):
        sent.append(reading)
        fake.elapsed += 0.1

    def find_alert(patient_id):
        if len(sent) == 2 and fake.elapsed >= 5.3:
            return {"patient_id": patient_id, "rule": "low_spo2", "severity": "critical",
                    "status": "active", "created_at": "2026-12-05T18:00:05Z"}
        return None

    trial = measure.measure_one("P002", send, find_alert, clock=fake.clock,
                                utcnow=fake.utcnow, sleep=fake.sleep)
    assert trial.met
    assert 5.3 <= trial.elapsed_seconds <= 5.4
    assert trial.first_generated_utc == "2026-12-05T18:00:00.000Z"
    assert trial.second_generated_utc == "2026-12-05T18:00:05.000Z"
    assert len(sent) == 2
    assert sent[0]["reading_id"] != sent[1]["reading_id"]
    for reading in sent:
        valid, errors = validation.validate_batch(json.dumps({"readings": [reading]}), now=fake.utcnow())
        assert len(valid) == 1 and errors == []


def test_missing_alert_fails_at_the_ten_second_target():
    fake = FakeTime()
    trial = measure.measure_one("P001", lambda reading: None, lambda patient_id: None,
                                clock=fake.clock, utcnow=fake.utcnow, sleep=fake.sleep)
    assert not trial.met
    assert not trial.observed
    assert trial.elapsed_seconds == pytest.approx(10.0)
    assert "SC-3: NOT MET" in measure.format_report([trial])


def test_alert_before_second_qualifying_reading_is_not_accepted():
    fake = FakeTime()
    row = {"patient_id": "P003", "rule": "low_spo2", "severity": "critical",
           "status": "active", "created_at": "2026-12-05T18:00:00Z"}
    with pytest.raises(measure.MeasurementError, match="before the second"):
        measure.measure_one("P003", lambda reading: None, lambda patient_id: row,
                            clock=fake.clock, utcnow=fake.utcnow, sleep=fake.sleep)
