"""Acceptance tests for OPS-05: infra/README.md resource inventory.

docs/architecture.md section 8 (OPS-05): a member who did not build the
infrastructure can identify every resource and its purpose from this file
alone. These static checks keep the inventory in step with
infra/template.yaml. Every row of the stack-resource tables is parsed
strictly: a row that is not a well-formed six-column row with a backticked
logical ID fails, as does a logical ID the template does not define, and every
template resource must have exactly one row. The account-level table must
cover the shared SAM artifact stack, the AWS Budgets alert from
docs/architecture.md section 4.6, and the IAM group and users, each with a
scope, purpose, owner and provisioning status. No AWS calls.
"""
import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATE_PATH = REPO_ROOT / "infra" / "template.yaml"
README_PATH = REPO_ROOT / "infra" / "README.md"

INVENTORY_HEADING = "## Resource inventory (`OPS-05`)"
SHARED_HEADING = "### Account-level and shared resources"
STACK_TABLE_HEADER = ["Logical ID", "Type", "Name", "Region", "Purpose", "Owning task"]
SHARED_TABLE_HEADER = ["Resource", "Scope", "Region", "Purpose", "Owner", "Provisioning status"]
LOGICAL_ID_CELL = re.compile(r"`([A-Za-z][A-Za-z0-9]*)`")
TASK_ID = re.compile(r"`[A-Z]{3}-\d{2}`")
SEPARATOR_ROW = re.compile(r"^\|(\s*:?-{3,}:?\s*\|)+$")
GLOBAL_TYPES = {
    "AWS::IAM::Role",
    "AWS::CloudFront::Distribution",
    "AWS::CloudFront::OriginAccessControl",
}


class _CfnTagLoader(yaml.SafeLoader):
    """Load CloudFormation intrinsic tags as ordinary values."""


_CfnTagLoader.add_multi_constructor("!", lambda loader, suffix, node: None)


def _template_resources():
    text = TEMPLATE_PATH.read_text(encoding="utf-8")
    return yaml.load(text, Loader=_CfnTagLoader)["Resources"]


def _inventory_section():
    text = README_PATH.read_text(encoding="utf-8")
    assert INVENTORY_HEADING in text, "infra/README.md has no OPS-05 inventory"
    section = text.split(INVENTORY_HEADING, 1)[1]
    return section.split("\n## ", 1)[0]


def _stack_part():
    section = _inventory_section()
    assert SHARED_HEADING in section, "inventory has no account-level section"
    return section.split(SHARED_HEADING, 1)[0]


def _shared_part():
    return _inventory_section().split(SHARED_HEADING, 1)[1]


def _cells(line):
    return [cell.strip() for cell in line.strip()[1:-1].split("|")]


def _table_rows(text, header):
    """Return the data rows of every table in ``text``, failing on bad rows.

    Every line that starts with ``|`` must belong to a table whose header is
    exactly ``header``, followed by a separator row; every data row must have
    exactly ``len(header)`` cells.
    """
    rows = []
    lines = [line.rstrip() for line in text.splitlines()]
    index = 0
    tables = 0
    while index < len(lines):
        line = lines[index]
        if not line.startswith("|"):
            index += 1
            continue
        assert _cells(line) == header, f"unexpected table header: {line}"
        assert index + 1 < len(lines) and SEPARATOR_ROW.match(lines[index + 1]), (
            f"table header without a separator row: {line}"
        )
        tables += 1
        index += 2
        while index < len(lines) and lines[index].startswith("|"):
            row = lines[index]
            assert row.endswith("|"), f"row does not end with '|': {row}"
            cells = _cells(row)
            assert len(cells) == len(header), f"expected {len(header)} cells: {row}"
            assert all(cells), f"row has an empty cell: {row}"
            rows.append(cells)
            index += 1
    assert tables, "no inventory tables found"
    return rows


def _stack_rows(text=None):
    """Map each logical ID in the stack tables to its row, strictly."""
    rows = {}
    for cells in _table_rows(_stack_part() if text is None else text, STACK_TABLE_HEADER):
        match = LOGICAL_ID_CELL.fullmatch(cells[0])
        assert match, f"logical ID must be a single backticked ID, got {cells[0]!r}"
        logical_id = match.group(1)
        assert logical_id not in rows, f"duplicate row for {logical_id}"
        rows[logical_id] = dict(zip(("type", "name", "region", "purpose", "owner"), cells[1:]))
    return rows


def _shared_rows():
    return [
        dict(zip(("resource", "scope", "region", "purpose", "owner", "status"), cells))
        for cells in _table_rows(_shared_part(), SHARED_TABLE_HEADER)
    ]


# Parser self-checks: the strict parser rejects the rows the old one skipped.


