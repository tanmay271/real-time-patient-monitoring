"""Acceptance tests for WEB-01: Vite React scaffold and API base URL from env.

Static checks plus the behaviour of the base URL reader, executed with plain
Node. No npm packages and no network access are needed; the production build is
exercised by the frontend job in CI.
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
CONFIG_PATH = SRC / "api" / "config.js"
FOOTER_PATH = SRC / "components" / "DisclaimerFooter.jsx"

PLACEHOLDER_URL = "https://{api-id}.execute-api.us-east-1.amazonaws.com"


def read(path):
    return path.read_text(encoding="utf-8")


def collapsed(path):
    return " ".join(read(path).split())


def package_json():
    return json.loads(read(FRONTEND / "package.json"))


def is_ignored(relative_path):
    result = subprocess.run(
        ["git", "check-ignore", "--quiet", "--no-index", relative_path],
        cwd=REPO_ROOT,
        capture_output=True,
    )
    assert result.returncode in (0, 1), result.stderr
    return result.returncode == 0


# --- Vite + React 18 scaffold ---


def test_package_declares_react_18_and_vite():
    package = package_json()
    assert package["type"] == "module"
    assert package["private"] is True
    assert re.match(r"^\^?18\.", package["dependencies"]["react"])
    assert re.match(r"^\^?18\.", package["dependencies"]["react-dom"])
    # Narrowed by AUT-06, which adds the Cognito auth dependency. WEB-01's point
    # is that React 18 is pinned and that the scaffold carries no extra runtime
    # dependency of its own, not that the list can never grow.
    assert {"react", "react-dom"} <= set(package["dependencies"])
    assert set(package["devDependencies"]) == {"vite", "@vitejs/plugin-react"}


def test_package_scripts():
    scripts = package_json()["scripts"]
    assert scripts["dev"] == "vite"
    assert scripts["build"] == "vite build"
    assert scripts["preview"] == "vite preview"


def test_lockfile_is_committed_and_resolves_react_18():
    lock = json.loads(read(FRONTEND / "package-lock.json"))
    packages = lock["packages"]
    assert packages["node_modules/react"]["version"].startswith("18.")
    assert packages["node_modules/react-dom"]["version"].startswith("18.")
    assert "node_modules/vite" in packages
    assert not is_ignored("frontend/package-lock.json")


def test_entry_files_are_wired():
    assert "/src/main.jsx" in read(FRONTEND / "index.html")
    main = read(SRC / "main.jsx")
    assert "createRoot" in main
    assert "App" in main
    assert (SRC / "App.jsx").is_file()
    config = read(FRONTEND / "vite.config.js")
    assert "@vitejs/plugin-react" in config
    assert re.search(r"port:\s*5173", config)
    assert re.search(r"strictPort:\s*true", config)


# --- API base URL from env ---


def test_client_reads_base_url_from_env():
    assert "import.meta.env.VITE_API_BASE_URL" in read(CONFIG_PATH)
    assert "getApiBaseUrl" in read(SRC / "App.jsx")


def test_no_literal_invoke_url_in_source():
    for path in SRC.rglob("*.js*"):
        assert "amazonaws.com" not in read(path), path


def resolve_all(values):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not on PATH")
    script = (
        f"const m = await import({json.dumps(CONFIG_PATH.as_uri())});\n"
        f"const values = {json.dumps(values)};\n"
        "process.stdout.write(JSON.stringify("
        "values.map((v) => m.resolveApiBaseUrl(v))));\n"
    )
    result = subprocess.run(
        [node, "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_valid_base_urls_are_normalised():
    values = [
        "https://api.example.test",
        "https://api.example.test/",
        "  https://api.example.test  ",
    ]
    assert resolve_all(values) == ["https://api.example.test"] * 3


@pytest.mark.parametrize(
    "value",
    [
        None,
        42,
        "",
        "   ",
        "api.example.test",
        "/patients",
        "http://api.example.test",
        "https:api.example.test",
        "https:/api.example.test",
        "https:\\api.example.test",
        "https://api.example.test/dead-end/..",
        "https://api.example.test/.",
        "https://@api.example.test",
        "ftp://api.example.test",
        "https://user:secret@api.example.test",
        "https://api.example.test/patients",
        "https://api.example.test?x=1",
        "https://api.example.test?",
        "https://api.example.test#top",
        "https://api.example.test#",
        PLACEHOLDER_URL,
    ],
)
def test_unusable_base_urls_resolve_to_null(value):
    assert resolve_all([value]) == [None]


# --- .env.example committed, .env ignored ---


def test_env_example_holds_only_the_placeholder():
    assignments = [
        line.strip()
        for line in read(FRONTEND / ".env.example").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    # Narrowed by AUT-06, which adds the two Cognito variables. WEB-01's point is
    # that its own variable is present as a placeholder and that no line in this
    # committed file carries a real value, not that it is the only line.
    assert f"VITE_API_BASE_URL={PLACEHOLDER_URL}" in assignments
    for assignment in assignments:
        name, _, value = assignment.partition("=")
        assert name.startswith("VITE_"), assignment
        assert "{" in value and "}" in value, assignment
    assert not is_ignored("frontend/.env.example")


@pytest.mark.parametrize(
    "path",
    [
        "frontend/.env",
        "frontend/.env.local",
        "frontend/.env.production",
        "frontend/node_modules/react/index.js",
        "frontend/dist/index.html",
    ],
)
def test_env_files_and_build_output_are_ignored(path):
    assert is_ignored(path)


# --- Node version and commands documented ---


def test_node_version_is_pinned():
    assert read(FRONTEND / ".nvmrc").strip() == "20"


@pytest.mark.parametrize(
    "phrase",
    [
        "Node 20",
        "npm ci",
        "npm run dev",
        "npm run build",
        "npm run preview",
        ".env.example",
        "VITE_API_BASE_URL",
        "aws s3 sync",
        "WEB-09",
    ],
)
def test_frontend_readme_documents_commands(phrase):
    assert phrase in read(FRONTEND / "README.md")


def test_root_readme_mentions_env_setup():
    text = read(REPO_ROOT / "README.md")
    assert "frontend/.env.example" in text or "frontend/README.md" in text


# --- Disclaimer footer ---


@pytest.mark.parametrize(
    "phrase",
    [
        "synthetic",
        "Patient IDs are invented",
        "no real or de-identified patient data",
        "educational prototype",
        "not a medical device",
        "not been validated",
        "project settings, not medical guidance",
    ],
)
def test_footer_states_the_disclaimer(phrase):
    assert phrase in collapsed(FOOTER_PATH)


def test_app_renders_the_footer():
    assert "<DisclaimerFooter" in read(SRC / "App.jsx")
