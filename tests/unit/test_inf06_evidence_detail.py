"""INF-06: the evidence record must show healthy states and consistent items.

Static checks on docs/evidence/INF-06-personal-stack.txt only. No AWS calls.
"""
import json
from pathlib import Path

import pytest

EVIDENCE_PATH = (
    Path(__file__).resolve().parents[2] / "docs" / "evidence" / "INF-06-personal-stack.txt"
)


def section(name):
    """Return the non-blank lines of one [name] section."""
    lines = []
    inside = False
    for raw in EVIDENCE_PATH.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line.startswith("["):
            inside = line == f"[{name}]"
        elif inside and line:
            lines.append(line)
    assert lines, f"section [{name}] missing or empty"
    return lines


def test_every_resource_row_shows_a_healthy_service_state():
    for line in section("resources"):
        logical_id, resource_type, _, state = [part.strip() for part in line.split("|")]
        assert "FAILED" not in state.upper(), logical_id
        if resource_type == "AWS::DynamoDB::Table":
            assert state == "ACTIVE", logical_id
        elif resource_type == "AWS::Lambda::Function":
            assert state.startswith("Active, last update Successful"), logical_id
        elif resource_type == "AWS::CloudFront::Distribution":
            assert state == "Deployed", logical_id
        else:
            assert state.startswith(("readable", "reachable", "present")), logical_id


@pytest.mark.parametrize("table", ["patients", "readings", "alerts"])
def test_recorded_item_matches_the_lookup_key(table):
    lines = section(f"table {table}")
    items = [line[len("item: "):] for line in lines if line.startswith("item: ")]
    keys = [line[len("key: "):] for line in lines if line.startswith("key: ")]
    assert len(items) == 1 and len(keys) == 1
    item = json.loads(items[0])
    for pair in keys[0].split(","):
        attribute, value = pair.strip().split("=", 1)
        assert item[attribute] == value
