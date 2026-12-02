"""Edge-case tests for the DAT-05 seed script (synthetic data only)."""
from datetime import datetime, timezone

import pytest

from test_dat05_seed_script import (  # noqa: F401  (fixtures and helpers)
    NOW,
    TABLE_NAMES,
    _patients,
    aws,
    seed_module,
    tables,
)


def test_conflicting_reading_at_seed_key_is_an_error(seed_module, aws, tables):
    seed_module.seed(aws, TABLE_NAMES, NOW)
    patient = _patients(tables)["P001"]
    tables["readings"].put_item(
        Item={
            "patient_id": "P001",
            "reading_time": patient["latest_reading_at"],
            "reading_id": "r-" + "0" * 32,
        }
    )
    with pytest.raises(seed_module.SeedError):
        seed_module.seed(aws, TABLE_NAMES, NOW)


def test_naive_time_is_rejected(seed_module, aws, tables):
    naive = datetime(2026, 11, 17, 14, 22, 5)
    with pytest.raises(seed_module.SeedError):
        seed_module.seed(aws, TABLE_NAMES, naive)
    assert tables["patients"].scan()["Items"] == []
