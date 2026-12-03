"""Acceptance tests for AUT-06: React login and logout flow.

Criteria come from `docs/architecture.md` section 8 ("Login required to view the
dashboard; logout clears the session. No token or password in Git history."),
`docs/api.md` (bearer JWT on the dashboard routes, and the `email` claim as the
alert actor) and `AGENTS.md` (Amplify auth module only; region `us-east-1`;
never commit a pool or client identifier).

Mechanism follows `test_web02_patient_overview.py`: the dependency-free `.js`
modules are executed with plain Node, and the JSX wiring plus the committed
files are checked as text. The Python test job never runs `npm ci`, so no test
here imports a module that reaches `aws-amplify`.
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

AUTH_CONFIG_JS = SRC / "auth" / "config.js"
SESSION_JS = SRC / "auth" / "session.js"
AMPLIFY_JS = SRC / "auth" / "amplify.js"
AUTH_PROVIDER_JSX = SRC / "auth" / "AuthProvider.jsx"
LOGIN_FORM_JSX = SRC / "components" / "LoginForm.jsx"
SIGN_OUT_JSX = SRC / "components" / "SignOutButton.jsx"
APP_JSX = SRC / "App.jsx"
MAIN_JSX = SRC / "main.jsx"
PATIENTS_JS = SRC / "api" / "patients.js"
OVERVIEW_JSX = SRC / "pages" / "PatientOverview.jsx"

POOL_ID_VAR = "VITE_COGNITO_USER_POOL_ID"
CLIENT_ID_VAR = "VITE_COGNITO_USER_POOL_CLIENT_ID"

# A syntactically valid, entirely invented pool id, used only as test input.
# It is not a real pool: `docs/architecture.md` forbids committing a real one.
SAMPLE_POOL_ID = "us-east-1_" + ("A" * 9)
SAMPLE_CLIENT_ID = "b" * 26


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


# A fake adapter plus a settle helper, shared by the session-store tests.
HARNESS = """
const flush = () => new Promise((resolve) => setImmediate(resolve));
async function settle(n = 6) {
  for (let i = 0; i < n; i++) await flush();
}
function makeAdapter(overrides = {}) {
  const calls = [];
  const adapter = {
    getSession: async () => null,
    signIn: async () => ({ isSignedIn: true }),
    signOut: async () => {},
    ...overrides,
  };
  const wrapped = {};
  for (const key of Object.keys(adapter)) {
    wrapped[key] = (...args) => {
      calls.push(key);
      return adapter[key](...args);
    };
  }
  return { adapter: wrapped, calls };
}
const explodingAdapter = {
  getSession: async () => {
    throw new Error("adapter must not be called");
  },
  signIn: async () => {
    throw new Error("adapter must not be called");
  },
  signOut: async () => {
    throw new Error("adapter must not be called");
  },
};
const CONFIG = { userPoolId: "POOL", userPoolClientId: "CLIENT" };
"""


def run_session(body):
    return run_node(SESSION_JS, HARNESS + body)


# --------------------------------------------------------------------------
# AC10 - the Cognito environment values are validated by shape
# --------------------------------------------------------------------------


def test_auth_config_reads_the_two_cognito_variables_from_env():
    text = read(AUTH_CONFIG_JS)
    assert f"import.meta.env.{POOL_ID_VAR}" in text
    assert f"import.meta.env.{CLIENT_ID_VAR}" in text


def test_auth_config_module_has_no_imports():
    # Executed under bare Node with no node_modules, so it must import nothing.
    assert not re.search(r"^\s*import\b", read(AUTH_CONFIG_JS), re.MULTILINE)


def test_well_formed_values_resolve_to_the_trimmed_pair():
    result = run_node(
        AUTH_CONFIG_JS,
        f"""
        done(m.resolveAuthConfig({{
          {POOL_ID_VAR}: "  {SAMPLE_POOL_ID}  ",
          {CLIENT_ID_VAR}: "  {SAMPLE_CLIENT_ID}  ",
        }}));
        """,
    )
    assert result == {
        "userPoolId": SAMPLE_POOL_ID,
        "userPoolClientId": SAMPLE_CLIENT_ID,
    }


@pytest.mark.parametrize(
    "pool_id,client_id",
    [
        # missing or blank
        (None, SAMPLE_CLIENT_ID),
        (SAMPLE_POOL_ID, None),
        ("", SAMPLE_CLIENT_ID),
        (SAMPLE_POOL_ID, ""),
        ("   ", SAMPLE_CLIENT_ID),
        (SAMPLE_POOL_ID, "   "),
        # the committed placeholders must never be accepted as real values
        ("{user-pool-id}", SAMPLE_CLIENT_ID),
        (SAMPLE_POOL_ID, "{app-client-id}"),
        # malformed pool id
        ("us-east-1", SAMPLE_CLIENT_ID),
        ("us-east-1_", SAMPLE_CLIENT_ID),
        ("useast1_" + "A" * 9, SAMPLE_CLIENT_ID),
        ("us-east-1_" + "A" * 9 + "!", SAMPLE_CLIENT_ID),
        ("us-east-1_" + "A" * 60, SAMPLE_CLIENT_ID),
        # AGENTS.md: region us-east-1, always
        ("us-west-2_" + "A" * 9, SAMPLE_CLIENT_ID),
        ("eu-west-1_" + "A" * 9, SAMPLE_CLIENT_ID),
        # malformed client id
        (SAMPLE_POOL_ID, "has space"),
        (SAMPLE_POOL_ID, "has-dash"),
        (SAMPLE_POOL_ID, "c" * 129),
    ],
)
def test_unusable_auth_config_resolves_to_null(pool_id, client_id):
    env = {}
    if pool_id is not None:
        env[POOL_ID_VAR] = pool_id
    if client_id is not None:
        env[CLIENT_ID_VAR] = client_id
    result = run_node(
        AUTH_CONFIG_JS,
        f"done(m.resolveAuthConfig({json.dumps(env)}));",
    )
    assert result is None


@pytest.mark.parametrize("value", ["null", "undefined", "42", "{}", '["x"]'])
def test_non_object_or_non_string_env_resolves_to_null(value):
    result = run_node(
        AUTH_CONFIG_JS,
        f"""
        done([
          m.resolveAuthConfig({value}),
          m.resolveAuthConfig({{ {POOL_ID_VAR}: {value}, {CLIENT_ID_VAR}: {value} }}),
        ]);
        """,
    )
    assert result == [None, None]


# --------------------------------------------------------------------------
# AC9 / AC10 - the store starts in a pending state, or unconfigured
# --------------------------------------------------------------------------


def test_session_module_has_no_imports():
    assert not re.search(r"^\s*import\b", read(SESSION_JS), re.MULTILINE)


def test_status_values_are_distinct():
    result = run_session("done(m.AUTH_STATUS);")
    assert set(result) == {"CHECKING", "SIGNED_OUT", "SIGNED_IN", "UNCONFIGURED"}
    assert len(set(result.values())) == 4


def test_a_configured_store_starts_checking_and_stays_until_restore_settles():
    result = run_session(
        """
        let release;
        const { adapter } = makeAdapter({
          getSession: () => new Promise((resolve) => { release = resolve; }),
        });
        const store = m.createAuthSession({ config: CONFIG, adapter });
        const atStart = store.getState().status;
        const restoring = store.restore();
        await settle();
        const whilePending = store.getState().status;
        release(null);
        await restoring;
        done({ atStart, whilePending, after: store.getState().status });
        """
    )
    assert result["atStart"] == "checking"
    assert result["whilePending"] == "checking"
    assert result["after"] == "signed-out"


def test_a_null_config_starts_unconfigured_and_never_touches_the_adapter():
    result = run_session(
        """
        const store = m.createAuthSession({ config: null, adapter: explodingAdapter });
        const atStart = store.getState().status;
        await store.restore();
        await store.signIn("a@example.test", "pw");
        done({ atStart, after: store.getState().status });
        """
    )
    assert result == {"atStart": "unconfigured", "after": "unconfigured"}


# --------------------------------------------------------------------------
# AC1 / AC2 / AC3 - restore, sign in, identity
# --------------------------------------------------------------------------


def test_no_session_leaves_the_store_signed_out():
    result = run_session(
        """
        const { adapter } = makeAdapter({ getSession: async () => null });
        const store = m.createAuthSession({ config: CONFIG, adapter });
        await store.restore();
        const s = store.getState();
        done({ status: s.status, email: s.email ?? null });
        """
    )
    assert result == {"status": "signed-out", "email": None}


def test_a_restore_failure_leaves_the_store_signed_out():
    result = run_session(
        """
        const { adapter } = makeAdapter({
          getSession: async () => { throw new Error("network"); },
        });
        const store = m.createAuthSession({ config: CONFIG, adapter });
        await store.restore();
        done(store.getState().status);
        """
    )
    assert result == "signed-out"


def test_an_existing_session_restores_signed_in_with_its_email():
    # A signed-in reload: the identity has to come from the restored session.
    result = run_session(
        """
        const { adapter } = makeAdapter({
          getSession: async () => ({ email: "demo@example.test", idToken: "tok" }),
        });
        const changes = [];
        const store = m.createAuthSession({
          config: CONFIG,
          adapter,
          onChange: (s) => changes.push(s.status),
        });
        await store.restore();
        const s = store.getState();
        done({ status: s.status, email: s.email, changes });
        """
    )
    assert result["status"] == "signed-in"
    assert result["email"] == "demo@example.test"
    assert "signed-in" in result["changes"]


def test_sign_in_signs_in_and_never_keeps_the_password():
    result = run_session(
        """
        // No session to restore, then a session once sign-in has succeeded.
        let session = null;
        const { adapter, calls } = makeAdapter({
          getSession: async () => session,
          signIn: async () => {
            session = { email: "demo@example.test", idToken: "tok" };
            return { isSignedIn: true };
          },
        });
        const store = m.createAuthSession({ config: CONFIG, adapter });
        await store.restore();
        const beforeStatus = store.getState().status;
        await store.signIn("demo@example.test", "sup3r-secret-pw");
        const s = store.getState();
        done({
          beforeStatus,
          status: s.status,
          email: s.email,
          error: s.errorMessage ?? null,
          stateText: JSON.stringify(s),
          calls,
        });
        """
    )
    assert result["beforeStatus"] == "signed-out"
    assert result["status"] == "signed-in"
    assert result["email"] == "demo@example.test"
    assert result["error"] is None
    assert "sup3r-secret-pw" not in result["stateText"]
    assert "signIn" in result["calls"]


def test_sign_in_reports_busy_while_in_flight():
    result = run_session(
        """
        let release;
        let session = null;
        const { adapter } = makeAdapter({
          signIn: () => new Promise((resolve) => { release = resolve; }),
          getSession: async () => session,
        });
        const store = m.createAuthSession({ config: CONFIG, adapter });
        await store.restore();
        const pending = store.signIn("demo@example.test", "pw");
        await settle();
        const during = store.getState().busy;
        session = { email: "demo@example.test", idToken: "tok" };
        release({ isSignedIn: true });
        await pending;
        done({ during, after: store.getState().busy });
        """
    )
    assert result["during"] is True
    assert result["after"] is False


# --------------------------------------------------------------------------
# AC6 - one message for every credential or account-state failure
# --------------------------------------------------------------------------

SHARED_FAILURE_NAMES = [
    "NotAuthorizedException",
    "UserNotFoundException",
    "UserNotConfirmedException",
    "PasswordResetRequiredException",
    # AWS documents this one as a per-user attempt limit ("Attempt limit
    # exceeded"), so a distinct message for it would signal that the account
    # exists. Only TooManyRequestsException, which is API request-rate
    # throttling and not user-specific, may say something different.
    "LimitExceededException",
]


def test_every_credential_or_account_state_failure_gives_the_same_message():
    result = run_session(
        f"""
        const names = {json.dumps(SHARED_FAILURE_NAMES)};
        const fromErrors = names.map((name) => {{
          const err = new Error("raw service detail");
          err.name = name;
          return m.describeSignInFailure(err);
        }});
        const fromNextStep = m.describeSignInFailure({{
          isSignedIn: false,
          nextStep: {{ signInStep: "CONFIRM_SIGN_IN_WITH_NEW_PASSWORD_REQUIRED" }},
        }});
        done({{ fromErrors, fromNextStep }});
        """
    )
    messages = set(result["fromErrors"]) | {result["fromNextStep"]}
    assert len(messages) == 1, f"account states are distinguishable: {messages}"
    assert result["fromErrors"][0].strip()


def test_rate_limiting_has_its_own_message_and_unknown_errors_are_generic():
    result = run_session(
        """
        const named = (name) => { const e = new Error("x"); e.name = name; return e; };
        done({
          credential: m.describeSignInFailure(named("NotAuthorizedException")),
          throttled: m.describeSignInFailure(named("TooManyRequestsException")),
          limited: m.describeSignInFailure(named("LimitExceededException")),
          unknown: m.describeSignInFailure(named("SomethingElseException")),
          bare: m.describeSignInFailure(undefined),
        });
        """
    )
    assert result["limited"] == result["credential"], (
        "a per-user attempt limit must not be distinguishable from a wrong password"
    )
    assert result["throttled"] != result["credential"]
    assert result["unknown"] == result["bare"]
    assert result["unknown"] != result["credential"]
    for message in result.values():
        assert message and message.strip()


def test_no_failure_message_leaks_service_detail():
    result = run_session(
        """
        const names = [
          "NotAuthorizedException", "UserNotFoundException", "UserNotConfirmedException",
          "PasswordResetRequiredException", "TooManyRequestsException",
          "LimitExceededException", "WhateverException",
        ];
        done(names.map((name) => {
          // No 12-digit number here: a real-looking account id in a committed
          // file is exactly what the no-secrets CI job exists to block.
          const e = new Error("arn:aws:cognito-idp:us-east-1:<account>:userpool/x");
          e.name = name;
          e.stack = "at someInternalFrame (file.js:1:1)";
          return m.describeSignInFailure(e);
        }));
        """
    )
    banned = (
        "arn:",
        "amazonaws",
        "userpool",
        "Exception",
        "at someInternalFrame",
        "undefined",
        "exist",
        "<account>",
    )
    for message in result:
        lowered = message.lower()
        for token in banned:
            assert token.lower() not in lowered, (token, message)


def test_a_failed_sign_in_stays_signed_out_and_shows_a_safe_message():
    result = run_session(
        """
        const { adapter } = makeAdapter({
          signIn: async () => {
            const e = new Error("Incorrect username or password.");
            e.name = "NotAuthorizedException";
            throw e;
          },
        });
        const store = m.createAuthSession({ config: CONFIG, adapter });
        await store.restore();
        await store.signIn("demo@example.test", "wrong");
        const s = store.getState();
        done({
          status: s.status,
          email: s.email ?? null,
          message: s.errorMessage,
          expected: m.describeSignInFailure({ name: "NotAuthorizedException" }),
          busy: s.busy,
        });
        """
    )
    assert result["status"] == "signed-out"
    assert result["email"] is None
    assert result["busy"] is False
    assert result["message"] == result["expected"]


def test_an_unhandled_next_step_does_not_sign_the_user_in():
    # An admin-created user with a temporary password lands here. AUT-06 does
    # not implement the change-password screen; AUT-05 owns the reset procedure.
    result = run_session(
        """
        const { adapter } = makeAdapter({
          signIn: async () => ({
            isSignedIn: false,
            nextStep: { signInStep: "CONFIRM_SIGN_IN_WITH_NEW_PASSWORD_REQUIRED" },
          }),
        });
        const store = m.createAuthSession({ config: CONFIG, adapter });
        await store.restore();
        await store.signIn("demo@example.test", "temp");
        const s = store.getState();
        done({ status: s.status, message: s.errorMessage });
        """
    )
    assert result["status"] == "signed-out"
    assert result["message"]


# --------------------------------------------------------------------------
# AC4 - sign-out clears the session
# --------------------------------------------------------------------------


def test_sign_out_clears_the_session_and_stops_handing_out_tokens():
    result = run_session(
        """
        const { adapter, calls } = makeAdapter({
          getSession: async () => ({ email: "demo@example.test", idToken: "tok" }),
        });
        const store = m.createAuthSession({ config: CONFIG, adapter });
        await store.restore();
        const signedIn = store.getState().status;
        await store.signOut();
        const s = store.getState();
        let tokenAfter = "unset";
        try {
          tokenAfter = (await store.getIdToken()) ?? null;
        } catch {
          tokenAfter = null;
        }
        done({
          signedIn,
          status: s.status,
          email: s.email ?? null,
          tokenAfter,
          signOutCalled: calls.includes("signOut"),
        });
        """
    )
    assert result["signedIn"] == "signed-in"
    assert result["status"] == "signed-out"
    assert result["email"] is None
    assert result["tokenAfter"] is None
    assert result["signOutCalled"] is True


def test_a_failing_sign_out_still_ends_signed_out():
    # A browser must never be left apparently signed in.
    result = run_session(
        """
        const { adapter } = makeAdapter({
          getSession: async () => ({ email: "demo@example.test", idToken: "tok" }),
          signOut: async () => { throw new Error("revoke failed"); },
        });
        const store = m.createAuthSession({ config: CONFIG, adapter });
        await store.restore();
        let threw = false;
        try {
          await store.signOut();
        } catch {
          threw = true;
        }
        const s = store.getState();
        done({ status: s.status, email: s.email ?? null, threw });
        """
    )
    assert result["status"] == "signed-out"
    assert result["email"] is None


def test_a_call_in_flight_across_a_sign_out_cannot_restore_the_session():
    result = run_session(
        """
        let release;
        const { adapter } = makeAdapter({
          getSession: () => new Promise((resolve) => { release = resolve; }),
        });
        const store = m.createAuthSession({ config: CONFIG, adapter });
        const restoring = store.restore();
        await settle();
        await store.signOut();
        release({ email: "demo@example.test", idToken: "tok" });
        await restoring;
        await settle();
        const s = store.getState();
        done({ status: s.status, email: s.email ?? null });
        """
    )
    assert result == {"status": "signed-out", "email": None}


# --------------------------------------------------------------------------
# AC11 - a session that ends while the dashboard is open
# --------------------------------------------------------------------------


def test_a_definitively_ended_session_returns_the_app_to_signed_out():
    result = run_session(
        """
        let session = { email: "demo@example.test", idToken: "tok" };
        const { adapter } = makeAdapter({ getSession: async () => session });
        const changes = [];
        const store = m.createAuthSession({
          config: CONFIG,
          adapter,
          onChange: (s) => changes.push(s.status),
        });
        await store.restore();
        const first = await store.getIdToken();
        session = null;              // refresh token expired or revoked
        let rejected = false;
        try {
          await store.getIdToken();
        } catch {
          rejected = true;
        }
        done({ first, rejected, status: store.getState().status, changes });
        """
    )
    assert result["first"] == "tok"
    assert result["rejected"] is True
    assert result["status"] == "signed-out"
    assert result["changes"][-1] == "signed-out"


def test_a_transient_token_failure_does_not_sign_the_user_out():
    result = run_session(
        """
        let fail = false;
        const { adapter } = makeAdapter({
          getSession: async () => {
            if (fail) throw new Error("service unavailable");
            return { email: "demo@example.test", idToken: "tok" };
          },
        });
        const store = m.createAuthSession({ config: CONFIG, adapter });
        await store.restore();
        fail = true;
        let rejected = false;
        try {
          await store.getIdToken();
        } catch {
          rejected = true;
        }
        const duringFailure = store.getState().status;
        fail = false;
        const recovered = await store.getIdToken();
        done({ rejected, duringFailure, recovered, status: store.getState().status });
        """
    )
    assert result["rejected"] is True
    assert result["duringFailure"] == "signed-in"
    assert result["recovered"] == "tok"
    assert result["status"] == "signed-in"


# --------------------------------------------------------------------------
# AC5 - the dashboard request carries the bearer token
# --------------------------------------------------------------------------


def test_fetch_patients_sends_the_bearer_token_when_a_token_source_is_given():
    result = run_node(
        PATIENTS_JS,
        """
        const calls = [];
        const body = await m.fetchPatients("https://api.example.test", {
          getIdToken: async () => "header.payload.signature",
          fetchImpl: async (url, init) => {
            calls.push({ url, headers: init.headers ?? null });
            return { ok: true, status: 200, json: async () => [] };
          },
        });
        done({ calls, body });
        """,
    )
    assert len(result["calls"]) == 1
    headers = result["calls"][0]["headers"]
    assert headers is not None, "no headers were sent"
    lowered = {key.lower(): value for key, value in headers.items()}
    assert lowered["authorization"] == "Bearer header.payload.signature"


def test_fetch_patients_sends_no_authorization_header_without_a_token_source():
    # Keeps WEB-02's existing call shape working unchanged.
    result = run_node(
        PATIENTS_JS,
        """
        const calls = [];
        await m.fetchPatients("https://api.example.test", {
          fetchImpl: async (url, init) => {
            calls.push(Object.keys(init.headers ?? {}).map((k) => k.toLowerCase()));
            return { ok: true, status: 200, json: async () => [] };
          },
        });
        done(calls);
        """,
    )
    assert len(result) == 1
    assert "authorization" not in result[0]


@pytest.mark.parametrize(
    "token_source",
    [
        "async () => null",
        "async () => undefined",
        'async () => ""',
        'async () => { throw new Error("session gone"); }',
    ],
)
def test_fetch_patients_makes_no_request_when_no_token_is_available(token_source):
    result = run_node(
        PATIENTS_JS,
        f"""
        let requested = false;
        let rejected = false;
        try {{
          await m.fetchPatients("https://api.example.test", {{
            getIdToken: {token_source},
            fetchImpl: async () => {{
              requested = true;
              return {{ ok: true, status: 200, json: async () => [] }};
            }},
          }});
        }} catch {{
          rejected = true;
        }}
        done({{ requested, rejected }});
        """,
    )
    assert result == {"requested": False, "rejected": True}


def test_the_overview_forwards_the_token_source_to_every_request():
    text = read(OVERVIEW_JSX)
    assert "getIdToken" in text
    assert re.search(r"fetchPatients\([^)]*getIdToken", text, re.DOTALL), text


def test_the_app_passes_the_token_source_from_the_session():
    text = read(APP_JSX)
    assert "getIdToken" in text
    assert "useAuth" in text


# --------------------------------------------------------------------------
# AC5 / AC3 - the Amplify adapter reads the ID token, not the access token
# --------------------------------------------------------------------------


def test_the_adapter_uses_the_id_token_and_not_the_access_token():
    text = read(AMPLIFY_JS)
    assert "idToken" in text
    assert "accessToken" not in text, (
        "a Cognito access token carries no email claim; docs/api.md line 313 "
        "requires the email claim"
    )


def test_the_adapter_reads_the_identity_from_the_id_token_claims():
    text = read(AMPLIFY_JS)
    assert "payload" in text
    assert "email" in text
    assert "cognito:username" in text
    assert "sub" in text
    assert "getCurrentUser" not in text, (
        "getCurrentUser carries no email, and with UsernameAttributes: [email] "
        "its username is a generated id"
    )


def test_the_adapter_fetches_a_session_per_call_rather_than_caching_a_token():
    text = read(AMPLIFY_JS)
    assert "fetchAuthSession" in text
    assert not re.search(
        r"^(let|var)\s+\w*([Tt]oken|[Ss]ession)\w*\s*=", text, re.MULTILINE
    ), "a module-level token cache would serve a stale token after a refresh"


# --------------------------------------------------------------------------
# AC8 - Amplify auth module only
# --------------------------------------------------------------------------


def test_amplify_is_a_declared_dependency():
    package = json.loads(read(FRONTEND / "package.json"))
    assert "aws-amplify" in package["dependencies"]


@pytest.mark.parametrize(
    "forbidden",
    [
        "amazon-cognito-identity-js",
        "oidc-client-ts",
        "react-oidc-context",
        "@aws-amplify/ui-react",
        "@aws-amplify/auth",
        "aws-sdk",
        "@aws-sdk/client-cognito-identity-provider",
    ],
)
def test_no_other_auth_library_is_declared(forbidden):
    package = json.loads(read(FRONTEND / "package.json"))
    declared = set(package.get("dependencies", {})) | set(
        package.get("devDependencies", {})
    )
    assert forbidden not in declared


def test_the_lockfile_is_in_step_with_the_manifest():
    # CI runs `npm ci`, which fails outright if these disagree.
    lock = json.loads(read(FRONTEND / "package-lock.json"))
    package = json.loads(read(FRONTEND / "package.json"))
    assert lock["packages"][""]["dependencies"] == package["dependencies"]
    assert "node_modules/aws-amplify" in lock["packages"]


def test_only_the_adapter_module_imports_amplify():
    offenders = []
    for path in SRC.rglob("*.js*"):
        if "aws-amplify" in read(path) and path != AMPLIFY_JS:
            offenders.append(str(path.relative_to(SRC)))
    assert offenders == [], offenders


def test_the_adapter_imports_only_the_auth_module_and_the_configurator():
    text = read(AMPLIFY_JS)
    specifiers = set(re.findall(r"""from\s+["']([^"']+)["']""", text))
    assert specifiers == {"aws-amplify", "aws-amplify/auth"}, specifiers
    imported = set(re.findall(r"\b(signIn|signOut|fetchAuthSession|Amplify)\b", text))
    assert {"signIn", "signOut", "fetchAuthSession", "Amplify"} <= imported


def test_amplify_is_configured_from_the_resolved_config_and_skipped_without_one():
    text = read(AMPLIFY_JS)
    assert "Amplify.configure" in text
    assert "userPoolId" in text
    assert "userPoolClientId" in text
    assert "Cognito" in text
    # The call must sit behind a guard, not run with a null config.
    call = text.index("Amplify.configure")
    guard = re.search(r"if\s*\(\s*!\s*\w+\s*\)", text[:call])
    assert guard, "Amplify.configure is not guarded against a missing config"


def test_the_entry_point_configures_auth_and_provides_the_session():
    text = read(MAIN_JSX)
    assert "configureAmplifyAuth" in text
    assert "getAuthConfig" in text
    assert "AuthProvider" in text


# --------------------------------------------------------------------------
# AC1 / AC3 / AC9 / AC10 / AC12 - the rendered gate
# --------------------------------------------------------------------------


def test_the_app_gates_the_dashboard_behind_the_session():
    text = read(APP_JSX)
    assert "useAuth" in text
    assert "<LoginForm" in text
    assert "<PatientOverview" in text
    # The overview is the only component that polls the API, so it must sit
    # inside the signed-in branch and nowhere else. Checking only that it comes
    # after the login form would still pass if it were moved out of the branch
    # altogether.
    marker = "AUTH_STATUS.SIGNED_IN"
    assert marker in text
    before, _, after = text.partition(marker)
    assert "<PatientOverview" not in before, (
        "the dashboard is rendered before the signed-in branch is entered"
    )
    assert "<PatientOverview" in after
    assert "<LoginForm" in before or "<LoginForm" in text.split(marker)[0], text
    assert text.index("<LoginForm") < text.index("<PatientOverview"), (
        "the dashboard must be reachable only from the signed-in branch"
    )
    assert "<SignOutButton" in text
    assert "DisclaimerFooter" in text


def test_the_app_has_a_distinct_branch_for_every_status():
    text = read(APP_JSX)
    for status in ("CHECKING", "SIGNED_OUT", "SIGNED_IN", "UNCONFIGURED"):
        assert status in text, status


def test_the_app_keeps_the_api_base_url_gate():
    # WEB-01 and WEB-02 both assert these; AUT-06 nests them, never drops them.
    text = read(APP_JSX)
    assert "getApiBaseUrl" in text
    assert "not configured" in text
    assert "apiBaseUrl" in text


def test_the_app_tells_the_user_when_sign_in_is_not_configured():
    text = read(APP_JSX).lower()
    assert "sign-in is not configured" in text or "sign in is not configured" in text


def test_the_login_form_collects_an_email_and_a_password_safely():
    text = read(LOGIN_FORM_JSX)
    assert "<form" in text
    assert 'type="email"' in text
    assert 'type="password"' in text
    assert "<label" in text
    assert 'type="submit"' in text or "<button" in text
    assert "preventDefault" in text
    assert "useAuth" in text
    # The password must not be echoed back into the markup.
    assert "defaultValue" not in text
    assert not re.search(r"value=\{[^}]*password[^}]*\}\s*/?>\s*</?p", text)


def test_the_sign_out_button_calls_sign_out():
    text = read(SIGN_OUT_JSX)
    assert "useAuth" in text
    assert "signOut" in text
    assert "<button" in text
    # Without the handler the button renders and does nothing.
    assert re.search(r"onClick=\{[^}]*signOut", text), text


def test_the_provider_exposes_the_session_through_a_hook():
    text = read(AUTH_PROVIDER_JSX)
    assert "createAuthSession" in text
    assert "useAuth" in text
    for name in ("status", "signIn", "signOut", "getIdToken"):
        assert name in text, name


def test_nothing_in_the_auth_flow_reloads_the_page():
    for path in (
        APP_JSX,
        MAIN_JSX,
        AUTH_PROVIDER_JSX,
        LOGIN_FORM_JSX,
        SIGN_OUT_JSX,
        SESSION_JS,
        AUTH_CONFIG_JS,
        AMPLIFY_JS,
    ):
        text = read(path)
        assert "location.reload" not in text, path
        assert 'http-equiv="refresh"' not in text, path


# --------------------------------------------------------------------------
# AC6 / AC7 - nothing sensitive is logged or committed
# --------------------------------------------------------------------------

AUTH_SURFACE = (
    "auth/config.js",
    "auth/session.js",
    "auth/amplify.js",
    "auth/AuthProvider.jsx",
    "components/LoginForm.jsx",
    "components/SignOutButton.jsx",
    "App.jsx",
    "main.jsx",
    "api/patients.js",
    "pages/PatientOverview.jsx",
)


@pytest.mark.parametrize("relative", AUTH_SURFACE)
def test_no_console_output_on_the_auth_surface(relative):
    assert "console." not in read(SRC / relative), relative


@pytest.mark.parametrize("relative", AUTH_SURFACE)
def test_no_credential_or_token_is_interpolated_into_a_string(relative):
    text = read(SRC / relative)
    for match in re.findall(r"`[^`]*`", text):
        lowered = match.lower()
        for token in ("${password", "${idtoken", "${token", "${secret"):
            assert token not in lowered, (relative, match)


def test_no_frontend_source_file_names_an_aws_endpoint():
    for path in SRC.rglob("*.js*"):
        assert "amazonaws.com" not in read(path), path


def test_env_example_documents_both_cognito_variables_as_placeholders():
    lines = [
        line.strip()
        for line in read(FRONTEND / ".env.example").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assignments = dict(line.split("=", 1) for line in lines)
    assert POOL_ID_VAR in assignments
    assert CLIENT_ID_VAR in assignments
    for name in (POOL_ID_VAR, CLIENT_ID_VAR):
        value = assignments[name]
        assert value.startswith("{") and value.endswith("}"), (name, value)
    # Every line in this committed file must be a placeholder, not just these two.
    for name, value in assignments.items():
        assert re.search(r"\{[a-z][a-z-]*\}", value), (name, value)
        assert not POOL_ID_RE.search(value), (name, value)
        assert not re.search(r"[0-9a-z]{26}", value), (name, value)


def tracked_files():
    import subprocess as sp

    out = sp.run(
        ["git", "-C", str(REPO_ROOT), "ls-files"],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if out.returncode != 0:
        pytest.skip("not a git checkout")
    return [REPO_ROOT / line for line in out.stdout.splitlines() if line]


# Built from parts so the patterns themselves are not identifier-shaped.
POOL_ID_RE = re.compile(r"\bus-(?:east|west)-[12]_" + r"[0-9A-Za-z]{9}\b")
JWT_RE = re.compile(r"\beyJ[0-9A-Za-z_-]{6,}\.[0-9A-Za-z_-]{6,}\.[0-9A-Za-z_-]{6,}")
CLIENT_ID_RE = re.compile(r"\b[0-9a-z]{26}\b")
ALLOWED_CLIENT_ID_SHAPES = {SAMPLE_CLIENT_ID}


def test_no_tracked_file_holds_a_pool_id_a_client_id_or_a_jwt():
    offenders = []
    for path in tracked_files():
        if path.name in {"package-lock.json", "CODEOWNERS"}:
            continue
        if path.suffix in {".png", ".jpg", ".jpeg", ".gif", ".pdf", ".ico"}:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, FileNotFoundError, OSError):
            continue
        rel = path.relative_to(REPO_ROOT).as_posix()
        if POOL_ID_RE.search(text) and rel != "tests/unit/test_aut06_login_flow.py":
            offenders.append(f"{rel}: pool id shape")
        if JWT_RE.search(text):
            offenders.append(f"{rel}: jwt shape")
        for hit in CLIENT_ID_RE.findall(text):
            if hit not in ALLOWED_CLIENT_ID_SHAPES:
                offenders.append(f"{rel}: client id shape {hit[:4]}...")
    assert offenders == [], offenders


def test_the_build_output_and_local_env_stay_ignored():
    import subprocess as sp

    for relative in ("frontend/.env", "frontend/dist/index.html"):
        out = sp.run(
            ["git", "-C", str(REPO_ROOT), "check-ignore", "-q", relative],
            capture_output=True,
        )
        assert out.returncode == 0, relative


# --------------------------------------------------------------------------
# AC8 - the settled decision leaves the undecided table and is documented
# --------------------------------------------------------------------------


def test_the_cognito_library_row_has_left_the_undecided_table():
    text = read(REPO_ROOT / "docs" / "architecture.md")
    section = text.split("### Still undecided")[1].split("---")[0]
    assert "Cognito React integration library" not in section


def test_the_architecture_records_the_sign_in_mechanism():
    text = read(REPO_ROOT / "docs" / "architecture.md")
    assert "Dashboard sign-in" in text
    lowered = text.lower()
    assert "amplify" in lowered
    assert "id token" in lowered


def test_the_frontend_readme_documents_the_sign_in_setup():
    text = read(FRONTEND / "README.md")
    assert POOL_ID_VAR in text
    assert CLIENT_ID_VAR in text
    lowered = text.lower()
    assert "sign in" in lowered or "sign-in" in lowered
    assert "sign out" in lowered or "sign-out" in lowered


def test_the_root_readme_mentions_that_the_dashboard_requires_sign_in():
    lowered = read(REPO_ROOT / "README.md").lower()
    assert "sign in" in lowered or "sign-in" in lowered


def test_the_evidence_file_exists_and_is_redacted():
    path = REPO_ROOT / "docs" / "evidence" / "AUT-06-login-logout.txt"
    assert path.is_file(), path
    text = read(path)
    assert "REDACTED" in text
    assert not POOL_ID_RE.search(text)
    assert not JWT_RE.search(text)
    assert "amazonaws.com" not in text
    # The redaction marker alone would also pass with a real client id, account
    # id, access key or password left in the file.
    assert not re.search(r"[0-9a-z]{26}", text), "client-id-shaped value"
    assert not re.search(r"[0-9]{12}", text), "account-id-shaped value"
    assert not re.search(r"(?:AKIA|ASIA)[0-9A-Z]{16}", text), "access key"
    assert not re.search(r"(?i)passwords?\s*[:=]\s*\S", text), "a password value"


# --------------------------------------------------------------------------
# AC4 - sign-out must survive a token write that lands during the sign-out
# --------------------------------------------------------------------------


def test_sign_out_signs_out_again_if_a_session_is_still_present_afterwards():
    # A poll can start a token refresh just before the user signs out. Amplify
    # writes the refreshed tokens to storage when that refresh resolves, which
    # can be after sign-out cleared it, and a later reload would then restore
    # the session. Sign-out therefore has to check and clear it again.
    result = run_session(
        """
        let cleared = 0;
        let session = { email: "demo@example.test", idToken: "tok" };
        const { adapter } = makeAdapter({
          getSession: async () => session,
          signOut: async () => {
            cleared += 1;
            if (cleared >= 2) session = null;   // the second clear sticks
          },
        });
        const store = m.createAuthSession({ config: CONFIG, adapter });
        await store.restore();
        await store.signOut();
        await settle();
        done({ cleared, status: store.getState().status, email: store.getState().email ?? null });
        """
    )
    assert result["cleared"] >= 2, "a session left behind by sign-out was not cleared again"
    assert result["status"] == "signed-out"
    assert result["email"] is None


def test_sign_out_gives_up_after_a_bounded_number_of_attempts():
    # It must not spin if the session never goes away.
    result = run_session(
        """
        let cleared = 0;
        const { adapter } = makeAdapter({
          getSession: async () => ({ email: "demo@example.test", idToken: "tok" }),
          signOut: async () => { cleared += 1; },
        });
        const store = m.createAuthSession({ config: CONFIG, adapter });
        await store.restore();
        await store.signOut();
        await settle(12);
        done({ cleared, status: store.getState().status });
        """
    )
    assert result["status"] == "signed-out"
    assert 2 <= result["cleared"] <= 3, result["cleared"]


# --------------------------------------------------------------------------
# AC2 - a transient failure during restore must not strand a signed-in user
# --------------------------------------------------------------------------


def test_signing_in_while_a_session_already_exists_adopts_that_session():
    # Reload during a Cognito outage: restore fails, so the app shows the form
    # while a valid session is still cached. Submitting it makes Amplify reject
    # the sign-in with UserAlreadyAuthenticatedException. The user must end up
    # signed in, not stuck at a form that can never succeed.
    result = run_session(
        """
        let reachable = false;
        const { adapter } = makeAdapter({
          getSession: async () => {
            if (!reachable) throw new Error("service unavailable");
            return { email: "demo@example.test", idToken: "tok" };
          },
          signIn: async () => {
            const e = new Error("There is already a signed in user.");
            e.name = "UserAlreadyAuthenticatedException";
            throw e;
          },
        });
        const store = m.createAuthSession({ config: CONFIG, adapter });
        await store.restore();
        const stranded = store.getState().status;
        reachable = true;                        // the outage clears
        await store.signIn("demo@example.test", "pw");
        const s = store.getState();
        done({ stranded, status: s.status, email: s.email ?? null, error: s.errorMessage ?? null });
        """
    )
    assert result["stranded"] == "signed-out"
    assert result["status"] == "signed-in"
    assert result["email"] == "demo@example.test"
    assert result["error"] is None


def test_an_already_authenticated_error_with_no_session_stays_signed_out():
    result = run_session(
        """
        const { adapter } = makeAdapter({
          getSession: async () => null,
          signIn: async () => {
            const e = new Error("There is already a signed in user.");
            e.name = "UserAlreadyAuthenticatedException";
            throw e;
          },
        });
        const store = m.createAuthSession({ config: CONFIG, adapter });
        await store.restore();
        await store.signIn("demo@example.test", "pw");
        const s = store.getState();
        done({ status: s.status, error: s.errorMessage });
        """
    )
    assert result["status"] == "signed-out"
    assert result["error"]


# --------------------------------------------------------------------------
# AC1 - a route that rejects the credentials must close the dashboard
# --------------------------------------------------------------------------


@pytest.mark.parametrize("status", [401, 403, 500])
def test_a_failed_response_reports_its_status_on_the_error(status):
    result = run_node(
        PATIENTS_JS,
        f"""
        let seen = null;
        try {{
          await m.fetchPatients("https://api.example.test", {{
            fetchImpl: async () => ({{ ok: false, status: {status}, json: async () => ({{}}) }}),
          }});
        }} catch (error) {{
          seen = error?.status ?? null;
        }}
        done(seen);
        """,
    )
    assert result == status, (
        "the caller cannot tell a rejected session from any other failure "
        "unless the status reaches it"
    )


def test_the_overview_reports_a_rejected_session_to_its_caller():
    # docs/api.md: 401 is "missing or invalid credentials". Polling swallows a
    # failed load and keeps the last values on screen, so without this the
    # dashboard stays visible after the credentials stop being accepted. 403
    # means valid credentials with insufficient permission and must not sign
    # the user out.
    text = read(OVERVIEW_JSX)
    assert "onUnauthorized" in text
    assert "401" in text
    assert "403" not in text


def test_the_app_signs_out_when_the_api_rejects_the_session():
    text = read(APP_JSX)
    assert "onUnauthorized" in text
    assert re.search(r"onUnauthorized=\{[^}]*signOut", text), text
