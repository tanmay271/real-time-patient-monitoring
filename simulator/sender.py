"""SIM-03: send simulator batches to POST /readings with SigV4 signing.

Only imported when --api-url is given, so the default stdout mode never loads
botocore. Credentials come from botocore's default chain (AWS_PROFILE,
--profile, environment, shared config) and are used only to sign; they are
never printed or logged. Summary lines carry counts and status only, never
patient values or identifiers.
"""
import http.client
import json
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

import botocore.session
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.exceptions import BotoCoreError, ClientError

SERVICE = "execute-api"
REGION = "us-east-1"
TIMEOUT_SECONDS = 5
MAX_RETRIES = 3
BACKOFF_SECONDS = (0.5, 1.0, 2.0)

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_urlopen = urllib.request.build_opener(_NoRedirect()).open
_sleep = time.sleep


@dataclass
class SendResult:
    ok: bool
    attempts: int
    status: int | None = None


def _load_credentials(profile):
    return botocore.session.Session(profile=profile).get_credentials()


def _sign(url, body, credentials):
    """Return SigV4 headers for a JSON POST. Re-sign per attempt: signatures expire."""
    request = AWSRequest(
        method="POST",
        url=url,
        data=body,
        headers={"Content-Type": "application/json"},
    )
    SigV4Auth(credentials.get_frozen_credentials(), SERVICE, REGION).add_auth(request)
    return dict(request.headers.items())


def _is_retryable(status):
    return status == 429 or status >= 500


def _envelope(raw):
    """Return (code, message) from the standard error envelope, else (None, None)."""
    try:
        error = json.loads(raw)["error"]
        code, message = error["code"], error["message"]
        if isinstance(code, str) and isinstance(message, str):
            return code, message
    except (ValueError, KeyError, TypeError):
        pass
    return None, None


def _success_line(label, raw):
    try:
        body = json.loads(raw)
        counts = " ".join(
            f"{key}={int(body[key])}" for key in ("accepted", "rejected", "duplicate")
        )
        return f"{label}: sent -> {counts}"
    except (ValueError, KeyError, TypeError):
        return f"{label}: sent (response was not in the expected format)"


def _failure_line(label, attempts, status, raw, reason):
    if reason is not None:  # exhausted retries on network error or timeout
        return f"{label}: failed after {attempts} attempts ({reason})"
    if status in (401, 403):
        return (
            f"{label}: request signing or permissions failed (HTTP {status}). "
            "Check your AWS credentials (AWS_PROFILE / --profile)."
        )
    if _is_retryable(status):
        return f"{label}: failed after {attempts} attempts (HTTP {status})"
    code, message = _envelope(raw)
    if code:
        return f"{label}: rejected by server (HTTP {status} {code}): {message}"
    return f"{label}: rejected by server (HTTP {status})"


def _readings_url(api_url):
    parts = urllib.parse.urlsplit(api_url)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username is not None
        or "?" in api_url
        or "#" in api_url
        or any(char.isspace() or ord(char) < 32 for char in api_url)
    ):
        raise ValueError("expected an HTTPS API base URL")
    # Accessing port validates its format and supported range.
    if parts.port == 0:
        raise ValueError("invalid port")
    return api_url.rstrip("/") + "/readings"


def send_batch(api_url, batch, batch_number, profile=None):
    label = f"batch {batch_number}"
    try:
        url = _readings_url(api_url)
    except ValueError:
        print(f"{label}: not sent, --api-url must be an HTTPS API base URL.")
        return SendResult(ok=False, attempts=0)
    try:
        credentials = _load_credentials(profile)
    except (BotoCoreError, ClientError, OSError):
        print(f"{label}: not sent, could not load AWS credentials. Check AWS_PROFILE or --profile.")
        return SendResult(ok=False, attempts=0)
    if credentials is None:
        print(
            f"{label}: not sent, no AWS credentials found. "
            "Set AWS_PROFILE, pass --profile, or configure AWS credentials."
        )
        return SendResult(ok=False, attempts=0)

    body = json.dumps(batch).encode("utf-8")
    attempts = 0
    while True:
        attempts += 1
        try:
            headers = _sign(url, body, credentials)
        except (BotoCoreError, ClientError, OSError):
            print(f"{label}: not sent, could not sign with AWS credentials. Check AWS_PROFILE or --profile.")
            return SendResult(ok=False, attempts=attempts - 1)
        request = urllib.request.Request(url, data=body, headers=headers, method="POST")
        status, raw, reason = None, b"", None
        try:
            with _urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                print(_success_line(label, response.read()))
                return SendResult(ok=True, attempts=attempts, status=response.status)
        except urllib.error.HTTPError as err:
            status = err.code
            try:
                with err:
                    raw = err.read()
            except (http.client.HTTPException, OSError):
                raw = b""
        except (socket.timeout, TimeoutError):
            reason = "timeout"
        except (http.client.HTTPException, OSError):
            reason = "network error"

        retryable = reason is not None or _is_retryable(status)
        if retryable and attempts <= MAX_RETRIES:
            _sleep(BACKOFF_SECONDS[attempts - 1])
            continue
        print(_failure_line(label, attempts, status, raw, reason))
        return SendResult(ok=False, attempts=attempts, status=status)
