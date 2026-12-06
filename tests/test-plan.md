# Test plan and evidence register

These rules apply to every row added to this register:

- Each test is assigned to someone who did not write the feature under test.
- Only synthetic data (`P001`, `P002`, `P003`) is used in any test. Alerts are reset between runs where a stale alert would invalidate the result.
- Row IDs use `<SECTION>-<NN>`, with a zero-padded two-digit number and the prefixes `UNIT`, `API`, `INT`, `REL`, `SEC`, `PERF`, and `DEMO`. IDs are strictly increasing within each section. `PERF-SC1` through `PERF-SC4` are reserved for the `TST-07` through `TST-10` success-criteria measurements.
- Dates use `YYYY-MM-DD` in UTC.
- Evidence links point to a path under `docs/evidence/` or to a merged PR/commit URL on this GitHub repository. They are never local absolute paths or live AWS console URLs.
- Multiline output or output containing `|` is saved under `docs/evidence/` as its own file and linked from the Evidence link column; it is not pasted into a table cell.
- For future rows, use Unit for unit-level code tested directly, API for one call through the deployed HTTP API, and Integration for a multi-step flow through the live stack.

### DynamoDB test mocking approach

The DynamoDB test mocking approach is **moto**. It makes no real AWS calls and needs no AWS account, so tests are consistent across all six contributors' laptops and CI. It matches the `AGENTS.md` rules for `Decimal`, `ConditionExpression`, and `Query` rather than `Scan` because it emulates real DynamoDB behavior instead of relying on hand-rolled stubs. It also has no Docker or Java dependency, unlike `dynamodb-local`.

`requirements-dev.txt` does not exist yet; it is owned by `INF-02` and has not merged. Whoever lands `INF-02` should add `moto` to that file alongside `pytest` and `boto3`.

## Unit

Unit tests exercise individual functions or modules directly without requiring a deployed stack.

`UNIT-01` below is the worked example that fixes the row format; it is run
by whichever contributor is checking the infra scaffold at the time, which
should be someone other than whoever wrote the file under test.

| ID | Prerequisites | Command/Action | Expected | Actual | Date | Tester | Evidence link |
|---|---|---|---|---|---|---|---|
| UNIT-01 | `infra/template.yaml` exists on the branch. | `pytest tests/unit/test_infra_template.py` and, separately, `sam validate --lint --template infra/template.yaml` | All 11 pytest assertions pass; `sam validate --lint` exits 0. | `pytest`: 11 passed in 0.06s. `sam validate --lint`: "infra/template.yaml is a valid SAM Template". | 2026-11-24 | Tanmay | `docs/evidence/UNIT-01-infra-template-checks.txt` |
| UNIT-02 | ING-02 merged (`src/ingest/handler.py`, `src/ingest/validation.py`); dev requirements installed. | `pytest tests/unit/test_tst02_ingestion_validation.py` | Every structurally valid batch returns 200 with `accepted`/`rejected`/`duplicate`/`errors` adding up to the batch size; every malformed batch returns 400 `INVALID_BATCH`; invalid readings are rejected per item without echoing values. | 89 passed. One contract discrepancy reported in the evidence file (undocumented timestamp freshness rule); not asserted. | 2026-12-03 | S-Muaz | `docs/evidence/TST-02-ingestion-validation.txt` |
| UNIT-03 | ALR-02 and ALR-03 merged, and dev requirements installed. | `python -m pytest tests/unit/test_alr06_boundaries.py -v` and `python -m pytest tests/unit -q` | Below, at, and above each vital, combination, and debounce threshold produce the expected results. | 39 boundary cases passed. Full unit suite: 1466 passed. | 2026-12-05 | Himisha Gupta | `docs/evidence/ALR-06-boundary-tests.txt` |
| UNIT-04 | ING-04, ING-05, and ALR-05 ingestion lifecycle present; dev requirements installed. | `python -m pytest tests/unit/test_tst03_duplicate_out_of_order.py -q` | Duplicate submission produces one stored row for that reading ID, one duplicate count, unchanged patient state, and no second alert; separate reverse-timestamp requests keep complete history without regressing current state. | 2 passed in 2.27s on the ALR-05 repair branch. All alert and state assertions passed. | 2026-12-05 | Tanmay | `docs/evidence/TST-03-duplicate-out-of-order.txt` |
| UNIT-05 | API-03…API-06 merged (`src/api/`); dev requirements installed. | `pytest tests/unit/test_tst05_endpoint_tests.py` | All four dashboard routes return the status codes, field sets, ordering and error envelopes in `docs/api.md` for valid, boundary and invalid requests. | 68 passed. No contract deviations found. | 2026-12-05 | S-Muaz | `docs/evidence/TST-05-endpoint-tests.txt` |
| UNIT-06 | SIM-04 and API-03 merged (`simulator/simulator.py`, `src/api/`); dev requirements installed. | `pytest tests/unit/test_tst04_disconnected_device.py` | A paused device moves only its own patient to `delayed` and then `disconnected` at the `docs/api.md` boundaries (< 15 s, 15-30 s, > 30 s); the other two devices stay `connected`; `connection_state` is derived at read time and never stored; a resumed device returns to `connected`. | 12 passed. No contract deviations found. | 2026-12-05 | Tanmay | `docs/evidence/TST-04-disconnected-device.txt` |

## API

API tests exercise one request through the deployed HTTP API and verify its response.

| ID | Prerequisites | Command/Action | Expected | Actual | Date | Tester | Evidence link |
|---|---|---|---|---|---|---|---|

## Integration

Integration tests exercise multi-step flows through the live stack.

| ID | Prerequisites | Command/Action | Expected | Actual | Date | Tester | Evidence link |
|---|---|---|---|---|---|---|---|

