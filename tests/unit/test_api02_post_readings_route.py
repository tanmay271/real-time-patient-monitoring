"""Acceptance tests for API-02: POST /readings route bound to the ingest Lambda.

Derived from docs/architecture.md section 8 (API-02 row) and docs/api.md
(POST /readings). Static template checks and one direct handler call; no AWS
calls. Gateway delivery is verified on a scratch stack, not here.

Scope: these tests assert only what API-02 adds. Authentication (AUT-04),
validation (ING-02) and persistence (ING-03) are deliberately not asserted.
"""
import importlib
import json
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATE_PATH = REPO_ROOT / "infra" / "template.yaml"
SRC_PATH = REPO_ROOT / "src"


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
    text = TEMPLATE_PATH.read_text(encoding="utf-8")
    return yaml.load(text, Loader=_CfnTagLoader)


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


def _post_readings_events(function_id):
    return [
        event
        for event in _http_events(function_id).values()
        if str(event["Properties"].get("Method", "")).upper() == "POST"
        and event["Properties"].get("Path") == "/readings"
    ]


def test_ingest_function_has_a_post_readings_route():
    assert len(_post_readings_events("IngestFunction")) == 1


def test_route_is_on_the_shared_http_api():
    event = _post_readings_events("IngestFunction")[0]
    assert event["Properties"]["ApiId"] == {"Ref": "HttpApi"}


def test_route_is_integrated_with_the_ingest_handler():
    properties = _resource("IngestFunction")["Properties"]
    assert properties["Handler"] == "ingest.handler.lambda_handler"
    assert _post_readings_events("IngestFunction")


def test_post_readings_is_not_served_by_the_api_function():
    assert _post_readings_events("ApiFunction") == []


def test_get_patients_stays_on_the_api_function():
    routes = [
        (
            str(e["Properties"]["Method"]).upper(),
            e["Properties"]["Path"],
        )
        for e in _http_events("ApiFunction").values()
    ]
    assert ("GET", "/patients") in routes


@pytest.fixture
def handler(monkeypatch):
    monkeypatch.syspath_prepend(str(SRC_PATH))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    monkeypatch.setenv("PATIENTS_TABLE", "example-patients")
    monkeypatch.setenv("READINGS_TABLE", "example-readings")
    for name in ("ingest.handler", "ingest"):
        sys.modules.pop(name, None)
    yield importlib.import_module("ingest.handler")
    for name in ("ingest.handler", "ingest"):
        sys.modules.pop(name, None)


def _gateway_event():
    return {
        "version": "2.0",
        "routeKey": "POST /readings",
        "rawPath": "/readings",
        "headers": {"content-type": "application/json"},
        "requestContext": {
            "requestId": "example-request-id",
            "http": {"method": "POST", "path": "/readings"},
        },
        "body": json.dumps({"readings": []}),
        "isBase64Encoded": False,
    }


def test_handler_answers_a_gateway_post_readings_event(handler):
    response = handler.lambda_handler(_gateway_event(), None)
    assert isinstance(response["statusCode"], int)
    assert response["headers"]["Content-Type"] == "application/json"
    assert isinstance(json.loads(response["body"]), dict)
