"""Acceptance tests for WEB-06: active alert panel sorted by severity then creation time.

The alerts client and the panel view model are plain ES modules and are executed
with Node (no npm packages, no network). The JSX wiring is checked statically,
because Node cannot import JSX and no renderer is available offline; the rendered
panel is exercised by the browser run recorded in
``docs/evidence/WEB-06-active-alert-panel.txt``.

Sources for the criteria, since no ``docs/tasks/`` spec file exists for this task:
``docs/architecture.md`` section 8 (WEB-06 row), section 2.3 (alerts item),
section 2.4 (severities), and ``docs/api.md`` (``GET /alerts``).
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC = REPO_ROOT / "frontend" / "src"
ALERTS_JS = SRC / "api" / "alerts.js"
ALERTS_VIEW_JS = SRC / "pages" / "alerts.js"
ACTIVE_ALERTS_JSX = SRC / "pages" / "ActiveAlerts.jsx"
PANEL_JSX = SRC / "components" / "AlertPanel.jsx"
APP_JSX = SRC / "App.jsx"
FRONTEND_README = REPO_ROOT / "frontend" / "README.md"

MISSING = "—"
ROW_FIELDS = {
    "alert_id", "patient_id", "rule", "severity", "status", "created_at",
    "acknowledged_by", "acknowledged_at",
}

# Files this task adds or changes; scoped to this task's own surface.
TASK_FILES = (ALERTS_JS, ALERTS_VIEW_JS, ACTIVE_ALERTS_JSX, PANEL_JSX, APP_JSX)
NEW_MODULES = (ALERTS_JS, ALERTS_VIEW_JS, ACTIVE_ALERTS_JSX, PANEL_JSX)


def read(path):
    return path.read_text(encoding="utf-8")


def run_node(module_path, body):
    """Import a module as `m`, run `body`, and return what it passes to done()."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not on PATH")
    assert module_path.is_file(), module_path
    script = (
        f"const m = await import({json.dumps(module_path.as_uri())});\n"
        "const done = (v) => process.stdout.write(JSON.stringify(v));\n"
        f"{body}\n"
    )
    result = subprocess.run(
        [node, "--input-type=module", "-"],
        input=script,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout, "the script finished without reporting a result"
    return json.loads(result.stdout)


def rows(alerts):
    """Run toAlertRows on a JSON-serialisable input."""
    return run_node(
        ALERTS_VIEW_JS,
        f"done(m.toAlertRows({json.dumps(alerts)}));",
    )


def alert(alert_id, severity="critical", created_at="2026-11-17T14:22:10Z", **overrides):
    item = {
        "alert_id": alert_id,
        "patient_id": "P002",
        "rule": "low_spo2",
        "severity": severity,
        "status": "active",
        "created_at": created_at,
        "acknowledged_by": None,
        "acknowledged_at": None,
        "resolved_at": None,
    }
    item.update(overrides)
    return item


def ids(result):
    return [row["alert_id"] for row in result]


# --- GET /alerts client (AC1, AC5) ---


def test_fetch_requests_active_alerts_without_caching():
    result = run_node(
        ALERTS_JS,
        """
        const calls = [];
        const signal = new AbortController().signal;
        const body = await m.fetchAlerts("https://api.example.test", {
          signal,
          fetchImpl: async (url, init) => {
            calls.push({
              url,
              method: init.method ?? "GET",
              cache: init.cache,
              sameSignal: init.signal === signal,
            });
            return { ok: true, status: 200, json: async () => [{ alert_id: "a-1" }] };
          },
        });
        done({ calls, body, active: m.ACTIVE_STATUS });
        """,
    )
    assert result["calls"] == [
        {
            "url": "https://api.example.test/alerts?status=active",
            "method": "GET",
            "cache": "no-store",
            "sameSignal": True,
        }
    ]
    assert result["body"] == [{"alert_id": "a-1"}]
    assert result["active"] == "active"


def test_fetch_sends_no_limit_so_the_documented_default_applies():
    result = run_node(
        ALERTS_JS,
        """
        let seen = null;
        await m.fetchAlerts("https://api.example.test", {
          fetchImpl: async (url) => {
            seen = url;
            return { ok: true, status: 200, json: async () => [] };
          },
        });
        done(seen);
        """,
    )
    assert "limit" not in result


def test_fetch_encodes_a_caller_supplied_status():
    result = run_node(
        ALERTS_JS,
        """
        const seen = [];
        for (const status of ["acknowledged", "a b&c"]) {
          await m.fetchAlerts("https://api.example.test", {
            status,
            fetchImpl: async (url) => {
              seen.push(url);
              return { ok: true, status: 200, json: async () => [] };
            },
          });
        }
        done(seen);
        """,
    )
    assert result == [
        "https://api.example.test/alerts?status=acknowledged",
        "https://api.example.test/alerts?status=a%20b%26c",
    ]


@pytest.mark.parametrize(
    "response",
    [
        '{ ok: false, status: 500, json: async () => ({ error: { code: "INTERNAL_ERROR" } }) }',
        "{ ok: false, status: 401, json: async () => [] }",
        "{ ok: false, status: 403, json: async () => [] }",
        "{ ok: true, status: 200, json: async () => ({}) }",
        "{ ok: true, status: 200, json: async () => null }",
        '{ ok: true, status: 200, json: async () => { throw new SyntaxError("x"); } }',
    ],
)
def test_fetch_rejects_unusable_responses(response):
    result = run_node(
        ALERTS_JS,
        f"""
        let rejected = false;
        try {{
          await m.fetchAlerts("https://api.example.test", {{
            fetchImpl: async () => ({response}),
          }});
        }} catch {{
          rejected = true;
        }}
        done(rejected);
        """,
    )
    assert result is True


# --- Severity and timestamp contract (AC2, AC4) ---


def test_severity_order_is_critical_then_warning():
    result = run_node(ALERTS_VIEW_JS, "done(m.SEVERITY_ORDER);")
    assert result == ["critical", "warning"]


@pytest.mark.parametrize(
    "value,matches",
    [
        ("2026-11-17T14:22:10Z", True),
        ("2026-11-17T14:22:03Z", True),
        ("2026-11-17T14:22:10.500Z", False),
        ("2026-11-17T14:22:10+00:00", False),
        ("2026-11-17 14:22:10Z", False),
        ("2026-11-17T14:22:10", False),
        ("", False),
        # Shaped like the wire format but not a real UTC instant.
        ("2026-99-99T99:99:99Z", False),
        ("2026-13-01T00:00:00Z", False),
        ("2026-00-17T14:22:10Z", False),
        ("2026-11-32T14:22:10Z", False),
        ("2026-11-00T14:22:10Z", False),
        ("2026-11-17T24:00:00Z", False),
        ("2026-11-17T14:60:10Z", False),
        ("2026-11-17T14:22:60Z", False),
        ("2026-01-01T00:00:00Z", True),
        ("2026-12-31T23:59:59Z", True),
    ],
)
def test_timestamp_pattern_accepts_only_the_wire_format(value, matches):
    result = run_node(
        ALERTS_VIEW_JS,
        f"done(m.TIMESTAMP_PATTERN.test({json.dumps(value)}));",
    )
    assert result is matches


# --- Ordering (AC2) ---


def test_rows_are_sorted_by_severity_then_newest_first():
    result = rows(
        [
            alert("a-w-old", severity="warning", created_at="2026-11-17T14:00:00Z"),
            alert("a-c-old", severity="critical", created_at="2026-11-17T14:05:00Z"),
            alert("a-w-new", severity="warning", created_at="2026-11-17T14:30:00Z"),
            alert("a-c-new", severity="critical", created_at="2026-11-17T14:20:00Z"),
        ]
    )
    assert ids(result) == ["a-c-new", "a-c-old", "a-w-new", "a-w-old"]


def test_order_does_not_depend_on_the_order_of_the_response():
    items = [
        alert("a-w-old", severity="warning", created_at="2026-11-17T14:00:00Z"),
        alert("a-c-old", severity="critical", created_at="2026-11-17T14:05:00Z"),
        alert("a-w-new", severity="warning", created_at="2026-11-17T14:30:00Z"),
        alert("a-c-new", severity="critical", created_at="2026-11-17T14:20:00Z"),
    ]
    expected = ["a-c-new", "a-c-old", "a-w-new", "a-w-old"]
    for permutation in (
        list(reversed(items)),
        [items[2], items[0], items[3], items[1]],
        [items[1], items[3], items[0], items[2]],
    ):
        assert ids(rows(permutation)) == expected


def test_equal_creation_times_break_the_tie_on_alert_id():
    same = "2026-11-17T14:22:10Z"
    result = rows(
        [
            alert("a-ccc", created_at=same),
            alert("a-aaa", created_at=same),
            alert("a-bbb", created_at=same),
        ]
    )
    assert ids(result) == ["a-aaa", "a-bbb", "a-ccc"]


def test_unknown_severity_sorts_after_both_known_severities():
    result = rows(
        [
            alert("a-unknown", severity="catastrophic"),
            alert("a-warning", severity="warning"),
            alert("a-critical", severity="critical"),
            alert("a-missing", severity=None),
        ]
    )
    assert ids(result)[:2] == ["a-critical", "a-warning"]
    assert set(ids(result)[2:]) == {"a-unknown", "a-missing"}


def test_rows_without_a_usable_creation_time_sort_after_the_rest():
    result = rows(
        [
            alert("a-bad", created_at="not-a-timestamp"),
            alert("a-old", created_at="2026-11-17T13:00:00Z"),
            alert("a-none", created_at=None),
            alert("a-new", created_at="2026-11-17T15:00:00Z"),
        ]
    )
    assert ids(result)[:2] == ["a-new", "a-old"]
    assert set(ids(result)[2:]) == {"a-bad", "a-none"}


def test_an_impossible_timestamp_never_outranks_a_real_one():
    result = rows(
        [
            alert("a-impossible", created_at="2026-99-99T99:99:99Z"),
            alert("a-real", created_at="2026-11-17T14:22:10Z"),
        ]
    )
    assert ids(result) == ["a-real", "a-impossible"]
    assert result[1]["created_at"] == MISSING


def test_an_impossible_timestamp_never_wins_de_duplication():
    good = alert("a-dup", created_at="2026-11-17T14:22:10Z")
    impossible = alert("a-dup", created_at="2026-99-99T99:99:99Z")
    for pair in ([good, impossible], [impossible, good]):
        result = rows(pair)
        assert ids(result) == ["a-dup"]
        assert result[0]["created_at"] == "2026-11-17T14:22:10Z"


def test_duplicate_alert_ids_collapse_to_the_better_formed_entry():
    good = alert("a-dup", created_at="2026-11-17T14:22:10Z")
    poor = alert("a-dup", created_at=None, patient_id=None, rule=None)
    for pair in ([good, poor], [poor, good]):
        result = rows(pair)
        assert ids(result) == ["a-dup"]
        assert result[0]["created_at"] == "2026-11-17T14:22:10Z"
        assert result[0]["patient_id"] == "P002"


# --- Row contents (AC1, AC4, AC5) ---


def test_rows_carry_the_wire_fields_verbatim():
    result = rows([alert("a-5d21e9ab34cd56ef7890ab12cd34ef56")])
    assert len(result) == 1
    row = result[0]
    assert set(row) == ROW_FIELDS
    assert row["alert_id"] == "a-5d21e9ab34cd56ef7890ab12cd34ef56"
    assert row["patient_id"] == "P002"
    assert row["rule"] == "low_spo2"
    assert row["severity"] == "critical"
    assert row["status"] == "active"
    assert row["created_at"] == "2026-11-17T14:22:10Z"
    assert row["acknowledged_by"] == MISSING
    assert row["acknowledged_at"] == MISSING


def test_acknowledged_row_keeps_actor_and_utc_time():
    result = run_node(
        ALERTS_VIEW_JS,
        f'done(m.toAlertRows({json.dumps([alert("a-ack", status="acknowledged", acknowledged_by="user@example.com", acknowledged_at="2026-11-17T14:30:00Z")])}, "acknowledged"));',
    )
    assert result[0]["acknowledged_by"] == "user@example.com"
    assert result[0]["acknowledged_at"] == "2026-11-17T14:30:00Z"


def test_creation_time_is_never_converted_to_a_local_time():
    result = rows([alert("a-1", created_at="2026-11-17T14:22:10Z")])
    assert result[0]["created_at"] == "2026-11-17T14:22:10Z"


def test_missing_or_mistyped_fields_become_placeholders():
    result = rows(
        [
            {"alert_id": "a-1", "status": "active"},
            alert("a-2", patient_id=7, rule="", severity="   ", created_at=123),
        ]
    )
    assert set(ids(result)) == {"a-1", "a-2"}
    for row in result:
        assert row["status"] == "active"
        assert row["patient_id"] == MISSING
        assert row["rule"] == MISSING
        assert row["severity"] == MISSING
        assert row["created_at"] == MISSING


def test_unexpected_but_well_formed_values_stay_visible():
    result = rows([alert("a-1", patient_id="P404", rule="made_up_rule", severity="urgent")])
    assert result[0]["patient_id"] == "P404"
    assert result[0]["rule"] == "made_up_rule"
    assert result[0]["severity"] == "urgent"


@pytest.mark.parametrize("status", ["acknowledged", "resolved", "", None, "ACTIVE"])
def test_only_active_alerts_are_listed(status):
    assert rows([alert("a-1", status=status)]) == []


def test_malformed_items_never_become_rows():
    result = rows(
        [
            None,
            7,
            "a-1",
            [],
            {"status": "active"},
            {"alert_id": "", "status": "active"},
            {"alert_id": "   ", "status": "active"},
            {"alert_id": 42, "status": "active"},
            alert("a-real"),
        ]
    )
    assert ids(result) == ["a-real"]


@pytest.mark.parametrize("value", ["null", "undefined", '"[]"', "7", "({})"])
def test_a_response_that_is_not_an_array_yields_no_rows(value):
    result = run_node(ALERTS_VIEW_JS, f"done(m.toAlertRows({value}));")
    assert result == []


def test_a_later_response_drops_an_alert_that_has_gone():
    first = rows([alert("a-1"), alert("a-2", severity="warning")])
    assert ids(first) == ["a-1", "a-2"]
    second = rows([alert("a-2", severity="warning")])
    assert ids(second) == ["a-2"]


def test_unusable_active_alerts_are_counted_so_the_panel_can_say_so():
    counts = run_node(
        ALERTS_VIEW_JS,
        """
        const call = (input) => m.countUnusableAlerts(input);
        done({
          none: call([]),
          notAnArray: call(null),
          allGood: call([
            { alert_id: "a-1", status: "active" },
            { alert_id: "a-2", status: "active" },
          ]),
          blankId: call([{ alert_id: "   ", status: "active" }]),
          missingId: call([{ status: "active" }]),
          mistypedId: call([{ alert_id: 42, status: "active" }]),
          otherStatuses: call([
            { alert_id: "", status: "resolved" },
            { alert_id: "", status: "acknowledged" },
            null,
            7,
          ]),
          mixed: call([
            { alert_id: "a-1", status: "active" },
            { alert_id: "", status: "active" },
            { status: "active" },
          ]),
        });
        """,
    )
    assert counts == {
        "none": 0,
        "notAnArray": 0,
        "allGood": 0,
        "blankId": 1,
        "missingId": 1,
        "mistypedId": 1,
        "otherStatuses": 0,
        "mixed": 2,
    }


def test_the_view_model_uses_the_shared_placeholder():
    text = read(ALERTS_VIEW_JS)
    assert "MISSING_VALUE" in text
    assert "./overview.js" in text


# --- Wiring (AC1, AC3, AC5) ---


def test_app_mounts_the_alert_panel_alongside_the_overview():
    text = read(APP_JSX)
    assert "<ActiveAlerts" in text
    assert "<PatientOverview" in text
    assert re.search(r"<ActiveAlerts[^>]*apiBaseUrl=\{apiBaseUrl\}", text)
    assert "not configured" in text
    assert "<DisclaimerFooter" in text
    overview_at = text.index("<PatientOverview")
    # Narrowed by AUT-06, which adds an earlier "Sign-in is not configured."
    # message above the signed-in branch. Anchor on the API-base-URL fallback
    # itself so this still fails if the panel moves into that fallback.
    unconfigured_at = text.index("API base URL is not configured.")
    assert text.index("<ActiveAlerts") < unconfigured_at
    assert overview_at < unconfigured_at


def test_active_alerts_page_polls_with_the_shared_helper():
    text = read(ACTIVE_ALERTS_JSX)
    for name in ("startPolling", "fetchAlerts", "toAlertRows", "useEffect", "<AlertPanel"):
        assert name in text, name
    assert "../api/polling.js" in text
    assert "../api/alerts.js" in text
    assert re.search(r"\[\s*apiBaseUrl\b[^\]]*\]", text)
    assert "return startPolling" in text or re.search(r"return\s*\(?\s*stop", text)


def test_active_alerts_page_declares_no_cadence_of_its_own():
    text = read(ACTIVE_ALERTS_JSX)
    assert "setInterval" not in text
    assert "intervalMs" not in text
    assert "timeoutMs" not in text
    assert not re.search(r"setTimeout\([^\n]*,\s*\d+", text)


def test_active_alerts_page_reports_whether_a_response_has_arrived():
    text = read(ACTIVE_ALERTS_JSX)
    assert "loaded" in text
    assert re.search(r"loaded=\{[^}]*null[^}]*\}", text)


def test_panel_separates_no_data_yet_from_no_active_alerts():
    text = read(PANEL_JSX)
    assert "No active alerts" in text
    assert "loaded" in text
    waiting = re.findall(r">([^<>{}]*[Ww]aiting[^<>{}]*)<", text)
    assert waiting, "the panel needs a distinct message for a first load that has not arrived"


def test_panel_does_not_claim_an_empty_list_when_records_were_unusable():
    panel = read(PANEL_JSX)
    page = read(ACTIVE_ALERTS_JSX)
    assert "unusable" in panel
    assert "countUnusableAlerts" in page
    assert re.search(r"unusable=\{", page)
    # Three distinct one-line states: waiting, nothing active, nothing displayable.
    messages = set(re.findall(r">([^<>{}]*[a-z][^<>{}]*\.)<", panel))
    assert len(messages) >= 3, messages


def test_panel_renders_a_keyed_row_per_alert():
    text = read(PANEL_JSX)
    assert re.search(r"\.map\(", text)
    assert re.search(r"key=\{[^}]*alert_id", text)
    for field in ("severity", "patient_id", "rule", "created_at"):
        assert field in text, field


def test_panel_is_labelled_and_states_that_times_are_utc():
    text = read(PANEL_JSX)
    assert 'aria-label={title}' in text
    assert '"Active alerts"' in text
    assert "UTC" in text


def test_panel_delegates_per_row_controls_to_its_caller():
    text = read(PANEL_JSX)
    assert "renderAction(row)" in text
    assert "PATCH" not in text


def test_acknowledged_view_keeps_only_acknowledged_rows():
    result = run_node(
        ALERTS_VIEW_JS,
        f'done(m.toAlertRows({json.dumps([alert("a-active"), alert("a-ack", status="acknowledged")])}, "acknowledged"));',
    )
    assert [(row["alert_id"], row["status"]) for row in result] == [
        ("a-ack", "acknowledged"),
    ]


@pytest.mark.parametrize("action,status", [("acknowledge", "acknowledged"), ("resolve", "resolved")])
def test_alert_update_sends_only_the_action_with_the_current_token(action, status):
    result = run_node(
        ALERTS_JS,
        f"""
        const id = "a-" + "f".repeat(32);
        const action = {json.dumps(action)};
        const updated = {{ alert_id: id, status: {json.dumps(status)} }};
        let request;
        const result = await m.updateAlert("https://api.example.test", id, action, {{
          getIdToken: async () => "fixture-token",
          fetchImpl: async (url, init) => {{
            request = {{ url, ...init }};
            return {{ ok: true, json: async () => updated }};
          }},
        }});
        done({{ request, result }});
        """,
    )
    alert_id = "a-" + "f" * 32
    assert result["request"] == {
        "url": f"https://api.example.test/alerts/{alert_id}",
        "method": "PATCH",
        "headers": {"Content-Type": "application/json", "Authorization": "Bearer fixture-token"},
        "body": json.dumps({"action": action}, separators=(",", ":")),
    }
    assert result["result"] == {"alert_id": alert_id, "status": status}


def test_alert_update_rejects_missing_sign_in_before_sending():
    result = run_node(
        ALERTS_JS,
        """
        let sent = false;
        let rejected = false;
        try {
          await m.updateAlert("https://api.example.test", "a-" + "f".repeat(32), "resolve", {
            getIdToken: async () => null,
            fetchImpl: async () => { sent = true; },
          });
        } catch { rejected = true; }
        done({ sent, rejected });
        """,
    )
    assert result == {"sent": False, "rejected": True}


# --- Project rules (AC4, AC6) ---


def test_no_local_time_conversion_anywhere_in_this_task():
    for path in NEW_MODULES:
        text = read(path)
        assert "toLocale" not in text, path
        assert "getTimezoneOffset" not in text, path
        assert "toTimeString" not in text, path
        assert "toDateString" not in text, path


def test_refresh_never_reloads_the_page():
    for path in TASK_FILES:
        text = read(path)
        assert "location.reload" not in text, path
        assert 'http-equiv="refresh"' not in text, path


def test_this_task_adds_no_npm_dependency():
    allowed_bare = {"react"}
    for path in NEW_MODULES:
        for specifier in re.findall(r"""from\s+["']([^"']+)["']""", read(path)):
            if specifier.startswith("."):
                continue
            assert specifier in allowed_bare, (path, specifier)


IDENTIFIER_PATTERNS = (
    r"\b\d{12}\b",
    r"execute-api\.[a-z0-9-]+\.amazonaws\.com",
    r"us-east-1_[A-Za-z0-9]+",
    r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b",
)


def test_this_task_commits_no_account_or_pool_identifier():
    paths = list(TASK_FILES) + [
        FRONTEND_README,
        REPO_ROOT / "docs" / "evidence" / "WEB-06-active-alert-panel.txt",
        Path(__file__),
    ]
    for path in paths:
        if not path.is_file():
            continue
        text = read(path)
        for pattern in IDENTIFIER_PATTERNS:
            assert not re.search(pattern, text), (path, pattern)


def test_frontend_readme_describes_the_alert_panel():
    text = read(FRONTEND_README)
    assert "alert" in text.lower()
    assert "severity" in text.lower()
    assert "UTC" in text
