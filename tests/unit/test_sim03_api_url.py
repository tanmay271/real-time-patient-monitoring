"""Acceptance tests for SIM-03: --api-url mode with timeout, bounded retry, readable errors.

Imports simulator/sender.py and simulator/simulator.py directly off disk (no
package, matches the test_simulator.py convention). The HTTP layer, the
retry sleep and the credential lookup are all mocked: no network access, no
real AWS credentials, only fake static credentials for signing.
"""
import http.client
import importlib.util
import io
import json
import socket
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from botocore.credentials import Credentials
from botocore.exceptions import CredentialRetrievalError, ProfileNotFound

REPO_ROOT = Path(__file__).resolve().parents[2]
SIMULATOR_DIR = REPO_ROOT / "simulator"
SIMULATOR_PATH = SIMULATOR_DIR / "simulator.py"
SENDER_PATH = SIMULATOR_DIR / "sender.py"
REQUIREMENTS_PATH = SIMULATOR_DIR / "requirements.txt"

API_URL = "https://example-api.invalid"
FAKE_ACCESS_KEY = "AKIDEXAMPLE"
FAKE_SECRET_KEY = "fake-secret-not-real"
FAKE_CREDENTIALS = Credentials(FAKE_ACCESS_KEY, FAKE_SECRET_KEY)

BATCH = {
    "readings": [
        {
            "reading_id": "r-" + "a" * 32,
            "patient_id": "P001",
            "device_id": "DEV-P001-01",
            "timestamp": "2026-11-17T14:22:03Z",
            "heart_rate": 71,
            "spo2": 98,
            "temperature_c": 36.7,
            "systolic_bp": 118,
            "diastolic_bp": 76,
        }
    ]
}


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sender = _load("sender", SENDER_PATH)


class FakeResponse:
    def __init__(self, status=200, body=None):
        self.status = status
        self._body = json.dumps(
            body
            if body is not None
            else {"accepted": 1, "rejected": 0, "duplicate": 0, "errors": []}
        ).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def http_error(status, body=None, raw=None):
    payload = raw if raw is not None else json.dumps(body or {}).encode()
    return urllib.error.HTTPError(
        API_URL + "/readings", status, "err", {}, io.BytesIO(payload)
    )


@pytest.fixture
def harness(monkeypatch):
    """Patch sender's HTTP, sleep and credentials. Script outcomes via .outcomes."""

    class Harness:
        outcomes = []
        requests = []
        timeouts = []
        sleeps = []

    h = Harness()
    h.outcomes = []
    h.requests = []
    h.timeouts = []
    h.sleeps = []

    def fake_urlopen(request, timeout=None):
        h.requests.append(request)
        h.timeouts.append(timeout)
        outcome = h.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(sender, "_urlopen", fake_urlopen)
    monkeypatch.setattr(sender, "_sleep", h.sleeps.append)
    monkeypatch.setattr(sender, "_load_credentials", lambda profile: FAKE_CREDENTIALS)
    return h


def send(**kwargs):
    return sender.send_batch(API_URL, BATCH, 1, **kwargs)


def test_truncated_response_body_retries(harness):
    class TruncatedResponse(FakeResponse):
        def read(self):
            raise http.client.IncompleteRead(b"partial")

    harness.outcomes = [TruncatedResponse(), FakeResponse()]
    result = send()
    assert result.ok and result.attempts == 2
    assert harness.sleeps == [0.5]


def test_signed_post_does_not_follow_redirect(harness, monkeypatch, capsys):
    requests = []

    def redirect(_handler, request):
        requests.append(request)
        response = urllib.response.addinfourl(
            io.BytesIO(b""),
            {"location": "https://redirect.example.invalid/"},
            request.full_url,
            302,
        )
        response.msg = "Found"
        return response

    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", redirect)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), sender._NoRedirect())
    monkeypatch.setattr(sender, "_urlopen", opener.open)
    result = send()
    assert not result.ok and result.status == 302
    assert [request.get_method() for request in requests] == ["POST"]
    assert "HTTP 302" in capsys.readouterr().out


