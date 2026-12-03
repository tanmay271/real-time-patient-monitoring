"""Acceptance tests for DOC-02: architecture diagram and plain-language
request flow (docs/architecture-diagram.md).

The checks are derived from the repository rather than fixed lists:

- every route in docs/api.md must appear as a full method + path pair inside
  the "Request flows" section, so GET /patients/{patient_id}/readings cannot
  satisfy the GET /patients check;
- every resource in infra/template.yaml must be a node in the system diagram,
  named by its logical ID, and the diagram must contain no other stack node;
- every planned step is marked the same way, and each task it names is
  "Planned" in the status table, while every dotted arrow is marked planned.

No AWS calls.
"""
import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
DIAGRAM_PATH = REPO_ROOT / "docs" / "architecture-diagram.md"
README_PATH = REPO_ROOT / "README.md"
API_PATH = REPO_ROOT / "docs" / "api.md"
TEMPLATE_PATH = REPO_ROOT / "infra" / "template.yaml"

EXTERNAL_NODES = {"sim", "browser"}
PLANNED_MARK = re.compile(r"\[planned(?: [a-z ]+)?: ([A-Z]{3}-\d{2})(?:…([A-Z]{3}-\d{2}))?\]")


class _CfnTagLoader(yaml.SafeLoader):
    """Load CloudFormation intrinsic tags as ordinary values."""


_CfnTagLoader.add_multi_constructor("!", lambda loader, suffix, node: None)


def _text():
    return DIAGRAM_PATH.read_text(encoding="utf-8")


def _section(heading):
    text = _text()
    assert heading in text, f"missing section {heading!r}"
    body = text.split(heading, 1)[1]
    return re.split(r"^## ", body, maxsplit=1, flags=re.M)[0]


def _mermaid_blocks(text=None):
    return re.findall(r"```mermaid\n(.*?)```", _text() if text is None else text, re.S)


def _flowchart():
    blocks = [block for block in _mermaid_blocks() if block.startswith("flowchart")]
    assert len(blocks) == 1
    return blocks[0]


def _template_logical_ids():
    template = yaml.load(TEMPLATE_PATH.read_text(encoding="utf-8"), Loader=_CfnTagLoader)
    return set(template["Resources"])


def _contract_routes():
    routes = re.findall(
        r"^## `(GET|POST|PUT|PATCH|DELETE) (/[^`]*)`", API_PATH.read_text(encoding="utf-8"), re.M
    )
    assert routes, "no routes found in docs/api.md"
    return routes


def _route_pattern(method, path):
    """Match METHOD PATH as a whole: placeholders may be filled with a value,
    and the path must not continue into a longer path."""
    parts = re.split(r"(\{[^}]+\})", path)
    regex = "".join(
        r"(?:\{[a-z_]+\}|[A-Za-z0-9-]+)" if part.startswith("{") else re.escape(part)
        for part in parts
    )
    return re.compile(rf"(?<![A-Z]){method} {regex}(?![A-Za-z0-9_/{{}}-])")


def _status_table():
    rows = {}
    for line in _section("## Built today versus planned").splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) == 3 and cells[1] in {"Merged", "Planned"}:
            for task in re.findall(r"`([A-Z]{3}-\d{2})`", cells[2]):
                rows[task] = cells[1]
    assert rows, "status table not found"
    return rows


def _planned_tasks_in(text):
    tasks = set()
    for first, last in PLANNED_MARK.findall(text):
        tasks.add(first)
        if last:
            tasks.add(last)
    return tasks


# Page basics


def test_page_exists_and_is_linked_from_readme():
    assert DIAGRAM_PATH.is_file()
    assert "(docs/architecture-diagram.md)" in README_PATH.read_text(encoding="utf-8")


def test_system_diagram_and_three_request_flows_are_mermaid():
    assert _flowchart()
    flows = _mermaid_blocks(_section("## Request flows"))
    assert len(flows) == 3 and all(block.startswith("sequenceDiagram") for block in flows)


def test_every_code_fence_is_closed():
    assert _text().count("```") % 2 == 0


def test_mermaid_blocks_avoid_statement_separators():
    for block in _mermaid_blocks():
        assert ";" not in block, "';' ends a Mermaid statement early"


def test_each_flow_has_a_plain_language_explanation():
    assert len(re.findall(r"^In plain language", _section("## Request flows"), re.M)) == 3


# Routes: full method + path pairs inside the request-flow section


