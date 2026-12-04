"""Acceptance tests for AUT-04: ingestion route protection.

Derived from `docs/architecture.md` section 8 (AUT-04 row and acceptance line:
"`POST /readings` is not publicly writable. Mechanism chosen, implemented and
documented."), section 4.4 (the mechanism options), and `docs/api.md`, which
already settles the mechanism as AWS SigV4 request signing (IAM) for this one
route.

Scope: these tests assert only what AUT-04 adds -- IAM authorization on the
`POST /readings` route, and the documentation of it. They say nothing about
whether a Cognito JWT authorizer, an `Authorizers` map or a CORS block exists,
because those are `AUT-03`'s and `API-07`'s surfaces; they only assert that
nothing in this template applies `AWS_IAM` anywhere but the ingestion route.
Static template and document checks only, no AWS calls: the deployed route's
authorization type, the unsigned rejection and the signed success are verified
on a scratch stack and recorded in `docs/evidence/`.
"""
import json
import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATE_PATH = REPO_ROOT / "infra" / "template.yaml"
INFRA_README_PATH = REPO_ROOT / "infra" / "README.md"
ARCHITECTURE_PATH = REPO_ROOT / "docs" / "architecture.md"
API_DOC_PATH = REPO_ROOT / "docs" / "api.md"


class _CfnTagLoader(yaml.SafeLoader):
    pass