## Reliability

Reliability tests exercise behavior under retries, failures, recovery, and other operational conditions.

| ID | Prerequisites | Command/Action | Expected | Actual | Date | Tester | Evidence link |
|---|---|---|---|---|---|---|---|

## Security

Security tests exercise authentication, authorization, input handling, and protection of sensitive data.

| ID | Prerequisites | Command/Action | Expected | Actual | Date | Tester | Evidence link |
|---|---|---|---|---|---|---|---|
| SEC-01 | AUT-03 merged; short-lived stack deployed and seeded; temporary Cognito user with a runtime-generated password and valid ID token. | `python scripts/verify_authorisation.py --base-url <REDACTED>` against all four dashboard routes with missing, invalid and valid tokens. | Missing and invalid tokens return 401/403; a valid token passes authorization on every route. | 12/12 checks passed. Missing and invalid tokens returned 401 on all routes; valid-token GETs returned 200, and valid-token PATCH reached the Lambda and returned the expected 404 for a nonexistent synthetic alert. | 2026-12-05 | Anoushka Anand | `docs/evidence/TST-06-authorisation.txt` |
| SEC-02 | ING-06 merged (`src/ingest/handler.py`, `src/api/handler.py`); dev requirements installed. | `pytest tests/unit/test_ops01_logging_standard.py` | Both Lambdas emit exactly one single-line JSON object per request carrying `request_id`, `route`, `status_code` and `duration_ms`; no log line contains a patient identifier, a vital-sign value, a device ID, a table name, an ARN, an exception message or a traceback, on success, validation and failure paths. | 19 passed. Both Lambdas already met the standard; no source change needed. | 2026-12-05 | Tanmay | `docs/evidence/OPS-01-logging-standard.txt` |

## Performance

Performance tests record latency, throughput, capacity, and other measured system behavior.

| ID | Prerequisites | Command/Action | Expected | Actual | Date | Tester | Evidence link |
|---|---|---|---|---|---|---|---|
| PERF-SC1 | WEB-02 and SIM-03 merged; isolated task stack deployed, seeded, and serving the built dashboard from its own CloudFront distribution; temporary Cognito user; `execute-api:Invoke` on that stack's `POST /readings` method ARN attached to the signing IAM user; Playwright with its Chromium build. | `python scripts/observe_sc1_browser.py --api-url <REDACTED> --site-url <REDACTED> --trials 20 --patient P001`, then `python scripts/measure_sc1.py --api-url <REDACTED> --trials 20 --patient P001 --via api` | Every trial, delivered through the signed `POST /readings` route, becomes visible in a browser on the hosted dashboard inside the 5 s SC-1 target. | MET. Browser reading-to-screen run: 20 of 20 visible, min 0.419 s, median 2.170 s, mean 1.959 s, p95 3.361 s, max 3.408 s. API read path: 20 of 20 on the second run (max 2.756 s), 19 of 20 on the first, whose single 8.667 s trial was a measuring-client connection stall (server-side `GET /patients` 9-22 ms across that window). No part of the path is excluded now that the ingestion grant exists; browser paint after the DOM update is not measured. | 2026-12-06 | Tanmay | `docs/evidence/TST-07-sc1-dashboard-latency.txt` |
| PERF-SC2 | SIM-02 and alert ingestion merged; dev requirements installed; isolated task stack available. | `python scripts/measure_detection_rate.py --runs 1 --sensitivity`, then `python scripts/measure_detection_rate_live.py --stack-name <task-stack>` | At least 95 % of the three injected P002 emergencies raise their expected alerts; normal raises none. | 3/3 detected locally through the production handler and 3/3 on the isolated deployed stack; no false-positive alert rows. The injected P002 trajectories are deterministic; scope and raw counts are in the evidence file. | 2026-12-05 | Tanmay | `docs/evidence/TST-08-detection-rate.txt` |
| PERF-SC3 | Alert creation and ingestion merged; fresh isolated TST-09 stack; scoped `execute-api:Invoke` grant on its `POST /readings` route. | `python scripts/measure_alert_delay.py --stack-name patient-monitoring-tanmay-tst09 --profile pm-dev` | Each of P001, P002 and P003 has a stored critical low-SpO2 alert less than 10 s after its first qualifying reading, including the 5 s debounce interval. | MET. Signed HTTP ingestion and consistent alert reads: 3/3 alerts stored in 5.234, 5.221 and 5.211 s. | 2026-12-06 | Tanmay | `docs/evidence/TST-09-alert-delay.txt` |
| PERF-SC4 | ING-06 merged; isolated task stack deployed and seeded; temporary `execute-api:Invoke` grant for its `POST /readings` route; Lambda concurrency quota checked. | `python tests/load/load_test.py --api-url <REDACTED> --target-rps 34 --batch-size 3 --duration 30 --timestamp-offset-seconds 7200 --profile pm-dev` | A completed run without errors or stop conditions and at least 100 accepted readings/s. | MET for the documented timestamp-replay test after the quota rose to 1,000 and the late-reading transaction repair. 1,020/1,020 requests returned HTTP 200; 3,060/3,060 readings accepted in 30.199 s, or 101.33 readings/s, with zero rejects and duplicates. A fresh-window 10-second stress check also accepted 1,020/1,020 readings with zero errors. The replay result does not establish 100 current-state updates per second; the evidence records this scope. | 2026-12-06 | Tanmay | `docs/evidence/TST-10-load-test.txt` |

## Demo

Demo checks verify the end-to-end scenarios prepared for presentation.

| ID | Prerequisites | Command/Action | Expected | Actual | Date | Tester | Evidence link |
|---|---|---|---|---|---|---|---|