@pytest.mark.parametrize("method, path", _contract_routes())
def test_every_contract_route_appears_in_the_request_flows(method, path):
    flows = _section("## Request flows")
    assert _route_pattern(method, path).search(flows), f"{method} {path} missing from request flows"


def test_route_matching_does_not_accept_a_longer_path():
    pattern = _route_pattern("GET", "/patients")
    assert not pattern.search("GET /patients/P002/readings")
    assert not pattern.search("GET /patients/{patient_id}/readings")
    assert pattern.search("calls `GET /patients`, sending")
    assert pattern.search("GET /patients (Authorization")


def test_route_matching_fills_placeholders_with_values():
    pattern = _route_pattern("GET", "/patients/{patient_id}/readings")
    assert pattern.search("GET /patients/P002/readings?limit=100")
    assert pattern.search("GET /patients/{patient_id}/readings")


# System diagram against the stack


def _flowchart_node_ids():
    return set(re.findall(r"^\s*([A-Za-z][A-Za-z0-9]*)\s*[\[\(]", _flowchart(), re.M)) - {"subgraph"}


def test_every_stack_resource_is_a_node_named_by_its_logical_id():
    missing = _template_logical_ids() - _flowchart_node_ids()
    assert not missing, f"template resources missing from the diagram: {sorted(missing)}"


def test_diagram_has_no_stack_node_the_template_does_not_define():
    extra = _flowchart_node_ids() - _template_logical_ids() - EXTERNAL_NODES
    assert not extra, f"diagram nodes with no template resource: {sorted(extra)}"


def test_both_function_execution_roles_are_shown_with_their_function():
    chart = _flowchart()
    assert re.search(r"IngestFunction --.*--> IngestRole", chart)
    assert re.search(r"ApiFunction --.*--> ApiRole", chart)


# Planned steps are marked consistently with the status table


def test_every_dotted_arrow_is_marked_planned():
    for line in _flowchart().splitlines():
        if "-." in line:
            assert PLANNED_MARK.search(line), f"dotted arrow without a planned mark: {line.strip()}"


def test_every_planned_mark_names_a_task_the_table_calls_planned():
    table = _status_table()
    text = _text().split("## Built today versus planned", 1)[0]
    for task in _planned_tasks_in(text):
        assert table.get(task) == "Planned", f"{task} is marked planned but the table says {table.get(task)}"


def test_every_planned_table_task_is_marked_somewhere_on_the_page():
    table = _status_table()
    text = _text().split("## Built today versus planned", 1)[0]
    marked = _planned_tasks_in(text)
    for task, status in table.items():
        if status == "Planned":
            assert task in marked, f"{task} is planned in the table but never marked on the page"


def test_merged_tasks_are_never_marked_planned():
    table = _status_table()
    marked = _planned_tasks_in(_text())
    assert not {task for task, status in table.items() if status == "Merged"} & marked


# Ingestion flow


def test_ingestion_flow_shows_signing_and_scopes_200_to_a_valid_batch():
    flow = _section("### 1. A device reading arrives")
    assert "SigV4" in flow
    assert "[planned: SIM-03]" in flow
    assert "403 Forbidden" in flow
    assert "always `200`" not in flow and "always 200" not in flow
    assert "For a valid batch the reply is `200`" in flow


def test_ingestion_storage_is_marked_planned_everywhere():
    text = _text()
    assert "stores the good ones" not in text
    flow = _section("### 1. A device reading arrives")
    store_steps = [line for line in flow.splitlines() if re.search(r"I->>[RP]:", line)]
    assert len(store_steps) == 2
    assert all("[planned: ING-03]" in line for line in store_steps)
    assert "Storing the good readings is `[planned: ING-03]`" in _section("## What each part does")


# Alert flow covers both actions


def test_alert_flow_covers_acknowledge_and_resolve():
    flow = _section("### 3. An operator acknowledges, then resolves, an alert")
    assert '{"action": "acknowledge"}' in flow
    assert '{"action": "resolve"}' in flow
    assert "if status = active" in flow
    assert "if status = acknowledged" in flow
    assert "resolved_at" in flow
    assert "acknowledged_by and acknowledged_at unchanged" in flow


# Safety


def test_synthetic_data_statement_is_present():
    assert "synthetic" in _text()
    assert "disclaimers.md" in _text()


def test_no_account_specific_values():
    text = _text()
    assert not re.search(r"\b\d{12}\b", text)
    assert "execute-api" not in text
    assert "cloudfront.net" not in text
    assert not re.search(r"us-east-1_[A-Za-z0-9]+", text)