def test_unknown_profile_is_reported(harness, monkeypatch, capsys):
    def missing_profile(_profile):
        raise ProfileNotFound(profile="unavailable")

    monkeypatch.setattr(sender, "_load_credentials", missing_profile)
    result = send(profile="unavailable")
    assert not result.ok and result.attempts == 0
    assert not harness.requests
    assert "could not load AWS credentials" in capsys.readouterr().out


def test_credential_refresh_error_is_reported(harness, monkeypatch, capsys):
    def failed_refresh(*_args):
        raise CredentialRetrievalError(provider="test", error_msg="private detail")

    monkeypatch.setattr(sender, "_sign", failed_refresh)
    result = send()
    assert not result.ok and result.attempts == 0
    assert not harness.requests
    output = capsys.readouterr().out
    assert "could not sign with AWS credentials" in output
    assert "private detail" not in output


@pytest.mark.parametrize("api_url", ["relative-url", "https://host:bad", "http://host"])
def test_invalid_api_url_is_reported_before_signing(api_url, harness, capsys):
    result = sender.send_batch(api_url, BATCH, 1)
    assert not result.ok and result.attempts == 0
    assert not harness.requests
    assert "HTTPS API base URL" in capsys.readouterr().out


# --- signing ---------------------------------------------------------------


def test_request_is_sigv4_signed_for_execute_api_us_east_1(harness):
    harness.outcomes = [FakeResponse()]
    send()
    request = harness.requests[0]
    auth = request.get_header("Authorization")
    assert auth.startswith(f"AWS4-HMAC-SHA256 Credential={FAKE_ACCESS_KEY}/")
    assert "/us-east-1/execute-api/aws4_request" in auth
    assert "Signature=" in auth
    assert request.get_header("X-amz-date")


def test_request_is_post_to_readings_with_json_body(harness):
    harness.outcomes = [FakeResponse()]
    send()
    request = harness.requests[0]
    assert request.get_method() == "POST"
    assert request.full_url == API_URL + "/readings"
    assert request.get_header("Content-type") == "application/json"
    assert json.loads(request.data) == BATCH


def test_trailing_slash_on_api_url_does_not_double_up(harness):
    harness.outcomes = [FakeResponse()]
    sender.send_batch(API_URL + "/", BATCH, 1)
    assert harness.requests[0].full_url == API_URL + "/readings"


def test_each_attempt_is_signed_again(harness, monkeypatch):
    calls = []
    real_sign = sender._sign

    def counting_sign(*args, **kwargs):
        calls.append(1)
        return real_sign(*args, **kwargs)

    monkeypatch.setattr(sender, "_sign", counting_sign)
    harness.outcomes = [http_error(503), FakeResponse()]
    send()
    assert len(calls) == 2


def test_profile_is_passed_to_botocore_session(monkeypatch):
    seen = {}

    class FakeSession:
        def __init__(self, profile=None):
            seen["profile"] = profile

        def get_credentials(self):
            return FAKE_CREDENTIALS

    monkeypatch.setattr(sender.botocore.session, "Session", FakeSession)
    creds = sender._load_credentials("my-profile")
    assert seen["profile"] == "my-profile"
    assert creds is FAKE_CREDENTIALS


def test_missing_credentials_prints_readable_message_and_sends_nothing(
    harness, monkeypatch, capsys
):
    monkeypatch.setattr(sender, "_load_credentials", lambda profile: None)
    result = send()
    out = capsys.readouterr().out
    assert not result.ok
    assert harness.requests == []
    assert "credentials" in out.lower()
    assert "Traceback" not in out


