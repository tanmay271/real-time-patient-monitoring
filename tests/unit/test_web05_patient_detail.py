"""Acceptance tests for WEB-05: patient detail view with trend charts.

The reading client and the chart view model are pure modules, so they are
executed with plain Node (no npm packages, no network). The Recharts component
and the page wiring are checked statically; the real render is covered by the
frontend build in CI and by the run recorded in
``docs/evidence/WEB-05-patient-detail.txt``.

Spec sources: ``docs/architecture.md`` section 8 (the ``WEB-05`` row and note),
``docs/api.md`` (``GET /patients/{patient_id}/readings``) and
``docs/data-dictionary.md`` (the nine reading fields).
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
FRONTEND = REPO_ROOT / "frontend"
SRC = FRONTEND / "src"
READINGS_JS = SRC / "api" / "readings.js"
PATIENTS_JS = SRC / "api" / "patients.js"
POLLING_JS = SRC / "api" / "polling.js"
DETAIL_JS = SRC / "pages" / "detail.js"
DETAIL_JSX = SRC / "pages" / "PatientDetail.jsx"
TREND_JSX = SRC / "components" / "TrendChart.jsx"
APP_JSX = SRC / "App.jsx"
PACKAGE_JSON = FRONTEND / "package.json"
LOCKFILE = FRONTEND / "package-lock.json"
FRONTEND_README = FRONTEND / "README.md"
DATA_DICTIONARY = REPO_ROOT / "docs" / "data-dictionary.md"
ARCHITECTURE = REPO_ROOT / "docs" / "architecture.md"

BASE_URL = "https://api.example.test"
IDS = ["P001", "P002", "P003"]
CHART_KEYS = ["spo2", "heart_rate", "temperature_c", "blood_pressure"]
VITAL_FIELDS = [
    "spo2",
    "heart_rate",
    "temperature_c",
    "systolic_bp",
    "diastolic_bp",
]
# docs/api.md documents 100 as this route's default limit.
DOCUMENTED_DEFAULT_LIMIT = 100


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


def reading(patient_id="P001", index=0, **overrides):
    """One reading with every documented field inside its documented range."""
    item = {
        "reading_id": f"r-{index:032x}",
        "patient_id": patient_id,
        "device_id": f"DEV-{patient_id}-01",
        "timestamp": f"2026-11-17T14:22:{index % 60:02d}Z",
        "heart_rate": 72,
        "spo2": 98,
        "temperature_c": 36.7,
        "systolic_bp": 118,
        "diastolic_bp": 76,
    }
    item.update(overrides)
    return item


# A falling-oxygen run: SIM-02 drives P002 down to an abnormal SpO2 value.
FALLING_SPO2 = [98, 97, 96, 95, 94, 92, 90, 89, 87, 85]


def falling_oxygen_run():
    """Ten P002 readings, oldest first, with SpO2 declining."""
    return [
        reading(
            "P002",
            index=position,
            spo2=spo2,
            timestamp=f"2026-11-17T14:22:{position * 5:02d}Z",
        )
        for position, spo2 in enumerate(FALLING_SPO2)
    ]


def trend(readings, patient_id="P001"):
    return run_node(
        DETAIL_JS,
        f"done(m.toTrendCharts({json.dumps(readings)}, {json.dumps(patient_id)}));",
    )


def unusable_count(readings, patient_id="P001"):
    return run_node(
        DETAIL_JS,
        "done(m.countUnusableReadings("
        f"{json.dumps(readings)}, {json.dumps(patient_id)}));",
    )


def chart(result, key):
    matches = [item for item in result["charts"] if item["key"] == key]
    assert len(matches) == 1, f"{key} is not a single chart in {result['charts']}"
    return matches[0]


def values(result, key, field):
    return [point[field] for point in chart(result, key)["points"]]


# --- GET /patients/{patient_id}/readings client ---


def test_client_requests_the_documented_route_and_returns_the_array():
    body = [reading("P001", index=1), reading("P001", index=0)]
    result = run_node(
        READINGS_JS,
        f"""
        const calls = [];
        const signal = new AbortController().signal;
        const body = {json.dumps(body)};
        const returned = await m.fetchPatientReadings("{BASE_URL}", "P001", {{
          signal,
          fetchImpl: async (url, init) => {{
            calls.push({{
              url,
              method: init.method ?? "GET",
              cache: init.cache,
              sameSignal: init.signal === signal,
            }});
            return {{ ok: true, status: 200, json: async () => body }};
          }},
        }});
        done({{ calls, returned, limit: m.TREND_READING_LIMIT }});
        """,
    )
    assert result["calls"] == [
        {
            "url": f"{BASE_URL}/patients/P001/readings?limit={DOCUMENTED_DEFAULT_LIMIT}",
            "method": "GET",
            "cache": "no-store",
            "sameSignal": True,
        }
    ]
    assert result["returned"] == body
    assert result["limit"] == DOCUMENTED_DEFAULT_LIMIT


@pytest.mark.parametrize("patient_id", IDS)
def test_client_requests_the_patient_it_is_given(patient_id):
    result = run_node(
        READINGS_JS,
        f"""
        const calls = [];
        await m.fetchPatientReadings("{BASE_URL}", "{patient_id}", {{
          fetchImpl: async (url) => {{
            calls.push(url);
            return {{ ok: true, status: 200, json: async () => [] }};
          }},
        }});
        done(calls);
        """,
    )
    assert result == [
        f"{BASE_URL}/patients/{patient_id}/readings?limit={DOCUMENTED_DEFAULT_LIMIT}"
    ]


@pytest.mark.parametrize("limit", [1, 7, 500])
def test_client_sends_a_valid_explicit_limit(limit):
    result = run_node(
        READINGS_JS,
        f"""
        const calls = [];
        await m.fetchPatientReadings("{BASE_URL}", "P001", {{
          limit: {limit},
          fetchImpl: async (url) => {{
            calls.push(url);
            return {{ ok: true, status: 200, json: async () => [] }};
          }},
        }});
        done(calls);
        """,
    )
    assert result == [f"{BASE_URL}/patients/P001/readings?limit={limit}"]


# docs/api.md: limit is an integer 1-500 inclusive.
@pytest.mark.parametrize("limit", ["0", "-1", "501", "1.5", '"100"', "NaN", "null"])
def test_client_rejects_limits_the_route_calls_invalid(limit):
    result = run_node(
        READINGS_JS,
        f"""
        let calls = 0;
        let rejected = false;
        try {{
          await m.fetchPatientReadings("{BASE_URL}", "P001", {{
            limit: {limit},
            fetchImpl: async () => {{
              calls += 1;
              return {{ ok: true, status: 200, json: async () => [] }};
            }},
          }});
        }} catch {{
          rejected = true;
        }}
        done({{ rejected, calls }});
        """,
    )
    assert result == {"rejected": True, "calls": 0}


# The route documents P001, P002 and P003 as the only valid path values.
@pytest.mark.parametrize(
    "patient_id", ['"P999"', '""', '"p001"', '"P001/../P002"', "null", "undefined", "7"]
)
def test_client_rejects_an_unknown_patient_without_a_request(patient_id):
    result = run_node(
        READINGS_JS,
        f"""
        let calls = 0;
        let rejected = false;
        try {{
          await m.fetchPatientReadings("{BASE_URL}", {patient_id}, {{
            fetchImpl: async () => {{
              calls += 1;
              return {{ ok: true, status: 200, json: async () => [] }};
            }},
          }});
        }} catch {{
          rejected = true;
        }}
        done({{ rejected, calls }});
        """,
    )
    assert result == {"rejected": True, "calls": 0}


@pytest.mark.parametrize(
    "response",
    [
        '{ ok: false, status: 401, json: async () => ({ error: { code: "UNAUTHENTICATED" } }) }',
        '{ ok: false, status: 404, json: async () => ({ error: { code: "NOT_FOUND" } }) }',
        '{ ok: false, status: 500, json: async () => ({ error: { code: "INTERNAL_ERROR" } }) }',
        "{ ok: true, status: 200, json: async () => ({}) }",
        "{ ok: true, status: 200, json: async () => null }",
        '{ ok: true, status: 200, json: async () => { throw new SyntaxError("x"); } }',
    ],
)
def test_client_rejects_unusable_responses(response):
    result = run_node(
        READINGS_JS,
        f"""
        let rejected = false;
        try {{
          await m.fetchPatientReadings("{BASE_URL}", "P001", {{
            fetchImpl: async () => ({response}),
          }});
        }} catch {{
          rejected = true;
        }}
        done(rejected);
        """,
    )
    assert result is True


# --- The four trend charts ---


def test_four_charts_cover_spo2_heart_rate_temperature_and_blood_pressure():
    specs = run_node(DETAIL_JS, "done(m.TREND_CHARTS);")
    assert [spec["key"] for spec in specs] == CHART_KEYS
    assert {spec["key"]: spec["unit"] for spec in specs} == {
        "spo2": "%",
        "heart_rate": "bpm",
        "temperature_c": "°C",
        "blood_pressure": "mmHg",
    }
    assert [[series["field"] for series in spec["series"]] for spec in specs] == [
        ["spo2"],
        ["heart_rate"],
        ["temperature_c"],
        ["systolic_bp", "diastolic_bp"],
    ]
    for spec in specs:
        assert spec["label"]
        for series in spec["series"]:
            assert series["label"]


def test_charted_fields_are_data_dictionary_field_names():
    dictionary = read(DATA_DICTIONARY)
    for field in VITAL_FIELDS:
        assert re.search(rf"^\|\s*`{field}`\s*\|", dictionary, re.MULTILINE), field


def test_view_model_reuses_the_shared_patient_ids():
    text = read(DETAIL_JS)
    assert "PATIENT_IDS" in text
    assert "../api/patients.js" in text


def test_each_chart_carries_only_its_own_fields():
    result = trend([reading("P001", index=0)])
    expected = {
        "spo2": {"spo2"},
        "heart_rate": {"heart_rate"},
        "temperature_c": {"temperature_c"},
        "blood_pressure": {"systolic_bp", "diastolic_bp"},
    }
    for key, fields in expected.items():
        points = chart(result, key)["points"]
        assert len(points) == 1
        assert set(points[0]) == fields | {"timestamp", "time_label"}


def test_points_carry_the_full_utc_timestamp_and_a_time_label():
    result = trend([reading("P001", index=3)])
    point = chart(result, "spo2")["points"][0]
    assert point["timestamp"] == "2026-11-17T14:22:03Z"
    assert point["time_label"] == "14:22:03"


def test_view_model_formats_no_local_time():
    text = read(DETAIL_JS)
    assert "toLocale" not in text
    assert "getHours" not in text


# --- The falling-oxygen trend: the chart the live demo depends on ---


def test_a_falling_oxygen_run_plots_oldest_first_and_descending():
    newest_first = list(reversed(falling_oxygen_run()))
    result = trend(newest_first, "P002")

    assert result["patient_id"] == "P002"
    assert result["point_count"] == len(FALLING_SPO2)
    assert values(result, "spo2", "spo2") == FALLING_SPO2
    labels = [point["time_label"] for point in chart(result, "spo2")["points"]]
    assert labels == sorted(labels)
    assert labels[0] == "14:22:00"
    plotted = values(result, "spo2", "spo2")
    assert all(
        later < earlier for earlier, later in zip(plotted, plotted[1:])
    ), plotted
    assert plotted[-1] < plotted[0]


@pytest.mark.parametrize("order", ["oldest_first", "newest_first", "shuffled"])
def test_point_order_does_not_depend_on_response_order(order):
    run = falling_oxygen_run()
    if order == "newest_first":
        run = list(reversed(run))
    elif order == "shuffled":
        run = [run[4], run[0], run[9], run[2], run[7], run[1], run[8], run[3], run[6], run[5]]
    assert values(trend(run, "P002"), "spo2", "spo2") == FALLING_SPO2


def test_equal_timestamps_are_ordered_deterministically():
    same_time = [
        reading("P001", index=2, spo2=94, timestamp="2026-11-17T14:22:00Z"),
        reading("P001", index=1, spo2=95, timestamp="2026-11-17T14:22:00Z"),
        reading("P001", index=3, spo2=93, timestamp="2026-11-17T14:22:00Z"),
    ]
    first = values(trend(same_time), "spo2", "spo2")
    second = values(trend(list(reversed(same_time))), "spo2", "spo2")
    assert first == second
    assert sorted(first) == [93, 94, 95]


def test_blood_pressure_chart_plots_both_lines():
    readings = [
        reading("P001", index=0, systolic_bp=118, diastolic_bp=76),
        reading("P001", index=1, systolic_bp=130, diastolic_bp=82),
    ]
    result = trend(list(reversed(readings)))
    assert values(result, "blood_pressure", "systolic_bp") == [118, 130]
    assert values(result, "blood_pressure", "diastolic_bp") == [76, 82]


# --- Items that must never reach a chart ---


def test_another_patients_readings_never_reach_a_chart():
    readings = [reading("P002", index=0, spo2=90), reading("P001", index=1, spo2=97)]
    result = trend(readings, "P001")
    assert values(result, "spo2", "spo2") == [97]
    assert result["unusable_count"] == 1
    assert unusable_count(readings, "P001") == 1


def test_duplicate_reading_ids_are_plotted_once():
    readings = [
        reading("P001", index=1, spo2=97),
        reading("P001", index=1, spo2=50),
        reading("P001", index=2, spo2=96, timestamp="2026-11-17T14:22:09Z"),
    ]
    result = trend(readings)
    assert values(result, "spo2", "spo2") == [97, 96]
    assert result["point_count"] == 2


def test_an_unusable_duplicate_never_displaces_the_usable_reading():
    readings = [
        reading("P001", index=1, spo2=97),
        reading("P001", index=1, spo2=150),
    ]
    assert values(trend(readings), "spo2", "spo2") == [97]
    readings.reverse()
    assert values(trend(readings), "spo2", "spo2") == [97]


@pytest.mark.parametrize(
    "overrides",
    [
        {"reading_id": "r-not-hex"},
        {"reading_id": "8f3c1a2b9d4e4f1a8b6c2d9e0f1a2b3c"},
        {"reading_id": None},
        {"device_id": ""},
        {"device_id": 7},
        {"device_id": "DEV-P002-01"},
        {"device_id": "DEV-P001-1"},
        {"device_id": "DEV-P001-001"},
        {"device_id": "dev-P001-01"},
        {"device_id": "DEV-P001-01 "},
        {"patient_id": "P999"},
        {"timestamp": "2026-11-17T14:22:03"},
        {"timestamp": "2026-11-17 14:22:03Z"},
        {"timestamp": "2026-02-31T00:00:00Z"},
        {"timestamp": "2026-13-01T00:00:00Z"},
        {"timestamp": "2026-11-17T25:00:00Z"},
        {"timestamp": "2026-11-17T14:22:03.500Z"},
        {"heart_rate": 72.5},
        {"heart_rate": 29},
        {"heart_rate": 221},
        {"heart_rate": "72"},
        {"heart_rate": None},
        {"spo2": 49},
        {"spo2": 150},
        {"spo2": True},
        {"temperature_c": 33.9},
        {"temperature_c": 41.5},
        {"temperature_c": "36.7"},
        {"temperature_c": 36.75},
        {"temperature_c": 36.123},
        {"temperature_c": 34.05},
        {"systolic_bp": 69},
        {"systolic_bp": 201},
        {"diastolic_bp": 39},
        {"diastolic_bp": 121},
        {"diastolic_bp": 118},
        {"diastolic_bp": 119},
    ],
)
def test_readings_outside_the_data_dictionary_are_dropped_and_counted(overrides):
    bad = reading(index=0, **overrides)
    good = reading(index=1, spo2=97, timestamp="2026-11-17T14:22:09Z")
    result = trend([bad, good])
    assert values(result, "spo2", "spo2") == [97]
    assert result["point_count"] == 1
    assert result["unusable_count"] == 1
    assert unusable_count([bad, good]) == 1


@pytest.mark.parametrize(
    "overrides",
    [
        {"device_id": "DEV-P001-07"},
        {"device_id": "DEV-P001-99"},
        {"heart_rate": 30},
        {"heart_rate": 220},
        {"spo2": 50},
        {"spo2": 100},
        {"temperature_c": 34.0},
        {"temperature_c": 41.0},
        {"temperature_c": 37},
        {"systolic_bp": 200, "diastolic_bp": 120},
        {"systolic_bp": 71, "diastolic_bp": 40},
    ],
)
def test_readings_at_the_documented_edges_are_charted(overrides):
    """Every value the data dictionary calls valid reaches the charts.

    `temperature_c` is stored with exactly one decimal place, but a whole
    number of degrees arrives over the wire as a plain JSON number, so 37 and
    37.0 are the same value here and both are valid.
    """
    result = trend([reading(index=0, **overrides)])
    assert result["point_count"] == 1
    assert result["unusable_count"] == 0


def test_an_unknown_extra_field_does_not_drop_a_reading():
    """The nine documented fields are what a chart needs.

    A response item that carries every documented field plus something else is
    still a reading; rejecting it would break this view the moment another task
    adds a field to the route's response.
    """
    result = trend([reading(index=0, note="added by a later task")])
    assert result["point_count"] == 1
    assert result["unusable_count"] == 0


def test_a_duplicate_of_a_usable_reading_is_counted_as_dropped():
    """Every item that never reaches a chart is counted, duplicates included."""
    readings = [
        reading(index=1, spo2=97),
        reading(index=1, spo2=96),
        reading(index=2, spo2=95, timestamp="2026-11-17T14:22:09Z"),
    ]
    result = trend(readings)
    assert result["point_count"] == 2
    assert result["unusable_count"] == 1
    assert unusable_count(readings) == 1


@pytest.mark.parametrize("item", [None, 7, "P001", [], {}, True])
def test_items_that_are_not_reading_objects_are_dropped(item):
    good = reading("P001", index=1, spo2=97)
    result = trend([item, good])
    assert values(result, "spo2", "spo2") == [97]
    assert result["unusable_count"] == 1


def test_a_missing_vital_drops_the_whole_reading():
    for field in VITAL_FIELDS:
        incomplete = reading("P001", index=0)
        del incomplete[field]
        result = trend([incomplete])
        assert result["point_count"] == 0, field
        assert result["unusable_count"] == 1, field


@pytest.mark.parametrize("response", [None, [], {}, 7, "readings", True])
def test_a_missing_or_unusable_response_gives_four_empty_charts(response):
    result = trend(response)
    assert [item["key"] for item in result["charts"]] == CHART_KEYS
    assert all(item["points"] == [] for item in result["charts"])
    assert result["point_count"] == 0
    assert result["patient_id"] == "P001"
    assert unusable_count(response) == 0


# --- Chart component ---


def test_trend_chart_renders_a_recharts_line_chart():
    text = read(TREND_JSX)
    assert re.search(r'from\s+"recharts"', text)
    for name in (
        "ResponsiveContainer",
        "LineChart",
        "Line",
        "XAxis",
        "YAxis",
        "Tooltip",
        "Legend",
        "CartesianGrid",
    ):
        assert name in text, name


def test_trend_chart_plots_each_series_field_and_keys_it_separately():
    text = read(TREND_JSX)
    assert "dataKey={field}" in text
    assert "key={field}" in text
    assert "name={label}" in text
    assert "dot={false}" in text
    assert "strokeDasharray" in text
    assert re.search(r"series\s*\.map\(", text) or re.search(
        r"series\}\s*\.map\(", text
    )


def test_trend_chart_labels_the_axes_and_the_chart():
    text = read(TREND_JSX)
    assert 'dataKey="time_label"' in text
    assert "figcaption" in text
    assert "unit" in text
    assert "timestamp" in text


def test_trend_chart_states_when_there_is_nothing_to_chart():
    text = read(TREND_JSX)
    assert "points.length" in text
    assert "No readings" in text


# --- Page wiring ---


def test_detail_page_polls_the_selected_patient():
    text = read(DETAIL_JSX)
    for name in (
        "startPolling",
        "fetchPatientReadings",
        "toTrendCharts",
        "useEffect",
        "useState",
        "PATIENT_IDS",
    ):
        assert name in text, name
    assert "<TrendChart" in text
    assert re.search(r"fetchPatientReadings\(\s*apiBaseUrl\s*,\s*patientId", text)
    assert re.search(r"\[\s*apiBaseUrl\s*,\s*patientId\b[^\]]*\]", text)


def test_detail_page_lets_a_viewer_choose_one_of_the_three_patients():
    text = read(DETAIL_JSX)
    assert "<select" in text
    assert "onChange" in text
    assert "<option" in text
    assert re.search(r"PATIENT_IDS\s*\.map\(", text)
    assert "PATIENT_IDS[0]" in text
    assert "<label" in text


def test_detail_page_never_charts_the_previous_selections_response():
    """A selection change must not chart rows held from the previous request.

    The effect resets the held response, and what is charted is tied to the
    patient that response was fetched for, so no render in between can show
    another patient's row.
    """
    text = read(DETAIL_JSX)
    assert re.search(r"useEffect\(\(\)\s*=>\s*\{\s*set\w+\(\s*null\s*\)", text)
    assert re.search(r"patientId\s*===\s*patientId", text)


def test_app_mounts_the_detail_view_beside_the_overview():
    text = read(APP_JSX)
    assert "<PatientDetail" in text
    assert "<PatientOverview" in text
    assert "getApiBaseUrl" in text
    assert "not configured" in text
    assert "<DisclaimerFooter" in text


def test_the_detail_view_never_reloads_the_page():
    for path in (APP_JSX, DETAIL_JSX, TREND_JSX, DETAIL_JS, READINGS_JS):
        text = read(path)
        assert "location.reload" not in text, path
        assert 'http-equiv="refresh"' not in text, path


def test_detail_view_reuses_the_shared_poller_unchanged():
    assert "POLL_INTERVAL_MS" in read(POLLING_JS)
    assert "../api/polling.js" in read(DETAIL_JSX)
    assert "../api/readings.js" in read(DETAIL_JSX)


# --- Chart library and documentation ---


def test_recharts_is_a_declared_dependency():
    package = json.loads(read(PACKAGE_JSON))
    assert "recharts" in package["dependencies"]
    assert re.match(r"^\^?3\.", package["dependencies"]["recharts"])
    assert {"react", "react-dom"} <= set(package["dependencies"])


def test_recharts_is_resolved_in_the_committed_lockfile():
    assert "node_modules/recharts" in read(LOCKFILE)


def test_the_chart_library_is_no_longer_an_open_decision():
    """This task is the one the architecture names as settling the chart library."""
    text = read(ARCHITECTURE)
    assert "Chart library for trend views" not in text
    assert "Still undecided" in text


def test_frontend_readme_documents_the_detail_view():
    text = read(FRONTEND_README)
    assert "Recharts" in text
    assert "/readings" in text
    assert "detail" in text.lower()
    assert "educational prototype" in text.lower()
    assert "not medical guidance" in text.lower()
