"""Checks for the dashboard JWT routes and their signed-in clients."""

import pytest

from test_aut04_ingestion_route_protection import _template
from test_web06_alert_panel import SRC, run_node


def test_dashboard_jwt_authorizer_uses_the_stack_pool_and_client():
    template = _template()
    auth = template["Resources"]["HttpApi"]["Properties"]["Auth"]
    authorizer = auth["Authorizers"]["DashboardJwt"]
    assert authorizer["IdentitySource"] == "$request.header.Authorization"
    assert authorizer["JwtConfiguration"] == {
        "issuer": template["Outputs"]["CognitoIssuerUrl"]["Value"],
        "audience": [{"Ref": "UserPoolClient"}],
    }
    assert auth.get("DefaultAuthorizer") is None


@pytest.mark.parametrize("method,path", [
    ("GET", "/patients"),
    ("GET", "/patients/{patient_id}/readings"),
    ("GET", "/alerts"),
    ("PATCH", "/alerts/{alert_id}"),
])
def test_dashboard_routes_attach_the_jwt_authorizer(method, path):
    events = _template()["Resources"]["ApiFunction"]["Properties"]["Events"]
    route = next(
        event["Properties"] for event in events.values()
        if event["Properties"]["Method"] == method and event["Properties"]["Path"] == path
    )
    assert route["Auth"]["Authorizer"] == "DashboardJwt"


@pytest.mark.parametrize("module,call", [
    ("alerts.js", 'm.fetchAlerts("https://example.test", options)'),
    ("readings.js", 'm.fetchPatientReadings("https://example.test", "P001", options)'),
])
def test_dashboard_reads_get_the_current_bearer_token(module, call):
    headers = run_node(SRC / "api" / module, f"""
      let headers;
      const options = {{
        getIdToken: async () => "fixture-token",
        fetchImpl: async (_, request) => {{
          headers = request.headers;
          return {{ ok: true, json: async () => [] }};
        }},
      }};
      await {call};
      done(headers ?? null);
    """)
    assert headers == {"Authorization": "Bearer fixture-token"}