def test_credentials_never_appear_in_output(harness, capsys):
    harness.outcomes = [http_error(403, {"error": {"code": "FORBIDDEN", "message": "permission denied"}})]
    send()
    captured = capsys.readouterr()
    text = captured.out + captured.err
    assert FAKE_SECRET_KEY not in text
    assert FAKE_ACCESS_KEY not in text
    assert "Signature=" not in text


# --- timeout ---------------------------------------------------------------


def test_http_timeout_is_five_seconds(harness):
    harness.outcomes = [FakeResponse()]
    send()
    assert harness.timeouts == [5]


# --- retry policy ----------------------------------------------------------


def test_retries_timeout_then_503_then_success(harness):
    harness.outcomes = [socket.timeout("timed out"), http_error(503), FakeResponse()]
    result = send()
    assert result.ok
    assert result.attempts == 3
    assert len(harness.requests) == 3


def test_retries_network_error(harness):
    harness.outcomes = [urllib.error.URLError("connection refused"), FakeResponse()]
    result = send()
    assert result.ok
    assert result.attempts == 2


def test_retries_429_throttling(harness):
    harness.outcomes = [http_error(429), http_error(429), FakeResponse()]
    result = send()
    assert result.ok
    assert result.attempts == 3


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_retries_5xx(harness, status):
    harness.outcomes = [http_error(status), FakeResponse()]
    result = send()
    assert result.ok
    assert result.attempts == 2


def test_gives_up_after_three_retries_four_attempts(harness, capsys):
    harness.outcomes = [http_error(503) for _ in range(4)]
    result = send()
    out = capsys.readouterr().out
    assert not result.ok
    assert result.attempts == 4
    assert len(harness.requests) == 4
    assert "4 attempts" in out
    assert "503" in out


def test_backoff_between_retries_is_increasing_and_bounded(harness):
    harness.outcomes = [http_error(503) for _ in range(4)]
    send()
    assert len(harness.sleeps) == 3
    assert harness.sleeps == sorted(harness.sleeps)
    assert harness.sleeps[0] > 0
    assert all(s <= 5 for s in harness.sleeps)


def test_no_sleep_after_success_or_final_failure(harness):
    harness.outcomes = [FakeResponse()]
    send()
    assert harness.sleeps == []


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
def test_4xx_is_never_retried(harness, status):
    harness.outcomes = [http_error(status), FakeResponse()]
    result = send()
    assert not result.ok
    assert result.attempts == 1
    assert len(harness.requests) == 1
    assert harness.sleeps == []


# --- readable output -------------------------------------------------------


def test_success_prints_one_summary_line_with_counts(harness, capsys):
    harness.outcomes = [
        FakeResponse(body={"accepted": 2, "rejected": 1, "duplicate": 0, "errors": []})
    ]
    send()
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 1
    assert "accepted=2" in lines[0]
    assert "rejected=1" in lines[0]
    assert "duplicate=0" in lines[0]


def test_400_envelope_message_is_shown(harness, capsys):
    harness.outcomes = [
        http_error(400, {"error": {"code": "INVALID_BATCH", "message": "readings must contain between 1 and 50 items"}})
    ]
    send()
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 1
    assert "400" in lines[0]
    assert "INVALID_BATCH" in lines[0]
    assert "readings must contain between 1 and 50 items" in lines[0]


@pytest.mark.parametrize("status", [401, 403])
def test_auth_failure_says_signing_or_permissions_and_suggests_credentials(
    harness, capsys, status
):
    harness.outcomes = [http_error(status, {"message": "Forbidden"})]
    send()
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 1
    text = lines[0].lower()
    assert str(status) in text
    assert "signing" in text and "permissions" in text
    assert "aws credentials" in text


def test_non_envelope_body_falls_back_to_status_code(harness, capsys):
    harness.outcomes = [http_error(400, raw=b"<html>not json</html>")]
    result = send()
    out = capsys.readouterr().out
    assert not result.ok
    assert "400" in out
    assert "<html>" not in out
    assert "Traceback" not in out


