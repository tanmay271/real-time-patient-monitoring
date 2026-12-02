"""Acceptance tests for INF-06: one personal stack deployed and verified.

Static checks on the committed evidence record and the documented deploy
commands. The live criteria (resources ACTIVE, an item written and read back by
key in each table) are proven by the deployment itself; these tests make sure
the record of it is complete and carries no deployment identifiers. No AWS calls.
"""
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
EVIDENCE_PATH = REPO_ROOT / "docs" / "evidence" / "INF-06-personal-stack.txt"
README_PATH = REPO_ROOT / "infra" / "README.md"

# Resources present in the stack when this task verified it. Later tasks may add
# more, so only presence is asserted.
VERIFIED_RESOURCES = {
    "FrontendBucket": "AWS::S3::Bucket",
    "FrontendOriginAccessControl": "AWS::CloudFront::OriginAccessControl",
    "FrontendDistribution": "AWS::CloudFront::Distribution",
    "FrontendBucketPolicy": "AWS::S3::BucketPolicy",
    "AlertsTable": "AWS::DynamoDB::Table",
    "PatientsTable": "AWS::DynamoDB::Table",
    "ReadingsTable": "AWS::DynamoDB::Table",
    "IngestRole": "AWS::IAM::Role",
    "IngestFunction": "AWS::Lambda::Function",
    "HttpApi": "AWS::ApiGatewayV2::Api",
    "HttpApiApiGatewayDefaultStage": "AWS::ApiGatewayV2::Stage",
    "ApiRole": "AWS::IAM::Role",
    "ApiFunction": "AWS::Lambda::Function",
    "ApiFunctionGetPatientsPermission": "AWS::Lambda::Permission",
    "UserPool": "AWS::Cognito::UserPool",
    "UserPoolClient": "AWS::Cognito::UserPoolClient",
}


def evidence_text():
    assert EVIDENCE_PATH.is_file(), f"missing evidence file {EVIDENCE_PATH}"
    return EVIDENCE_PATH.read_text(encoding="utf-8")


def section(name):
    """Return the non-blank lines of one [name] section."""
    lines = []
    inside = False
    found = False
    for raw in evidence_text().splitlines():
        line = raw.strip()
        if line.startswith("["):
            inside = line == f"[{name}]"
            found = found or inside
            continue
        if inside and line:
            lines.append(line)
    assert found, f"section [{name}] missing"
    return lines


def resource_rows():
    rows = {}
    for line in section("resources"):
        parts = [part.strip() for part in line.split("|")]
        assert len(parts) == 4, f"malformed resource row: {line!r}"
        rows[parts[0]] = parts[1:]
    return rows


def test_evidence_header_names_scratch_stack_region_and_commit():
    lines = [line.strip() for line in evidence_text().splitlines()]
    assert "Stack: patient-monitoring-tanmay-inf06" in lines
    assert "Region: us-east-1" in lines
    assert any(re.fullmatch(r"Commit: [0-9a-f]{7,40}", line) for line in lines)


@pytest.mark.parametrize("logical_id,resource_type", sorted(VERIFIED_RESOURCES.items()))
def test_resource_recorded_as_created_with_service_state(logical_id, resource_type):
    rows = resource_rows()
    assert logical_id in rows
    recorded_type, stack_status, service_state = rows[logical_id]
    assert recorded_type == resource_type
    assert stack_status == "CREATE_COMPLETE"
    assert service_state


def test_every_listed_resource_is_create_complete():
    for logical_id, (_, stack_status, service_state) in resource_rows().items():
        assert stack_status == "CREATE_COMPLETE", logical_id
        assert service_state, logical_id


@pytest.mark.parametrize("logical_id", ["AlertsTable", "PatientsTable", "ReadingsTable"])
def test_table_service_state_is_active(logical_id):
    assert resource_rows()[logical_id][2].startswith("ACTIVE")


@pytest.mark.parametrize("logical_id", ["IngestFunction", "ApiFunction"])
def test_function_service_state_is_active(logical_id):
    assert resource_rows()[logical_id][2].startswith("Active")


@pytest.mark.parametrize(
    "table,key_attributes",
    [
        ("patients", ["patient_id"]),
        ("readings", ["patient_id", "reading_time"]),
        ("alerts", ["alert_id"]),
    ],
)
def test_sample_item_written_and_read_back_by_key(table, key_attributes):
    lines = section(f"table {table}")
    assert "table_status: ACTIVE" in lines
    assert "put_item: ok" in lines
    assert "get_item_by_key: match" in lines
    key_lines = [line for line in lines if line.startswith("key: ")]
    assert len(key_lines) == 1
    pairs = [pair.strip() for pair in key_lines[0][len("key: "):].split(",")]
    assert [pair.split("=", 1)[0] for pair in pairs] == key_attributes
    assert all("=" in pair and pair.split("=", 1)[1] for pair in pairs)


def test_alert_indexes_active():
    lines = section("table alerts")
    assert "gsi GSI1: ACTIVE" in lines
    assert "gsi GSI2: ACTIVE" in lines


def test_readings_ttl_enabled():
    assert "ttl expires_at: ENABLED" in section("table readings")


def test_scratch_stack_recorded_as_deleted():
    assert "stack: deleted" in section("teardown")


@pytest.mark.parametrize(
    "pattern",
    [
        r"\b[0-9]{12}\b",
        r"arn:aws",
        r"execute-api\.[a-z0-9-]+\.amazonaws\.com",
        r"us-east-1_[A-Za-z0-9]{9}",
        r"[a-z0-9]+\.cloudfront\.net",
        r"\bE[A-Z0-9]{12,13}\b",
        r"\b(AKIA|ASIA)[A-Z0-9]{16}\b",
        # Cognito app client IDs are 26 lowercase alphanumeric characters.
        r"\b[a-z0-9]{26}\b",
    ],
)
def test_evidence_carries_no_deployment_identifiers(pattern):
    assert not re.search(pattern, evidence_text())


def deploy_section():
    text = README_PATH.read_text(encoding="utf-8")
    match = re.search(r"^## Deploy\n(.*?)(?=^## )", text, re.S | re.M)
    assert match, "README has no Deploy section"
    return match.group(1)


def test_readme_builds_the_template_under_infra():
    assert "sam build -t infra/template.yaml" in deploy_section()


def test_readme_deploy_command_is_complete():
    commands = [
        line.strip()
        for line in deploy_section().splitlines()
        if line.strip().startswith("sam deploy")
    ]
    assert commands, "no one-line sam deploy command in the Deploy section"
    command = commands[0]
    for fragment in (
        "-t .aws-sam/build/template.yaml",
        "--stack-name patient-monitoring-<your-name>",
        "--region us-east-1",
        "--resolve-s3",
        "--capabilities CAPABILITY_IAM",
        "--parameter-overrides Env=<your-name>",
    ):
        assert fragment in command


def test_readme_states_the_task_scoped_variant():
    section_text = deploy_section()
    assert "patient-monitoring-<your-name>-<taskid>" in section_text
    assert "Env=<your-name>-<taskid>" in section_text