def test_parser_rejects_a_plain_text_logical_id():
    bad = "\n".join(
        [
            "| " + " | ".join(STACK_TABLE_HEADER) + " |",
            "|---|---|---|---|---|---|",
            "| PatientsTable | DynamoDB table | x | us-east-1 | purpose text here | `DAT-02` |",
        ]
    )
    with pytest.raises(AssertionError, match="single backticked ID"):
        _stack_rows(bad)


@pytest.mark.parametrize(
    "row",
    [
        "| `PatientsTable` | DynamoDB table | x | us-east-1 | purpose text here |",
        "| `PatientsTable` | DynamoDB table | x | us-east-1 | purpose | `DAT-02` | extra |",
        "| `PatientsTable` | DynamoDB table | x | us-east-1 |  | `DAT-02` |",
        "| `PatientsTable` | DynamoDB table | x | us-east-1 | purpose text here | `DAT-02`",
    ],
    ids=["too-few-cells", "too-many-cells", "empty-cell", "unterminated"],
)
def test_parser_rejects_malformed_rows(row):
    text = "\n".join(
        ["| " + " | ".join(STACK_TABLE_HEADER) + " |", "|---|---|---|---|---|---|", row]
    )
    with pytest.raises(AssertionError):
        _table_rows(text, STACK_TABLE_HEADER)


def test_parser_rejects_a_table_with_another_header():
    text = "| Name | Purpose |\n|---|---|\n| `X` | y |"
    with pytest.raises(AssertionError, match="unexpected table header"):
        _table_rows(text, STACK_TABLE_HEADER)


# The inventory itself


def test_inventory_section_exists():
    assert _inventory_section().strip()


def test_every_stack_row_is_well_formed():
    assert _stack_rows()


def test_every_template_resource_has_an_inventory_row():
    missing = set(_template_resources()) - set(_stack_rows())
    assert not missing, f"resources missing from the inventory: {sorted(missing)}"


def test_inventory_lists_only_resources_the_template_defines():
    extra = set(_stack_rows()) - set(_template_resources())
    assert not extra, f"inventory rows with no template resource: {sorted(extra)}"


@pytest.mark.parametrize("logical_id", sorted(_template_resources()))
def test_each_row_has_region_purpose_and_owning_task(logical_id):
    row = _stack_rows()[logical_id]
    resource_type = _template_resources()[logical_id]["Type"]
    expected_region = "global" if resource_type in GLOBAL_TYPES else "us-east-1"
    assert row["region"] == expected_region
    assert len(row["purpose"]) >= 20, "purpose must say what the resource is for"
    assert TASK_ID.search(row["owner"]), "owner must name the owning task ID"


@pytest.mark.parametrize("logical_id", sorted(_template_resources()))
def test_named_resources_use_the_env_naming_pattern(logical_id):
    name = _stack_rows()[logical_id]["name"]
    if name.startswith("`"):
        assert "patient-monitoring-<Env>-" in name


def test_inventory_has_no_account_specific_values():
    section = _inventory_section()
    assert not re.search(r"\b\d{12}\b", section), "no account IDs"
    assert "execute-api" not in section, "no invoke URLs"
    assert "cloudfront.net" not in section, "no distribution domains"
    assert not re.search(r"us-east-1_[A-Za-z0-9]+", section), "no user pool IDs"


def test_inventory_states_the_region_and_global_services():
    section = _inventory_section()
    assert "us-east-1" in section
    assert "CloudFront and IAM are global" in section


# Account-level and shared resources


def _shared_row(keyword):
    matches = [row for row in _shared_rows() if keyword in row["resource"]]
    assert len(matches) == 1, f"expected one account-level row for {keyword!r}"
    return matches[0]


@pytest.mark.parametrize(
    "keyword",
    ["aws-sam-cli-managed-default", "AWS Budgets", "patient-monitoring-developers", "IAM user"],
)
def test_account_level_resource_has_scope_purpose_owner_and_status(keyword):
    row = _shared_row(keyword)
    assert row["scope"].startswith("Account")
    assert len(row["purpose"]) >= 20
    assert row["owner"]
    assert len(row["status"]) >= 20, "provisioning status must say whether and how it exists"


def test_budget_alert_from_architecture_4_6_is_listed():
    row = _shared_row("AWS Budgets")
    assert "§4.6" in row["purpose"]
    assert "`OPS-03`" in row["owner"]
    assert "does not block" in row["purpose"]
    assert "Not provisioned yet" in row["status"] or "Provisioned" in row["status"]


def test_sam_artifact_stack_is_outside_contributor_stacks_and_says_when_it_is_created():
    shared = _shared_part()
    assert "outside every contributor's" in shared
    row = _shared_row("aws-sam-cli-managed-default")
    assert "first time" in row["status"]
    assert "--resolve-s3" in row["status"]
    assert "not by this template" in row["status"]


def test_shared_section_does_not_claim_deploys_never_create_anything():
    shared = _shared_part()
    assert "are not created or deleted by" not in shared