def test_non_envelope_json_body_falls_back_to_status_code(harness, capsys):
    harness.outcomes = [http_error(404, {"message": "Not Found"})]
    result = send()
    out = capsys.readouterr().out
    assert not result.ok
    assert "404" in out


def test_unparseable_success_body_does_not_raise(harness, capsys):
    ok = FakeResponse()
    ok._body = b"not json"
    harness.outcomes = [ok]
    result = send()
    assert result.ok
    assert "Traceback" not in capsys.readouterr().out


def test_network_failure_prints_readable_line_not_traceback(harness, capsys):
    harness.outcomes = [urllib.error.URLError("connection refused")] * 4
    result = send()
    captured = capsys.readouterr()
    assert not result.ok
    assert "Traceback" not in captured.out + captured.err
    assert "network" in captured.out.lower()


def test_timeout_failure_is_described_as_timeout(harness, capsys):
    harness.outcomes = [socket.timeout("timed out")] * 4
    send()
    assert "timeout" in capsys.readouterr().out.lower()


def test_summary_has_no_patient_values_or_ids(harness, capsys):
    harness.outcomes = [http_error(503) for _ in range(4)]
    send()
    out = capsys.readouterr().out
    for reading in BATCH["readings"]:
        assert reading["reading_id"] not in out
        assert reading["patient_id"] not in out
        assert reading["device_id"] not in out


def test_summary_line_includes_batch_number(harness, capsys):
    harness.outcomes = [FakeResponse()]
    sender.send_batch(API_URL, BATCH, 7)
    assert "7" in capsys.readouterr().out


# --- CLI wiring ------------------------------------------------------------


@pytest.fixture
def simulator_module(monkeypatch):
    monkeypatch.syspath_prepend(str(SIMULATOR_DIR))
    monkeypatch.setitem(sys.modules, "sender", sender)
    return _load("simulator_under_test", SIMULATOR_PATH)


@pytest.mark.parametrize("scenario", ["normal", "falling_oxygen"])
def test_api_url_flag_calls_sender_once_per_iteration(
    simulator_module, monkeypatch, capsys, scenario
):
    calls = []

    def fake_send(api_url, batch, batch_number, profile=None):
        calls.append((api_url, batch, batch_number, profile))

    monkeypatch.setattr(sender, "send_batch", fake_send)
    simulator_module.main(
        ["--api-url", API_URL, "--profile", "dev", "--scenario", scenario,
         "--iterations", "2", "--interval", "0"]
    )
    assert [c[0] for c in calls] == [API_URL, API_URL]
    assert [c[2] for c in calls] == [1, 2]
    assert all(c[3] == "dev" for c in calls)
    assert all(len(c[1]["readings"]) == 3 for c in calls)
    if scenario == "falling_oxygen":
        final_batch = calls[-1][1]["readings"]
        assert next(row["spo2"] for row in final_batch if row["patient_id"] == "P002") == 89
    assert capsys.readouterr().out == ""


def test_without_api_url_stdout_mode_is_unchanged(simulator_module, monkeypatch, capsys):
    monkeypatch.setattr(
        sender, "send_batch", lambda *a, **k: pytest.fail("sender must not be used")
    )
    simulator_module.main(["--iterations", "2", "--interval", "0"])
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 2
    for line in lines:
        assert len(json.loads(line)["readings"]) == 3


def test_default_path_does_not_load_botocore():
    code = (
        "import sys, runpy; "
        f"sys.argv = ['simulator.py', '--iterations', '1']; "
        f"runpy.run_path({str(SIMULATOR_PATH)!r}, run_name='__main__'); "
        "print('BOTOCORE_LOADED' if 'botocore' in sys.modules else 'BOTOCORE_ABSENT')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    assert result.stdout.strip().splitlines()[-1] == "BOTOCORE_ABSENT"


def test_requirements_lists_botocore():
    text = REQUIREMENTS_PATH.read_text(encoding="utf-8")
    assert "botocore" in text.lower()
