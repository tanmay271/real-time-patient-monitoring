"""Acceptance tests for DAT-05: seed script, one sample item per table.

Derived from docs/architecture.md section 8 (DAT-05), docs/table-design.md and
docs/data-dictionary.md. Tables are built in moto from the real template's own
properties. The live proof on a scratch stack is run separately and recorded in
docs/evidence/. All data is synthetic.

Contract the script must offer (scripts/seed.py):
- resolve_tables(cfn_client, stack_name) -> {"patients", "readings", "alerts"}
  physical names, found by logical ID PatientsTable / ReadingsTable /
  AlertsTable via CloudFormation list_stack_resources.
- seed(dynamodb_resource, tables, now) -> list of result dicts with keys
  "table" (patients|readings|alerts), "key" (dict), "written" (bool),
  "found" (bool). It raises SeedError when an item cannot be read back.
- main(argv=None) -> int exit code; --stack-name is required.
"""
import importlib
import importlib.util
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import boto3
import pytest
import yaml
from boto3.dynamodb.conditions import Key
from botocore.stub import Stubber
from moto import mock_aws

REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATE_PATH = REPO_ROOT / "infra" / "template.yaml"
SEED_PATH = REPO_ROOT / "scripts" / "seed.py"
SRC_PATH = REPO_ROOT / "src"

NOW = datetime(2026, 11, 17, 14, 22, 5, tzinfo=timezone.utc)
PATIENT_IDS = ["P001", "P002", "P003"]
TABLE_NAMES = {
    "patients": "example-patients",
    "readings": "example-readings",
    "alerts": "example-alerts",
}
ISO_Z = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
READING_ID = re.compile(r"^r-[0-9a-f]{32}$")
ALERT_ID = re.compile(r"^a-[0-9a-f]{32}$")
PATIENT_ATTRS = {
    "patient_id", "device_id", "latest_reading_at", "latest_reading_id",
    "heart_rate", "spo2", "temperature_c", "systolic_bp", "diastolic_bp",
    "status", "consecutive_abnormal", "consecutive_normal",
}
READING_ATTRS = {
    "patient_id", "reading_time", "reading_id", "device_id", "heart_rate",
    "spo2", "temperature_c", "systolic_bp", "diastolic_bp", "expires_at",
}
ALERT_ATTRS = {
    "alert_id", "patient_id", "rule", "severity", "status", "patient_rule",
    "created_at", "acknowledged_by", "acknowledged_at", "resolved_at",
}
RULES = {"low_spo2", "high_heart_rate", "fever", "abnormal_bp", "combination"}
VITAL_RANGES = {
    "heart_rate": (30, 220),
    "spo2": (50, 100),
    "systolic_bp": (70, 200),
    "diastolic_bp": (40, 120),
}


class _CfnTagLoader(yaml.SafeLoader):
    pass


