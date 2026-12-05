"""Tests for the deployed TST-06 authorization verification script."""

import importlib.util
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "scripts" / "verify_authorisation.py"


@pytest.fixture
def verifier():
    spec = importlib.util.spec_from_file_location(
        "verify_authorisation",
        SCRIPT_PATH,
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_script_checks_all_four_dashboard_routes(verifier):
    assert verifier.ROUTES == (
        ("GET", "/patients", None),
        ("GET", "/patients/P001/readings", None),
        ("GET", "/alerts", None),
        (
            "PATCH",
            "/alerts/a-00000000000000000000000000000000",
            {"action": "acknowledge"},
        ),
    )


def test_missing_invalid_and_valid_tokens_are_checked_for_every_route(
    verifier,
    monkeypatch,
    capsys,
):
    calls = []

    valid_statuses = iter((500, 200, 200, 404))

    def fake_request(base_url, method, path, token=None, body=None):
        calls.append((base_url, method, path, token, body))
        if token is None:
            return 401
        if token == "not-a-valid-jwt":
            return 401
        return next(valid_statuses)

    monkeypatch.setattr(verifier, "request_status", fake_request)

    failures = verifier.verify(
        "https://redacted.example.test",
        "secret-valid-token",
    )

    assert failures == []
    assert len(calls) == 12

    for index in range(0, len(calls), 3):
        missing, invalid, valid = calls[index:index + 3]
        assert missing[3] is None
        assert invalid[3] == "not-a-valid-jwt"
        assert valid[3] == "secret-valid-token"

    output = capsys.readouterr().out
    assert "secret-valid-token" not in output
    assert "redacted.example.test" not in output


@pytest.mark.parametrize(
    "statuses,expected_message",
    [
        ((200, 401, 200), "missing token returned 200"),
        ((401, 200, 200), "invalid token returned 200"),
        ((401, 401, 403), "valid token returned 403"),
    ],
)
def test_authorization_failures_are_reported(
    verifier,
    monkeypatch,
    statuses,
    expected_message,
):
    responses = iter(statuses * len(verifier.ROUTES))
    monkeypatch.setattr(
        verifier,
        "request_status",
        lambda *args, **kwargs: next(responses),
    )

    failures = verifier.verify(
        "https://redacted.example.test",
        "secret-valid-token",
    )

    assert any(expected_message in failure for failure in failures)


def test_main_requires_token_without_printing_base_url(
    verifier,
    monkeypatch,
    capsys,
):
    monkeypatch.delenv("TST06_ID_TOKEN", raising=False)
    monkeypatch.setattr(
        verifier.sys,
        "argv",
        [
            "verify_authorisation.py",
            "--base-url",
            "https://secret-api.example.test",
        ],
    )

    assert verifier.main() == 2

    captured = capsys.readouterr()
    assert "TST06_ID_TOKEN is required." in captured.err
    assert "secret-api.example.test" not in captured.out
    assert "secret-api.example.test" not in captured.err