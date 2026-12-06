"""TST-07: acceptance tests for the browser-visible SC-1 observer.

scripts/observe_sc1_browser.py stops the SC-1 clock on the rendered dashboard
instead of on the GET /patients response, which closes the reading-to-screen
gap left by scripts/measure_sc1.py. These tests drive its pure parts with fake
DOM payloads and a fake page object: no browser, no network, no AWS, and
Playwright does not need to be installed. All data is synthetic.
"""
import importlib.util
import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "observe_sc1_browser.py"
MEASURE_SCRIPT = REPO_ROOT / "scripts" / "measure_sc1.py"

API_URL = "https://api.example.invalid"
SITE_URL = "https://dashboard.example.invalid"


@pytest.fixture(scope="module")
def observer():
    spec = importlib.util.spec_from_file_location("observe_sc1_browser", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["observe_sc1_browser"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def measure(observer):
    return observer.load_measure_module()


def card(patient_id="P001", timestamp="2026-12-05T14:22:03Z", heart_rate="72 bpm"):
    return {
        "patient_id": patient_id,
        "datetime_attribute": timestamp,
        "fields": {
            "Device": f"DEV-{patient_id}-01",
            "Status": "Normal",
            "Device connection": "Connected",
            "Last reading (UTC)": timestamp,
            "Heart rate": heart_rate,
            "SpO2": "98%",
            "Temperature": "36.7 °C",
            "Systolic BP": "118 mmHg",
            "Diastolic BP": "76 mmHg",
        },
    }


# --- reading the rendered card ---------------------------------------------

@pytest.mark.parametrize("text,expected", [
    ("72 bpm", 72), (" 72 bpm ", 72), ("105 bpm", 105), ("-1 bpm", -1),
    ("72", None), ("bpm", None), ("72.5 bpm", None), ("—", None), ("", None),
    (None, None), (72, None),
])
def test_parse_heart_rate_only_accepts_the_rendered_bpm_format(observer, text, expected):
    assert observer.parse_heart_rate(text) == expected


def test_cards_become_the_patient_shape_the_visibility_check_expects(observer):
    patients = observer.cards_to_patients([card(), card("P002", heart_rate="81 bpm")])
    assert patients == [
        {"patient_id": "P001", "latest_reading_at": "2026-12-05T14:22:03Z", "heart_rate": 72},
        {"patient_id": "P002", "latest_reading_at": "2026-12-05T14:22:03Z", "heart_rate": 81},
    ]


def test_an_empty_or_malformed_dom_yields_no_visible_patient(observer):
    assert observer.cards_to_patients([]) == []
    assert observer.cards_to_patients(None) == []
    assert observer.cards_to_patients(["not a card"]) == []
    blank = observer.cards_to_patients([{"patient_id": "P001", "fields": {}}])
    assert blank == [{"patient_id": "P001", "latest_reading_at": None, "heart_rate": None}]


def test_the_rendered_card_satisfies_the_shared_visibility_check(observer, measure):
    reading = {"patient_id": "P001", "timestamp": "2026-12-05T14:22:03Z", "heart_rate": 72}
    visible = observer.cards_to_patients([card()])
    assert measure.reading_visible(visible, reading)

    stale = observer.cards_to_patients([card(timestamp="2026-12-05T14:21:59Z")])
    assert not measure.reading_visible(stale, reading)
    other_rate = observer.cards_to_patients([card(heart_rate="71 bpm")])
    assert not measure.reading_visible(other_rate, reading)
    other_patient = observer.cards_to_patients([card("P002")])
    assert not measure.reading_visible(other_patient, reading)


# --- polling the live page --------------------------------------------------

class FakePage:
    def __init__(self, result=None, raises=None):
        self.result = result
        self.raises = raises
        self.calls = []

    def evaluate(self, script):
        self.calls.append(("evaluate", script))
        if self.raises is not None:
            raise self.raises
        return self.result

    def goto(self, url, **kwargs):
        self.calls.append(("goto", url))

    def wait_for_selector(self, selector, **kwargs):
        self.calls.append(("wait_for_selector", selector))

    def fill(self, selector, value):
        self.calls.append(("fill", selector, value))

    def click(self, selector):
        self.calls.append(("click", selector))


def test_read_dom_returns_the_patients_rendered_on_screen(observer):
    page = FakePage(result=[card()])
    assert observer.read_dom(page) == [
        {"patient_id": "P001", "latest_reading_at": "2026-12-05T14:22:03Z", "heart_rate": 72}
    ]


def test_a_browser_failure_becomes_an_error_the_trial_loop_tolerates(observer, measure):
    class BrowserError(Exception):
        pass

    page = FakePage(raises=BrowserError("target closed"))
    with pytest.raises(ValueError):
        observer.read_dom(page)
    # run_trial only swallows these, so a browser hiccup must arrive as one.
    assert ValueError in measure._POLL_ERRORS


def test_read_dom_never_leaks_the_browser_error_text(observer):
    page = FakePage(raises=RuntimeError("token=secret-value"))
    with pytest.raises(ValueError) as caught:
        observer.read_dom(page)
    assert "secret-value" not in str(caught.value)


def test_sign_in_uses_the_dashboard_login_fields_and_waits_for_a_card(observer):
    page = FakePage(result=[])
    observer.sign_in(page, SITE_URL, "demo@example.com", "placeholder-password")
    assert page.calls == [
        ("goto", SITE_URL),
        ("wait_for_selector", "input[name='email']"),
        ("fill", "input[name='email']", "demo@example.com"),
        ("fill", "input[name='password']", "placeholder-password"),
        ("click", "button[type='submit']"),
        ("wait_for_selector", "article.patient-card"),
    ]


# --- arguments --------------------------------------------------------------

def test_parse_args_defaults(observer):
    args = observer.parse_args(["--api-url", API_URL, "--site-url", SITE_URL])
    assert (args.trials, args.patient, args.headed) == (20, "P001", False)


@pytest.mark.parametrize("argv", [
    ["--api-url", API_URL],
    ["--site-url", SITE_URL],
    ["--api-url", "http://example.com", "--site-url", SITE_URL],
    ["--api-url", API_URL, "--site-url", "http://example.com"],
    ["--api-url", API_URL, "--site-url", SITE_URL, "--trials", "0"],
    ["--api-url", API_URL, "--site-url", SITE_URL, "--trials", "41"],
    ["--api-url", API_URL, "--site-url", SITE_URL, "--patient", "P009"],
])
def test_parse_args_rejects_invalid_values(observer, argv):
    with pytest.raises(SystemExit):
        observer.parse_args(argv)


# --- the report -------------------------------------------------------------

def visible_trial(trial, latency):
    return {
        "trial": trial, "patient_id": "P001", "heart_rate": 59 + trial,
        "reading_id": "r-" + f"{trial:032x}", "timestamp": "2026-12-05T14:22:03Z",
        "t0_utc": "2026-12-05T14:22:03.100000Z", "post_done_s": 0.25,
        "visible_utc": "2026-12-05T14:22:05.200000Z", "latency_s": latency,
        "polls": 21, "status": "visible", "error": None,
    }


def test_report_names_the_browser_observation_point_and_the_signed_route(observer, measure):
    trials = [visible_trial(1, 2.1), visible_trial(2, 3.4)]
    report = observer.format_report(
        measure, trials, measure.summarize(trials), "dashboard.example.invalid"
    )
    assert "rendered dashboard" in report
    assert "signed POST /readings" in report
    assert "dashboard.example.invalid" in report
    assert "DOM is sampled every 0.1 s" in report
    assert "browser paint after the dom update" in report.lower()
    for trial in trials:
        assert f"trial={trial['trial']}" in report
        assert f"latency_s={trial['latency_s']}" in report


def test_report_says_met_only_when_every_trial_is_under_the_target(observer, measure):
    good = [visible_trial(1, 2.1), visible_trial(2, 4.9)]
    bad = [visible_trial(1, 2.1), visible_trial(2, 5.1)]
    good_report = observer.format_report(measure, good, measure.summarize(good), "host")
    bad_report = observer.format_report(measure, bad, measure.summarize(bad), "host")
    assert "reading-to-screen path was met" in good_report
    assert "reading-to-screen path was not met" in bad_report


def test_report_counts_a_timeout_against_the_target(observer, measure):
    timed_out = dict(visible_trial(2, 2.0), status="timeout", latency_s=None,
                     visible_utc=None, error="GET /patients request failed")
    trials = [visible_trial(1, 2.1), timed_out]
    report = observer.format_report(measure, trials, measure.summarize(trials), "host")
    assert "1 of 2 trials under 5 s." in report
    assert "reading-to-screen path was not met" in report


def test_the_target_matches_the_shared_sc1_target(observer, measure):
    assert measure.TARGET_SECONDS == 5.0
    assert observer.DOM_POLL_SECONDS < measure.TARGET_SECONDS


# --- committed-file hygiene -------------------------------------------------

def test_script_contains_no_account_ids_urls_or_tokens():
    text = SCRIPT.read_text(encoding="utf-8")
    assert not re.search(r"\b\d{12}\b", text)
    assert not re.search(r"https://[a-z0-9]{8,}\.(execute-api|cloudfront)\b", text)
    assert not re.search(r"us-east-1_[A-Za-z0-9]+", text)
    assert "eyJ" not in text


def test_script_never_prints_the_sign_in_password():
    """A print may name the environment variable, never pass the value."""
    text = SCRIPT.read_text(encoding="utf-8")
    for line in text.splitlines():
        if "print(" not in line:
            continue
        outside_strings = re.sub(r"(\"[^\"]*\")|('[^']*')", "", line)
        assert "password" not in outside_strings.lower()
        assert "token" not in outside_strings.lower()


def test_the_observer_reuses_the_measurement_harness_instead_of_copying_it(observer):
    assert MEASURE_SCRIPT.is_file()
    text = SCRIPT.read_text(encoding="utf-8")
    assert "measure_sc1.py" in text
    for reused in ("run_trial", "summarize", "MIN_SPACING_SECONDS", "TIMEOUT_SECONDS"):
        assert f"measure.{reused}" in text or f"measure_sc1" in text
    # The trial mechanics must not be reimplemented here.
    assert "def run_trial" not in text
    assert "def summarize" not in text
