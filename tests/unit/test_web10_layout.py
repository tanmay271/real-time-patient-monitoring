"""Static checks for WEB-10: layout for the presentation laptop and projector.

Spec: docs/architecture.md section 8 (WEB-10, "checked on the actual
presentation hardware"). The rendered layout was measured in a browser at
1024x768, 1280x720, 1280x800, 1366x768 and 1920x1080 (see
docs/evidence/WEB-10-layout.txt). These tests pin the source decisions that
measurement depends on, so a later change cannot silently undo them.
"""

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
FRONTEND = REPO_ROOT / "frontend"
SRC = FRONTEND / "src"
STYLES = SRC / "styles.css"
APP_JSX = SRC / "App.jsx"
MAIN_JSX = SRC / "main.jsx"
PREVIEW_HTML = FRONTEND / "layout-preview.html"
PREVIEW_DIR = SRC / "preview"


def read(path):
    return path.read_text(encoding="utf-8")


def css_block(selector, text=None):
    """Return the declarations of the first rule whose selector is exactly `selector`."""
    text = read(STYLES) if text is None else text
    match = re.search(r"(?m)^\s*" + re.escape(selector) + r"\s*\{([^}]*)\}", text)
    assert match, f"no rule for {selector}"
    return match.group(1)


def media_block(condition):
    text = read(STYLES)
    start = text.index(f"@media ({condition})")
    depth = 0
    for index in range(text.index("{", start), len(text)):
        depth += {"{": 1, "}": -1}.get(text[index], 0)
        if depth == 0:
            return text[start:index + 1]
    raise AssertionError(f"unterminated @media ({condition})")


# --- the stylesheet is shipped ----------------------------------------------

def test_dashboard_imports_the_stylesheet():
    assert STYLES.is_file()
    assert 'import "./styles.css";' in read(MAIN_JSX)


def test_base_text_is_projector_sized():
    root = css_block(":root")
    assert "font-size: 112.5%" in root  # 18px from the 16px browser default


def test_page_width_is_capped_for_wide_screens():
    assert "max-width: 1600px" in css_block("main")


def test_no_horizontal_scroll_is_forced():
    assert not re.search(r"overflow(?:-x)?:\s*(?:scroll|auto)", read(STYLES))


# --- layout decisions ---------------------------------------------------------

def test_patient_cards_share_one_row_through_a_grid():
    block = css_block(".patient-overview")
    assert "display: grid" in block
    assert re.search(r"grid-template-columns:\s*repeat\(auto-fit,\s*minmax\(15rem,\s*1fr\)\)", block)


def test_trend_charts_are_two_per_row_and_one_on_narrow_windows():
    assert re.search(r"grid-template-columns:\s*repeat\(2,\s*minmax\(0,\s*1fr\)\)", css_block(".trend-charts"))
    narrow = media_block("max-width: 900px")
    assert re.search(r"\.trend-charts\s*\{[^}]*grid-template-columns:\s*1fr", narrow)


def test_reading_time_never_breaks_mid_value_on_narrow_cards():
    assert "white-space: nowrap" in css_block(".patient-card time")
    narrow = media_block("max-width: 1300px")
    assert ".patient-card dl > div:has(time)" in narrow


def test_session_bar_sits_on_the_heading_line():
    assert "position: absolute" in css_block(".session-bar")
    assert "width: fit-content" in css_block("h1")
    assert 'className="session-bar"' in read(APP_JSX)


def test_patients_and_alerts_come_before_the_trend_charts():
    text = read(APP_JSX)
    assert text.index("<PatientOverview") < text.index("<ActiveAlerts") < text.index("<PatientDetail")


def test_layout_hooks_are_on_the_components():
    assert 'className="patient-detail"' in read(SRC / "pages" / "PatientDetail.jsx")
    assert 'className="trend-charts"' in read(SRC / "pages" / "PatientDetail.jsx")
    assert 'className="alert-panel"' in read(SRC / "components" / "AlertPanel.jsx")


def test_visible_keyboard_focus():
    assert "outline: 3px solid" in css_block(":focus-visible")


def test_status_is_not_conveyed_by_colour_alone():
    # WEB-03: the stylesheet must not colour status labels instead of the
    # text-and-icon StatusLabel; no rule targets status by colour.
    assert not re.search(r"(critical|warning)[^{]*\{[^}]*(?:color|background)", read(STYLES), re.I)


# --- the layout preview is development-only -------------------------------------

def test_preview_page_loads_only_the_preview_entry():
    html = read(PREVIEW_HTML)
    assert '<script type="module" src="/src/preview/layoutPreview.jsx"></script>' in html
    assert "/src/main.jsx" not in html


def test_production_entry_never_imports_the_preview():
    for path in SRC.rglob("*.js*"):
        if PREVIEW_DIR in path.parents:
            continue
        assert "preview/" not in read(path), path
    assert "layout-preview" not in read(FRONTEND / "index.html")
    assert "rollupOptions" not in read(FRONTEND / "vite.config.js")


def test_preview_blocks_every_request_outside_its_fake_origin():
    data = read(PREVIEW_DIR / "previewData.js")
    assert 'PREVIEW_API_BASE_URL = "https://layout-preview.invalid"' in data
    assert "network access is disabled" in data
    assert "amazonaws.com" not in data


def test_preview_uses_only_synthetic_identities():
    for path in PREVIEW_DIR.iterdir():
        text = read(path)
        assert set(re.findall(r"[\w.+-]+@[\w-]+\.[\w.-]+", text)) <= {"operator@example.test"}, path
        assert not re.search(r"us-east-1_[A-Za-z0-9]{9}", text), path
        assert not re.search(r"\b\d{12}\b", text), path
