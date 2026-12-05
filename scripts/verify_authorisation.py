"""Verify JWT authorization on all four deployed dashboard routes.

The API base URL is supplied as a command-line argument. The valid Cognito ID
token is read only from TST06_ID_TOKEN and is never printed.
"""

import argparse
import json
import os
import sys
from urllib.error import HTTPError
from urllib.request import Request, urlopen


ROUTES = (
    ("GET", "/patients", None),
    ("GET", "/patients/P001/readings", None),
    ("GET", "/alerts", None),
    (
        "PATCH",
        "/alerts/a-00000000000000000000000000000000",
        {"action": "acknowledge"},
    ),
)

REJECTED_STATUSES = {401, 403}


def request_status(base_url, method, path, token=None, body=None):
    """Send one request and return its HTTP status without exposing secrets."""
    payload = None if body is None else json.dumps(body).encode("utf-8")
    headers = {"Accept": "application/json"}

    if payload is not None:
        headers["Content-Type"] = "application/json"
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"

    request = Request(
        f"{base_url.rstrip('/')}{path}",
        data=payload,
        headers=headers,
        method=method,
    )

    try:
        with urlopen(request, timeout=20) as response:
            return response.status
    except HTTPError as error:
        return error.code


def verify(base_url, valid_token):
    """Run missing, invalid and valid-token checks for every dashboard route."""
    failures = []

    for method, path, body in ROUTES:
        missing = request_status(base_url, method, path, body=body)
        invalid = request_status(
            base_url,
            method,
            path,
            token="not-a-valid-jwt",
            body=body,
        )
        valid = request_status(
            base_url,
            method,
            path,
            token=valid_token,
            body=body,
        )

        print(
            f"{method} {path}: "
            f"missing={missing} invalid={invalid} valid={valid}"
        )

        if missing not in REJECTED_STATUSES:
            failures.append(f"{method} {path}: missing token returned {missing}")
        if invalid not in REJECTED_STATUSES:
            failures.append(f"{method} {path}: invalid token returned {invalid}")
        if valid in REJECTED_STATUSES:
            failures.append(f"{method} {path}: valid token returned {valid}")

    return failures


def main():
    parser = argparse.ArgumentParser(
        description="Verify JWT authorization on the deployed dashboard routes."
    )
    parser.add_argument(
        "--base-url",
        required=True,
        help="Deployed ApiBaseUrl stack output.",
    )
    args = parser.parse_args()

    valid_token = os.environ.get("TST06_ID_TOKEN")
    if not valid_token:
        print("TST06_ID_TOKEN is required.", file=sys.stderr)
        return 2

    failures = verify(args.base_url, valid_token)

    if failures:
        for failure in failures:
            print(f"FAIL: {failure}", file=sys.stderr)
        return 1

    print("PASS: all 12 authorization checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
