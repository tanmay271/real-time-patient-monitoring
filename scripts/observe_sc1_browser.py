"""Measure SC-1 to the pixel: synthetic reading -> value visible in a browser.

scripts/measure_sc1.py stops the clock on the GET /patients response that the
dashboard polls. This script stops it on the rendered DOM instead, so the
figure covers the whole reading-to-screen path: a SigV4-signed POST /readings,
the ingest Lambda, DynamoDB, the dashboard's own 3 s poll, React's re-render,
and the hosted bundle served by CloudFront.

The trial mechanics, the reading contract and the statistics are reused from
scripts/measure_sc1.py so both measurements report the same way.

Needs Playwright with its Chromium build:

    <python> -m pip install --user playwright
    <python> -m playwright install chromium

Sign-in credentials come from the environment (SC1_EMAIL, SC1_PASSWORD) and are
never printed. No URL, account identifier, pool identifier or token is written
in this file; all of them are arguments. All data is synthetic: patients are
P001, P002 and P003. This is a student project, not a medical device.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

import botocore.session
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.exceptions import BotoCoreError, ClientError

SCRIPT_DIR = Path(__file__).resolve().parent
DOM_POLL_SECONDS = 0.1
SIGN_IN_TIMEOUT_MS = 60_000
_PATIENTS = ("P001", "P002", "P003")

# The dashboard's own labels (frontend/src/pages/overview.js).
_LAST_READING_LABEL = "Last reading (UTC)"
_HEART_RATE_LABEL = "Heart rate"

_CARD_SCRIPT = """
() => Array.from(document.querySelectorAll('article.patient-card')).map((card) => {
  const fields = {};
  card.querySelectorAll('dl > div').forEach((row) => {
    const term = row.querySelector('dt');
    const value = row.querySelector('dd');
    if (term && value) fields[term.textContent.trim()] = value.textContent.trim();
  });
  const time = card.querySelector('time[datetime]');
  return {
    patient_id: card.querySelector('h2')?.textContent.trim() ?? null,
    datetime_attribute: time ? time.getAttribute('datetime') : null,
    fields,
  };
})
"""


def load_measure_module(script_dir=SCRIPT_DIR):
    """Load scripts/measure_sc1.py so its trial mechanics are reused, not copied."""
    path = Path(script_dir) / "measure_sc1.py"
    spec = importlib.util.spec_from_file_location("measure_sc1", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["measure_sc1"] = module
    spec.loader.exec_module(module)
    return module


def parse_heart_rate(text):
    """Return the integer bpm shown on a card, or None if it is not a number."""
    if not isinstance(text, str):
        return None
    match = re.fullmatch(r"\s*(-?\d+)\s*bpm\s*", text)
    return int(match.group(1)) if match else None


def cards_to_patients(cards):
    """Turn rendered cards into the patient shape reading_visible() expects.

    Only what is on screen is used: the <time> element's machine-readable
    timestamp and the heart-rate value as the browser painted it.
    """
    patients = []
    for card in cards or []:
        if not isinstance(card, dict):
            continue
        fields = card.get("fields") or {}
        patients.append({
            "patient_id": card.get("patient_id"),
            "latest_reading_at": card.get("datetime_attribute")
            or (fields.get(_LAST_READING_LABEL) or None),
            "heart_rate": parse_heart_rate(fields.get(_HEART_RATE_LABEL)),
        })
    return patients


def read_dom(page):
    """Read the cards from the live page, as a poll callable run_trial accepts."""
    try:
        cards = page.evaluate(_CARD_SCRIPT)
    except Exception as exc:  # Playwright raises its own error types.
        raise ValueError(f"could not read the dashboard DOM: {type(exc).__name__}") from None
    return cards_to_patients(cards)


def sign_in(page, site_url, email, password, timeout_ms=SIGN_IN_TIMEOUT_MS):
    """Open the hosted dashboard and sign in, leaving the overview on screen."""
    page.goto(site_url, wait_until="domcontentloaded", timeout=timeout_ms)
    page.wait_for_selector("input[name='email']", timeout=timeout_ms)
    page.fill("input[name='email']", email)
    page.fill("input[name='password']", password)
    page.click("button[type='submit']")
    page.wait_for_selector("article.patient-card", timeout=timeout_ms)


TRIAL_FIELDS = (
    "trial", "reading_id", "timestamp", "t0_utc", "post_done_s", "visible_utc",
    "latency_s", "polls", "status", "error",
)


def format_report(measure, trials, summary, site_host):
    """Report the browser run, reusing the per-trial line shape of measure_sc1.py."""
    lines = [
        f"SC-1 to the rendered dashboard (target < {measure.TARGET_SECONDS:g} s)",
        "Reading sent through: signed POST /readings on the HTTP API.",
        f"Observed in: a Chromium browser on the hosted dashboard at {site_host}.",
    ]
    for trial in trials:
        values = ("n/a" if trial[key] is None else trial[key] for key in TRIAL_FIELDS)
        lines.append(" ".join(f"{key}={value}" for key, value in zip(TRIAL_FIELDS, values)))

    stats = ", ".join(f"{key}={summary[key]}" for key in ("min", "median", "mean", "max", "p95"))
    verdict = "met" if summary["met"] else "not met"
    lines.extend([
        "",
        "Latency = time from T0 until the patient card in the browser shows this",
        "reading's timestamp and heart rate, minus T0 (monotonic seconds). The",
        "dashboard's own 3 s GET /patients poll and React's re-render are inside",
        f"the figure. The DOM is sampled every {DOM_POLL_SECONDS:g} s, so the reported",
        f"latency can overstate the true moment by up to {DOM_POLL_SECONDS:g} s.",
        "post_done_s is the elapsed time from T0 to the POST response.",
        "polls counts DOM samples, not dashboard requests.",
        f"Statistics in seconds over {summary['n_visible']} visible trials ({stats}).",
        "Nearest-rank p95 is the ceil(0.95 * visible trials)-th smallest visible latency.",
        f"{summary['n_under_target']} of {summary['n']} trials under {measure.TARGET_SECONDS:g} s.",
        f"SC-1 on the full reading-to-screen path was {verdict}.",
        "Not measured: browser paint after the DOM update.",
    ])
    return "\n".join(lines)


def parse_args(argv):
    parser = argparse.ArgumentParser(
        prog="observe_sc1_browser.py", description=__doc__, allow_abbrev=False
    )
    parser.add_argument("--api-url", required=True, help="HTTPS API base URL")
    parser.add_argument("--site-url", required=True, help="HTTPS dashboard URL")
    parser.add_argument("--profile", help="AWS credential profile")
    parser.add_argument("--trials", type=int, default=20, metavar="1-40",
                        help="number of trials (default 20)")
    parser.add_argument("--patient", choices=_PATIENTS, default="P001",
                        help="synthetic patient (default P001)")
    parser.add_argument("--headed", action="store_true",
                        help="show the browser window instead of running headless")
    parser.add_argument("--output", type=Path, help="path for a copy of the report")
    args = parser.parse_args(argv)
    if not 1 <= args.trials <= 40:
        parser.exit(2, "--trials must be between 1 and 40.\n")
    for name, value in (("--api-url", args.api_url), ("--site-url", args.site_url)):
        parts = urllib.parse.urlsplit(value)
        if (
            parts.scheme != "https"
            or not parts.hostname
            or parts.username is not None
            or "?" in value
            or "#" in value
            or any(char.isspace() or ord(char) < 32 for char in value)
        ):
            parser.exit(2, f"{name} must be an HTTPS URL.\n")
    return args


def main(argv=None):
    args = parse_args(argv)
    measure = load_measure_module()

    email = os.environ.get("SC1_EMAIL", "").strip()
    password = os.environ.get("SC1_PASSWORD", "")
    if not email or not password:
        print("Set SC1_EMAIL and SC1_PASSWORD for the dashboard sign-in.", file=sys.stderr)
        return 1

    try:
        credentials = botocore.session.Session(profile=args.profile).get_credentials()
    except (BotoCoreError, ClientError, OSError, ValueError):
        credentials = None
    if credentials is None:
        print("Could not load AWS credentials. Check the default credential chain or --profile.",
              file=sys.stderr)
        return 1

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("Playwright is not installed. See this script's module docstring.", file=sys.stderr)
        return 1

    readings_url = args.api_url.rstrip("/") + "/readings"
    opener = urllib.request.build_opener(measure._NoRedirect())

    def send_signed(reading):
        body = json.dumps({"readings": [reading]}).encode("utf-8")
        signed = AWSRequest(method="POST", url=readings_url, data=body,
                            headers={"Content-Type": "application/json"})
        SigV4Auth(credentials.get_frozen_credentials(), "execute-api", "us-east-1").add_auth(signed)
        request = urllib.request.Request(readings_url, data=body, method="POST",
                                         headers=dict(signed.headers.items()))
        return measure._read_json(opener, request)

    site_host = urllib.parse.urlsplit(args.site_url).hostname
    trials = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=not args.headed)
        try:
            page = browser.new_context(viewport={"width": 1440, "height": 900}).new_page()
            sign_in(page, args.site_url, email, password)
            for trial in range(1, args.trials + 1):
                if trials:
                    previous = datetime.fromisoformat(trials[-1]["timestamp"])
                    earliest = previous + timedelta(seconds=measure.MIN_SPACING_SECONDS)
                    while (remaining := (earliest - measure._utc_now()).total_seconds()) > 0:
                        time.sleep(remaining)
                trials.append(measure.run_trial(
                    trial=trial,
                    patient_id=args.patient,
                    heart_rate=59 + trial,
                    send=send_signed,
                    poll=lambda: read_dom(page),
                    poll_interval=DOM_POLL_SECONDS,
                    timeout=measure.TIMEOUT_SECONDS,
                ))
        finally:
            browser.close()

    summary = measure.summarize(trials)
    report = format_report(measure, trials, summary, site_host)
    print(report)
    if args.output is not None:
        try:
            args.output.write_text(report + "\n", encoding="utf-8")
        except (OSError, ValueError):
            print("Could not write the report to --output.", file=sys.stderr)
            return 1
    return 0 if summary["met"] else 1


if __name__ == "__main__":
    sys.exit(main())
