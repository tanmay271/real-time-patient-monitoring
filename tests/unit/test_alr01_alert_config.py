"""Acceptance tests for ALR-01: threshold and debounce configuration module.

Derived from docs/architecture.md sections 2.4, 5 and 8 (ALR-01) and
docs/data-dictionary.md. The assertions cover documented invariants rather than
the current numbers, so tuning a setting does not also require editing a test.
All thresholds are educational project settings, not clinical guidance.
"""
import ast
import importlib
import sys
from decimal import Decimal
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_PATH = REPO_ROOT / "src"
CONFIG_PATH = SRC_PATH / "ingest" / "config.py"
LABEL = "educational project setting"

# (setting name, unit that its comment must state)
SETTINGS = {
    "SPO2_WARNING_AT_OR_BELOW": "percent",
    "SPO2_CRITICAL_AT_OR_BELOW": "percent",
    "HEART_RATE_WARNING_AT_OR_ABOVE": "bpm",
    "HEART_RATE_CRITICAL_AT_OR_ABOVE": "bpm",
    "TEMPERATURE_C_WARNING_AT_OR_ABOVE": "degrees celsius",
    "TEMPERATURE_C_CRITICAL_AT_OR_ABOVE": "degrees celsius",
    "SYSTOLIC_BP_WARNING_AT_OR_ABOVE": "mmhg",
    "SYSTOLIC_BP_CRITICAL_AT_OR_ABOVE": "mmhg",
    "DIASTOLIC_BP_WARNING_AT_OR_ABOVE": "mmhg",
    "DIASTOLIC_BP_CRITICAL_AT_OR_ABOVE": "mmhg",
    "COMBINATION_MIN_WARNING_RULES": "rules",
    "DEBOUNCE_ABNORMAL_READINGS": "readings",
    "DEBOUNCE_NORMAL_READINGS": "readings",
}

TEMPERATURE_SETTINGS = [name for name in SETTINGS if name.startswith("TEMPERATURE_C_")]
INTEGER_SETTINGS = [name for name in SETTINGS if name not in TEMPERATURE_SETTINGS]

# Validity ranges from docs/data-dictionary.md.
VALID_RANGES = {
    "SPO2": (50, 100),
    "HEART_RATE": (30, 220),
    "TEMPERATURE_C": (Decimal("34.0"), Decimal("41.0")),
    "SYSTOLIC_BP": (70, 200),
    "DIASTOLIC_BP": (40, 120),
}


@pytest.fixture
def config(monkeypatch):
    monkeypatch.syspath_prepend(str(SRC_PATH))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    for name in ("ingest.config", "ingest"):
        sys.modules.pop(name, None)
    yield importlib.import_module("ingest.config")
    for name in ("ingest.config", "ingest"):
        sys.modules.pop(name, None)


def _source():
    return CONFIG_PATH.read_text(encoding="utf-8")


def _tree():
    return ast.parse(_source())


def _assignments():
    """Return module-level public assignments as (name, node) pairs."""
    pairs = []
    for node in _tree().body:
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        else:
            continue
        for target in targets:
            assert isinstance(target, ast.Name), ast.dump(target)
            if not target.id.startswith("_"):
                pairs.append((target.id, node))
    return pairs


def _is_literal(node):
    if isinstance(node, ast.Constant):
        return type(node.value) is int
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "Decimal"
        and not node.keywords
        and len(node.args) == 1
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    )


# Module and values


def test_config_module_exists():
    assert CONFIG_PATH.is_file()


@pytest.mark.parametrize("name", SETTINGS)
def test_setting_is_exposed(config, name):
    assert hasattr(config, name)


@pytest.mark.parametrize("name", INTEGER_SETTINGS)
def test_integer_settings_are_integers(config, name):
    assert type(getattr(config, name)) is int


@pytest.mark.parametrize("name", TEMPERATURE_SETTINGS)
def test_temperature_settings_are_one_decimal_place_decimals(config, name):
    value = getattr(config, name)
    assert type(value) is Decimal
    assert value.as_tuple().exponent == -1


def test_no_float_literal_in_module():
    for node in ast.walk(_tree()):
        if isinstance(node, ast.Constant):
            assert type(node.value) is not float, node.lineno


@pytest.mark.parametrize("field", VALID_RANGES)
@pytest.mark.parametrize("level", ["WARNING", "CRITICAL"])
def test_threshold_is_strictly_inside_the_valid_range(config, field, level):
    suffix = "AT_OR_BELOW" if field == "SPO2" else "AT_OR_ABOVE"
    low, high = VALID_RANGES[field]
    assert low < getattr(config, f"{field}_{level}_{suffix}") < high


def test_critical_spo2_is_stricter_than_warning(config):
    assert config.SPO2_CRITICAL_AT_OR_BELOW < config.SPO2_WARNING_AT_OR_BELOW


@pytest.mark.parametrize(
    "field", ["HEART_RATE", "TEMPERATURE_C", "SYSTOLIC_BP", "DIASTOLIC_BP"]
)
def test_critical_upper_threshold_is_stricter_than_warning(config, field):
    warning = getattr(config, f"{field}_WARNING_AT_OR_ABOVE")
    critical = getattr(config, f"{field}_CRITICAL_AT_OR_ABOVE")
    assert critical > warning


def test_combination_needs_two_or_more_warning_rules(config):
    # Section 2.4 lists four contributing rules; a higher count could never fire.
    assert 2 <= config.COMBINATION_MIN_WARNING_RULES <= 4


def test_debounce_ignores_a_single_abnormal_reading(config):
    assert config.DEBOUNCE_ABNORMAL_READINGS >= 2


def test_debounce_resolution_needs_a_normal_reading(config):
    assert config.DEBOUNCE_NORMAL_READINGS >= 1


# One file to edit


@pytest.mark.parametrize("name", SETTINGS)
def test_setting_is_assigned_once_from_a_literal(name):
    nodes = [node for assigned, node in _assignments() if assigned == name]
    assert len(nodes) == 1
    assert _is_literal(nodes[0].value)


def test_module_imports_only_decimal():
    imports = [
        node
        for node in ast.walk(_tree())
        if isinstance(node, (ast.Import, ast.ImportFrom))
    ]
    for node in imports:
        assert isinstance(node, ast.ImportFrom)
        assert node.module == "decimal"
        assert [alias.name for alias in node.names] == ["Decimal"]


def test_module_reads_no_environment_or_file():
    names = {node.id for node in ast.walk(_tree()) if isinstance(node, ast.Name)}
    assert not names & {"os", "open", "environ", "getenv", "__import__"}


# Labelling


def test_docstring_labels_the_settings():
    docstring = " ".join((ast.get_docstring(_tree()) or "").lower().split())
    assert LABEL in docstring
    assert "not clinical guidance" in docstring


def test_every_value_line_is_labelled():
    lines = _source().splitlines()
    assignments = _assignments()
    assert assignments
    for name, node in assignments:
        assert node.lineno == node.end_lineno, name
        _, separator, comment = lines[node.lineno - 1].partition("#")
        assert separator, name
        assert LABEL in comment.lower(), name


@pytest.mark.parametrize("name, unit", SETTINGS.items())
def test_setting_comment_states_its_unit(name, unit):
    lines = _source().splitlines()
    nodes = [node for assigned, node in _assignments() if assigned == name]
    assert nodes, name
    comment = lines[nodes[0].lineno - 1].partition("#")[2]
    assert unit in comment.lower()