def _construct_cfn_tag(loader, tag_suffix, node):
    key = "Ref" if tag_suffix == "Ref" else f"Fn::{tag_suffix}"
    if isinstance(node, yaml.ScalarNode):
        return {key: loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {key: loader.construct_sequence(node, deep=True)}
    return {key: loader.construct_mapping(node, deep=True)}


_CfnTagLoader.add_multi_constructor("!", _construct_cfn_tag)


def _template():
    return yaml.load(TEMPLATE_PATH.read_text(encoding="utf-8"), Loader=_CfnTagLoader)


def _resource(logical_id):
    resources = _template()["Resources"]
    assert logical_id in resources, f"{logical_id} resource is missing"
    return resources[logical_id]


def _http_events(function_id):
    events = _resource(function_id)["Properties"].get("Events", {})
    return {
        name: event
        for name, event in events.items()
        if event.get("Type") == "HttpApi"
    }


def _post_readings_event():
    matches = [
        event
        for event in _http_events("IngestFunction").values()
        if str(event["Properties"].get("Method", "")).upper() == "POST"
        and event["Properties"].get("Path") == "/readings"
    ]
    assert len(matches) == 1, "expected exactly one POST /readings event"
    return matches[0]


def _doc_section(path, heading_line):
    """Return the text of one markdown section, heading excluded."""
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    starts = [i for i, line in enumerate(lines) if line.strip() == heading_line]
    assert starts, f"heading {heading_line!r} is missing from {path.name}"
    start = starts[0]
    level = len(heading_line) - len(heading_line.lstrip("#"))
    for index in range(start + 1, len(lines)):
        stripped = lines[index].lstrip("#")
        hashes = len(lines[index]) - len(stripped)
        if lines[index].startswith("#") and hashes <= level:
            return "\n".join(lines[start + 1 : index])
    return "\n".join(lines[start + 1 :])


# --- the mechanism: IAM signing on POST /readings -------------------------


def test_http_api_enables_the_iam_authorizer():
    auth = _resource("HttpApi")["Properties"].get("Auth")
    assert auth, "HttpApi needs an Auth block to enable the IAM authorizer"
    assert auth.get("EnableIamAuthorizer") is True


def test_post_readings_route_requires_iam_request_signing():
    auth = _post_readings_event()["Properties"].get("Auth")
    assert auth, "POST /readings needs a route-level Auth block"
    assert auth.get("Authorizer") == "AWS_IAM"


def test_ingestion_route_auth_adds_nothing_but_the_authorizer():
    auth = _post_readings_event()["Properties"]["Auth"]
    assert set(auth) == {"Authorizer"}


def test_protected_route_still_reaches_the_ingest_handler():
    event = _post_readings_event()["Properties"]
    assert event["ApiId"] == {"Ref": "HttpApi"}
    assert _resource("IngestFunction")["Properties"]["Handler"] == (
        "ingest.handler.lambda_handler"
    )


def test_iam_authorization_is_not_applied_by_default():
    auth = _resource("HttpApi")["Properties"].get("Auth", {})
    assert auth.get("DefaultAuthorizer") != "AWS_IAM"


@pytest.mark.parametrize(
    "route_name",
    sorted(_http_events("ApiFunction")),
)
def test_dashboard_routes_are_not_given_iam_signing(route_name):
    properties = _http_events("ApiFunction")[route_name]["Properties"]
    assert properties.get("Auth", {}).get("Authorizer") != "AWS_IAM"


def test_no_ingestion_api_key_or_usage_plan_was_added():
    """Section 4.4's other option was an API key, which needs a REST API."""
    resources = _template()["Resources"]
    for logical_id, resource in resources.items():
        assert resource["Type"] not in (
            "AWS::ApiGateway::ApiKey",
            "AWS::ApiGateway::UsagePlan",
            "AWS::ApiGateway::UsagePlanKey",
        ), f"{logical_id} is a REST-API-only API key resource"


# --- documentation --------------------------------------------------------


def test_architecture_records_the_chosen_mechanism():
    section = _doc_section(ARCHITECTURE_PATH, "### 4.4 Ingestion route protection")
    assert "SigV4" in section or "request signing" in section
    assert "the two acceptable options are" not in section, (
        "section 4.4 still defers the choice instead of recording it"
    )


def test_architecture_no_longer_lists_the_mechanism_as_undecided():
    section = _doc_section(ARCHITECTURE_PATH, "### Still undecided — ask before choosing")
    assert "Ingestion route protection" not in section


def test_architecture_open_items_no_longer_ask_for_the_mechanism():
    section = _doc_section(ARCHITECTURE_PATH, "## 14. Open items")
    assert "ingestion protection mechanism" not in section


def test_infra_readme_documents_the_mechanism_and_the_caller_grant():
    text = INFRA_README_PATH.read_text(encoding="utf-8")
    assert "AUT-04" in text
    assert "SigV4" in text
    assert "execute-api:Invoke" in text
    assert "no signing or authorizer until `AUT-04`" not in text, (
        "the ING-01 note still says the route is unprotected"
    )


def test_api_contract_still_states_sigv4_for_this_route():
    section = _doc_section(API_DOC_PATH, "## `POST /readings`")
    auth_lines = [
        line for line in section.splitlines() if line.startswith("**Auth:**")
    ]
    assert len(auth_lines) == 1
    assert "SigV4" in auth_lines[0]


# --- public repository discipline for this task's own files ---------------


@pytest.mark.parametrize(
    "relative_path",
    [
        "infra/template.yaml",
        "infra/README.md",
        "docs/evidence/AUT-04-ingestion-route-protection.txt",
    ],
)
def test_this_tasks_files_carry_no_real_identifiers(relative_path):
    path = REPO_ROOT / relative_path
    if not path.exists():
        pytest.skip(f"{relative_path} is not present")
    text = path.read_text(encoding="utf-8")
    assert not re.search(r"(?<![0-9a-zA-Z])\d{12}(?![0-9a-zA-Z])", text), (
        f"{relative_path} looks like it contains an account id"
    )
    assert not re.search(r"[0-9a-z]{10}\.execute-api\.", text), (
        f"{relative_path} looks like it contains a real invoke URL"
    )
    assert not re.search(r"us-east-1_[0-9A-Za-z]{9}", text), (
        f"{relative_path} looks like it contains a real user pool id"
    )


def test_collaborator_policy_keeps_the_account_id_placeholder():
    policy = json.loads((REPO_ROOT / "infra" / "iam-policy.json").read_text(encoding="utf-8"))
    for statement in policy["Statement"]:
        resources = statement["Resource"]
        for resource in [resources] if isinstance(resources, str) else resources:
            assert not re.search(r":\d{12}:", resource)
