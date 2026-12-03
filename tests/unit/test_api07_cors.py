"""Acceptance tests for API-07: CORS scoped to the CloudFront origin, with
OPTIONS preflight outside the authorizer.

Derived from docs/architecture.md section 8 (the API-07 row and bullet) and the
section 2.1 diagram lines "CORS: CloudFront origin only" / "OPTIONS preflight
bypasses authorizer". No spec file exists for this wave-3 task.

These tests read infra/template.yaml and the docs only; the live behaviour of the
gateway's preflight handling is verified on a deployed scratch stack and recorded
in docs/evidence/. All data referenced here is synthetic.
"""

import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATE_PATH = REPO_ROOT / "infra" / "template.yaml"
INFRA_README_PATH = REPO_ROOT / "infra" / "README.md"
API_DOC_PATH = REPO_ROOT / "docs" / "api.md"
FRONTEND_README_PATH = REPO_ROOT / "frontend" / "README.md"

# The one origin the dashboard is served from, derived from the INF-05
# distribution rather than written down.
EXPECTED_ORIGIN = {"Fn::Sub": "https://${FrontendDistribution.DomainName}"}

# The four JWT dashboard routes in docs/architecture.md section 3 use these two
# methods; POST /readings is SigV4-signed and never called from a browser.
EXPECTED_METHODS = ["GET", "PATCH"]

# The JWT the dashboard will send (AUT-06) and the PATCH body's content type.
EXPECTED_HEADERS = ["authorization", "content-type"]

# Routes that already exist on this API and must keep working.
EXISTING_ROUTES = {
    ("POST", "/readings"),
    ("GET", "/patients"),
    ("GET", "/patients/{patient_id}/readings"),
    ("GET", "/alerts"),
    ("PATCH", "/alerts/{alert_id}"),
}


class _CfnTagLoader(yaml.SafeLoader):
    pass


def _construct_cfn_tag(loader, tag_suffix, node):
    if isinstance(node, yaml.ScalarNode):
        value = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)
    name = "Ref" if tag_suffix == "Ref" else f"Fn::{tag_suffix}"
    return {name: value}


_CfnTagLoader.add_multi_constructor("!", _construct_cfn_tag)


def _template():
    return yaml.load(TEMPLATE_PATH.read_text(encoding="utf-8"), Loader=_CfnTagLoader)


def _resource(logical_id):
    return _template()["Resources"][logical_id]


def _cors():
    return _resource("HttpApi")["Properties"]["CorsConfiguration"]


def _http_api_events():
    """Every function event routed through the HttpApi this task configures."""
    events = []
    for name, resource in _template()["Resources"].items():
        if resource.get("Type") != "AWS::Serverless::Function":
            continue
        for event_name, event in (
            resource.get("Properties", {}).get("Events", {}) or {}
        ).items():
            if event.get("Type") != "HttpApi":
                continue
            properties = event.get("Properties", {}) or {}
            if properties.get("ApiId") != {"Ref": "HttpApi"}:
                continue
            events.append((name, event_name, properties))
    return events


# AC1 - CORS exists on the shared HTTP API and allows the CloudFront origin only


def test_http_api_declares_a_cors_configuration():
    api = _resource("HttpApi")
    assert api["Type"] == "AWS::Serverless::HttpApi"
    assert "CorsConfiguration" in api["Properties"]


def test_allowed_origin_is_exactly_the_distribution_domain():
    assert _cors()["AllowOrigins"] == [EXPECTED_ORIGIN]


def test_allowed_origin_is_derived_from_the_template_not_written_down():
    for origin in _cors()["AllowOrigins"]:
        assert isinstance(origin, dict), origin
        assert "FrontendDistribution" in str(origin)


def test_no_wildcard_origin():
    assert "*" not in _cors()["AllowOrigins"]


def test_localhost_is_not_an_allowed_origin():
    assert "localhost" not in str(_cors()["AllowOrigins"]).lower()


def test_allowed_origin_is_an_https_origin_with_no_path_or_trailing_slash():
    origin = _cors()["AllowOrigins"][0]["Fn::Sub"]
    assert origin.startswith("https://")
    assert not origin.endswith("/")
    # scheme + host only: the two slashes of "https://" and nothing after the host
    assert origin.count("/") == 2


def test_no_distribution_hostname_is_committed_for_the_cors_rule():
    pattern = re.compile(r"\b[a-z0-9]{10,}\.cloudfront\.net\b")
    for path in (TEMPLATE_PATH, INFRA_README_PATH, API_DOC_PATH, FRONTEND_README_PATH):
        assert not pattern.search(path.read_text(encoding="utf-8")), path


# AC3 - allowed methods and headers match what the dashboard sends


def test_allowed_methods_are_the_dashboard_methods():
    assert _cors()["AllowMethods"] == EXPECTED_METHODS


def test_allowed_methods_exclude_the_ingest_method_and_any_wildcard():
    methods = [m.upper() for m in _cors()["AllowMethods"]]
    assert "POST" not in methods
    assert "*" not in methods


def test_allowed_headers_are_the_token_and_the_json_body_and_nothing_else():
    headers = _cors()["AllowHeaders"]
    assert [h.lower() for h in headers] == headers
    assert headers == EXPECTED_HEADERS
    assert "*" not in headers


def test_cors_adds_no_credentials_cache_or_exposed_headers():
    cors = _cors()
    for unused in ("AllowCredentials", "MaxAge", "ExposeHeaders"):
        assert unused not in cors


# AC2 - preflight is answered by the gateway, outside any authorizer


def test_cors_is_configured_on_the_api_and_not_on_a_route():
    for function_name, event_name, properties in _http_api_events():
        assert "CorsConfiguration" not in properties, (function_name, event_name)


def test_no_options_route_is_declared_on_this_api():
    for function_name, event_name, properties in _http_api_events():
        assert properties["Method"].upper() != "OPTIONS", (function_name, event_name)


def test_no_default_route_can_swallow_the_preflight():
    for function_name, event_name, properties in _http_api_events():
        # An event missing Method or Path becomes the $default route, which would
        # answer OPTIONS from an integration (and, later, from behind an
        # authorizer) instead of letting the gateway's CORS handler reply.
        assert "Method" in properties, (function_name, event_name)
        assert "Path" in properties, (function_name, event_name)
        assert properties["Path"] != "$default", (function_name, event_name)


def test_existing_routes_still_reach_the_same_api():
    routes = {
        (properties["Method"].upper(), properties["Path"])
        for _, _, properties in _http_api_events()
    }
    assert EXISTING_ROUTES <= routes


# AC5 - the docs say what was built


def test_infra_readme_documents_the_cors_rule():
    text = INFRA_README_PATH.read_text(encoding="utf-8")
    for fragment in ("API-07", "CORS", "FrontendDistribution", "OPTIONS", "AUT-03"):
        assert fragment in text


def test_api_contract_documents_the_browser_origin_rule():
    text = API_DOC_PATH.read_text(encoding="utf-8")
    assert "CloudFront" in text
    assert "OPTIONS" in text


def test_frontend_readme_no_longer_says_the_api_has_no_cors_rule():
    text = FRONTEND_README_PATH.read_text(encoding="utf-8")
    assert "deployed API has no CORS rule" not in " ".join(text.split())