def _construct_cfn_tag(loader, tag_suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return {f"Fn::{tag_suffix}": loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {f"Fn::{tag_suffix}": loader.construct_sequence(node)}
    return {f"Fn::{tag_suffix}": loader.construct_mapping(node)}


_CfnTagLoader.add_multi_constructor("!", _construct_cfn_tag)


def _template_properties(logical_id):
    template = yaml.load(
        TEMPLATE_PATH.read_text(encoding="utf-8"), Loader=_CfnTagLoader
    )
    return template["Resources"][logical_id]["Properties"]


def _create_table(resource, logical_id, name):
    props = _template_properties(logical_id)
    kwargs = {
        "TableName": name,
        "KeySchema": props["KeySchema"],
        "AttributeDefinitions": props["AttributeDefinitions"],
        "BillingMode": "PAY_PER_REQUEST",
    }
    if "GlobalSecondaryIndexes" in props:
        kwargs["GlobalSecondaryIndexes"] = props["GlobalSecondaryIndexes"]
    table = resource.create_table(**kwargs)
    table.wait_until_exists()
    return table


@pytest.fixture
def seed_module():
    assert SEED_PATH.is_file(), "scripts/seed.py is missing"
    spec = importlib.util.spec_from_file_location("dat05_seed", SEED_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def aws(monkeypatch):
    for name in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        yield boto3.resource("dynamodb", region_name="us-east-1")


@pytest.fixture
def tables(aws):
    return {
        "patients": _create_table(aws, "PatientsTable", TABLE_NAMES["patients"]),
        "readings": _create_table(aws, "ReadingsTable", TABLE_NAMES["readings"]),
        "alerts": _create_table(aws, "AlertsTable", TABLE_NAMES["alerts"]),
    }


def _epoch(stamp):
    return int(
        datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")
        .replace(tzinfo=timezone.utc)
        .timestamp()
    )


def _patients(tables):
    found = {}
    for pid in PATIENT_IDS:
        item = tables["patients"].get_item(
            Key={"patient_id": pid}, ConsistentRead=True
        ).get("Item")
        if item:
            found[pid] = item
    return found


def test_script_exists_and_exposes_contract(seed_module):
    assert callable(seed_module.resolve_tables)
    assert callable(seed_module.seed)
    assert callable(seed_module.main)
    assert issubclass(seed_module.SeedError, Exception)


def test_one_item_written_and_retrieved_by_key_per_table(seed_module, aws, tables):
    results = seed_module.seed(aws, TABLE_NAMES, NOW)
    by_table = {}
    for result in results:
        by_table.setdefault(result["table"], []).append(result)
        assert result["written"] is True
        assert result["found"] is True
    assert set(by_table) == {"patients", "readings", "alerts"}
    for name in ("patients", "readings", "alerts"):
        for result in by_table[name]:
            got = tables[name].get_item(Key=result["key"], ConsistentRead=True)
            assert "Item" in got
    assert sorted(r["key"]["patient_id"] for r in by_table["patients"]) == PATIENT_IDS
    assert len(by_table["readings"]) == 1
    assert len(by_table["alerts"]) == 1


def test_patient_items_are_complete_and_in_range(seed_module, aws, tables):
    seed_module.seed(aws, TABLE_NAMES, NOW)
    items = _patients(tables)
    assert sorted(items) == PATIENT_IDS
    for pid, item in items.items():
        assert set(item) == PATIENT_ATTRS
        assert item["device_id"] == f"DEV-{pid}-01"
        assert ISO_Z.match(item["latest_reading_at"])
        assert READING_ID.match(item["latest_reading_id"])
        assert item["status"] in {"normal", "warning", "critical"}
        for field, (low, high) in VITAL_RANGES.items():
            value = item[field]
            assert isinstance(value, Decimal)
            assert value == value.to_integral_value()
            assert low <= value <= high
        assert item["diastolic_bp"] < item["systolic_bp"]
        temperature = item["temperature_c"]
        assert isinstance(temperature, Decimal)
        assert Decimal("34.0") <= temperature <= Decimal("41.0")
        assert temperature == temperature.quantize(Decimal("0.1"))
        for counter in ("consecutive_abnormal", "consecutive_normal"):
            assert isinstance(item[counter], Decimal)
            assert item[counter] == item[counter].to_integral_value()
            assert item[counter] >= 0
    reading_ids = {item["latest_reading_id"] for item in items.values()}
    assert len(reading_ids) == 3


def test_reading_is_built_from_patient_current_state(seed_module, aws, tables):
    seed_module.seed(aws, TABLE_NAMES, NOW)
    patient = _patients(tables)["P001"]
    rows = tables["readings"].query(
        KeyConditionExpression=Key("patient_id").eq("P001"), ConsistentRead=True
    )["Items"]
    assert len(rows) == 1
    row = rows[0]
    assert set(row) == READING_ATTRS
    assert row["reading_time"] == patient["latest_reading_at"]
    assert row["reading_id"] == patient["latest_reading_id"]
    assert READING_ID.match(row["reading_id"])
    assert ISO_Z.match(row["reading_time"])
    for field in ("device_id", "heart_rate", "spo2", "temperature_c",
                  "systolic_bp", "diastolic_bp"):
        assert row[field] == patient[field]
    assert isinstance(row["expires_at"], Decimal)
    assert row["expires_at"] == row["expires_at"].to_integral_value()
    assert int(row["expires_at"]) == _epoch(row["reading_time"]) + 604800
    for other in ("P002", "P003"):
        assert tables["readings"].query(
            KeyConditionExpression=Key("patient_id").eq(other)
        )["Items"] == []


def test_alert_item_matches_design_and_is_a_resolved_episode(seed_module, aws, tables):
    seed_module.seed(aws, TABLE_NAMES, NOW)
    items = tables["alerts"].scan()["Items"]
    assert len(items) == 1
    alert = items[0]
    assert set(alert) == ALERT_ATTRS
    assert ALERT_ID.match(alert["alert_id"])
    assert alert["patient_id"] in PATIENT_IDS
    assert alert["rule"] in RULES
    assert alert["severity"] in {"warning", "critical"}
    assert alert["patient_rule"] == f"{alert['patient_id']}#{alert['rule']}"
    assert alert["status"] == "resolved"
    for field in ("created_at", "acknowledged_at", "resolved_at"):
        assert ISO_Z.match(alert[field])
    assert alert["created_at"] < alert["acknowledged_at"] < alert["resolved_at"]
    assert isinstance(alert["acknowledged_by"], str) and alert["acknowledged_by"]
    # Not left active, so it cannot suppress a later alert for the same rule.
    active = tables["alerts"].query(
        IndexName="GSI1",
        KeyConditionExpression=Key("patient_rule").eq(alert["patient_rule"])
        & Key("status").eq("active"),
    )["Items"]
    assert active == []


def test_alert_reachable_through_both_indexes(seed_module, aws, tables):
    seed_module.seed(aws, TABLE_NAMES, NOW)
    alert = tables["alerts"].scan()["Items"][0]
    gsi1 = tables["alerts"].query(
        IndexName="GSI1",
        KeyConditionExpression=Key("patient_rule").eq(alert["patient_rule"])
        & Key("status").eq("resolved"),
    )["Items"]
    gsi2 = tables["alerts"].query(
        IndexName="GSI2",
        KeyConditionExpression=Key("status").eq("resolved"),
    )["Items"]
    assert [i["alert_id"] for i in gsi1] == [alert["alert_id"]]
    assert [i["alert_id"] for i in gsi2] == [alert["alert_id"]]


def test_numbers_are_stored_as_numbers_not_floats(seed_module, aws, tables):
    seed_module.seed(aws, TABLE_NAMES, NOW)
    client = boto3.client("dynamodb", region_name="us-east-1")
    raw = client.get_item(
        TableName=TABLE_NAMES["patients"],
        Key={"patient_id": {"S": "P001"}},
        ConsistentRead=True,
    )["Item"]
    for field in ("heart_rate", "spo2", "temperature_c", "systolic_bp",
                  "diastolic_bp", "consecutive_abnormal", "consecutive_normal"):
        assert list(raw[field]) == ["N"]
    raw_alert = client.scan(TableName=TABLE_NAMES["alerts"])["Items"][0]
    for field in ("acknowledged_by", "acknowledged_at", "resolved_at"):
        assert list(raw_alert[field]) == ["S"]


def test_rerun_does_not_clobber_or_duplicate(seed_module, aws, tables):
    seed_module.seed(aws, TABLE_NAMES, NOW)
    tables["patients"].update_item(
        Key={"patient_id": "P002"},
        UpdateExpression="SET #s = :s",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":s": "critical"},
    )
    before_alert = tables["alerts"].scan()["Items"]
    before_reading = tables["readings"].scan()["Items"]
    later = NOW + timedelta(minutes=10)
    results = seed_module.seed(aws, TABLE_NAMES, later)
    assert all(r["written"] is False for r in results)
    assert all(r["found"] is True for r in results)
    assert _patients(tables)["P002"]["status"] == "critical"
    assert tables["alerts"].scan()["Items"] == before_alert
    assert tables["readings"].scan()["Items"] == before_reading


def test_partial_first_run_is_completed_by_rerun(seed_module, aws, tables):
    # Simulate a crash after the patients writes: only patients exist.
    seed_module.seed(aws, TABLE_NAMES, NOW)
    for item in tables["readings"].scan()["Items"]:
        tables["readings"].delete_item(
            Key={"patient_id": item["patient_id"], "reading_time": item["reading_time"]}
        )
    for item in tables["alerts"].scan()["Items"]:
        tables["alerts"].delete_item(Key={"alert_id": item["alert_id"]})
    results = seed_module.seed(aws, TABLE_NAMES, NOW + timedelta(minutes=5))
    by_table = {r["table"]: r for r in results if r["table"] != "patients"}
    assert by_table["readings"]["written"] is True
    assert by_table["alerts"]["written"] is True
    assert all(r["found"] for r in results)
    patient = _patients(tables)["P001"]
    rows = tables["readings"].scan()["Items"]
    assert len(rows) == 1
    assert rows[0]["reading_time"] == patient["latest_reading_at"]


def test_missing_item_on_readback_raises(seed_module, aws, tables, monkeypatch):
    client = tables["alerts"].meta.client
    original = client.get_item

    def lossy(**kwargs):
        if kwargs.get("TableName") == TABLE_NAMES["alerts"]:
            return {}
        return original(**kwargs)

    monkeypatch.setattr(client, "get_item", lossy)
    with pytest.raises(seed_module.SeedError):
        seed_module.seed(aws, TABLE_NAMES, NOW)


def _purge_api_modules():
    for name in [m for m in sys.modules if m == "api" or m.startswith("api.")]:
        sys.modules.pop(name)


def test_seeded_patients_satisfy_get_patients_handler(
    seed_module, aws, tables, monkeypatch
):
    seed_module.seed(aws, TABLE_NAMES, NOW)
    monkeypatch.syspath_prepend(str(SRC_PATH))
    monkeypatch.setenv("PATIENTS_TABLE", TABLE_NAMES["patients"])
    _purge_api_modules()
    handler = importlib.import_module("api.handler")
    monkeypatch.setattr(handler, "_utc_now", lambda: NOW + timedelta(seconds=1))
    monkeypatch.setattr(handler, "_dynamodb_resource", None)
    response = handler.lambda_handler(
        {
            "version": "2.0",
            "routeKey": "GET /patients",
            "requestContext": {"requestId": "seed-check"},
        },
        None,
    )
    _purge_api_modules()
    assert response["statusCode"] == 200
    body = json.loads(response["body"])
    assert sorted(p["patient_id"] for p in body) == PATIENT_IDS


def _cfn_client():
    return boto3.client(
        "cloudformation",
        region_name="us-east-1",
        aws_access_key_id="testing",
        aws_secret_access_key="testing",
    )


def _summary(logical, physical, kind):
    return {
        "LogicalResourceId": logical,
        "PhysicalResourceId": physical,
        "ResourceType": kind,
        "ResourceStatus": "CREATE_COMPLETE",
        "LastUpdatedTimestamp": NOW,
    }


def test_resolve_tables_uses_logical_ids(seed_module):
    cfn = _cfn_client()
    resources = [
        _summary("AlertsTable", "a-name", "AWS::DynamoDB::Table"),
        _summary("ApiFunction", "fn-name", "AWS::Lambda::Function"),
        _summary("PatientsTable", "p-name", "AWS::DynamoDB::Table"),
        _summary("ReadingsTable", "r-name", "AWS::DynamoDB::Table"),
    ]
    with Stubber(cfn) as stub:
        stub.add_response(
            "list_stack_resources",
            {"StackResourceSummaries": resources},
            {"StackName": "example-stack"},
        )
        names = seed_module.resolve_tables(cfn, "example-stack")
    assert names == {"patients": "p-name", "readings": "r-name", "alerts": "a-name"}


def test_resolve_tables_reports_missing_table(seed_module):
    cfn = _cfn_client()
    with Stubber(cfn) as stub:
        stub.add_response(
            "list_stack_resources",
            {"StackResourceSummaries": []},
            {"StackName": "example-stack"},
        )
        with pytest.raises(seed_module.SeedError):
            seed_module.resolve_tables(cfn, "example-stack")


def test_main_requires_stack_name(seed_module):
    with pytest.raises(SystemExit) as exc:
        seed_module.main([])
    assert exc.value.code != 0


def test_script_source_follows_project_rules():
    source = SEED_PATH.read_text(encoding="utf-8")
    assert "us-east-1" in source
    assert "Decimal" in source
    assert "ConditionExpression" in source
    assert "attribute_not_exists" in source
    assert not re.search(r"\.scan\(", source, re.IGNORECASE)
    assert not re.search(r"\b\d{12}\b", source)
    assert "arn:aws" not in source
    assert "execute-api" not in source
    assert not re.search(r"patient-monitoring-[a-z]", source)
    assert "float(" not in source
