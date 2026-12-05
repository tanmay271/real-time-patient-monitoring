# Real-Time Patient Vital Signs Monitoring

A serverless AWS application that ingests a continuous stream of synthetic
patient vital-sign readings, evaluates each reading against configurable
thresholds, raises and tracks alerts through an acknowledgement and resolution
lifecycle, and displays live patient state on an authenticated web dashboard.

MSML 650 Cloud Computing term project · University of Maryland · Fall 2026

> **Educational prototype using synthetic data only.** All patient identifiers
> and vital-sign readings are invented by the simulator; no real or de-identified
> patient data is used. This project is not a medical device, has not been
> clinically validated, and uses demonstration settings rather than clinical
> guidance. See [`docs/disclaimers.md`](docs/disclaimers.md) for the full statement.

## Architecture

```
Simulator (Python)  ──POST /readings──►  API Gateway HTTP API
                                                │
                                   ┌────────────┴────────────┐
                                   ▼                         ▼
                            Ingest Lambda              API Lambda
                            validate · dedup ·         patients · history ·
                            order · alert rules        alerts · ack/resolve
                                   └────────────┬────────────┘
                                                ▼
                                          DynamoDB
                                   patients · readings · alerts
                                                ▲
                                   GET every 3s │ (JWT)
                                                │
                         React dashboard (S3 + CloudFront)
                                                │
                                          Amazon Cognito
```

Full design, task breakdown and execution order: **[`docs/architecture.md`](docs/architecture.md)**

| Document | Contents |
|---|---|
| [`docs/architecture.md`](docs/architecture.md) | Architecture, 78 tasks with dependencies, execution waves, coding conventions (§13) |
| [`docs/api.md`](docs/api.md) | API contract — authoritative for request and response shapes |
| [`docs/architecture-diagram.md`](docs/architecture-diagram.md) | Architecture diagram and each request flow in plain language |
| [`docs/data-dictionary.md`](docs/data-dictionary.md) | Every field, type, unit and valid range |
| [`docs/disclaimers.md`](docs/disclaimers.md) | Synthetic-data statement and educational-prototype limitations |
| [`CONTRIBUTING.md`](CONTRIBUTING.md) | Branch, PR and review rules |
| [`infra/README.md`](infra/README.md) | AWS resource inventory and teardown |

## Status

Early development. See `docs/architecture.md` §9 for the current wave.

## Quick start

Requirements: Python 3.13, Node 20, AWS SAM CLI, AWS credentials for the project
account.

```bash
git clone <repo-url> && cd real-time-patient-monitoring
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
```

**Run the simulator locally, no AWS needed:**

```bash
python simulator/simulator.py --scenario normal --iterations 2
```

**Deploy your own stack:**

```bash
sam build -t infra/template.yaml
sam deploy -t .aws-sam/build/template.yaml --stack-name patient-monitoring-<yourname> --region us-east-1 --resolve-s3 --capabilities CAPABILITY_IAM --parameter-overrides Env=<yourname>
```

**Send readings to it:**

```bash
python simulator/simulator.py --scenario falling_oxygen \
                              --iterations 10 \
                              --api-url "$API_URL"
```

**Pause one device (disconnected-device demo):**

```bash
python simulator/simulator.py --scenario normal --iterations 12 \
                              --pause-device DEV-P002-01 --pause-after 2 \
                              --api-url "$API_URL"
```

`DEV-P002-01` sends two batches, then stops; `P001` and `P003` keep sending.
At the default 5 s interval, `P002` shows `delayed` after 15 s without a
reading and `disconnected` after 30 s.

**Run the dashboard:**

```bash
cd frontend
cp .env.example .env
npm ci
npm run dev
```

See [`frontend/README.md`](frontend/README.md) for Node 20 setup, build,
preview, and hosting upload commands. Set the API base URL in
`frontend/.env` (copied from `.env.example`) before local development.
Dashboard sign-in is required. Set `VITE_COGNITO_USER_POOL_ID` and `VITE_COGNITO_USER_POOL_CLIENT_ID` in `frontend/.env`.

**Tear down:**

```bash
sam delete --stack-name patient-monitoring-<yourname>
```

## Seeding

Seed the synthetic sample records into a personal or task-scoped stack only;
do not use the long-lived or demo stack. A rerun never overwrites an existing
item. The sample reading uses the patient's latest stored reading; if live
ingestion has replaced it or it has expired, a rerun may add or skip a history
row accordingly. The sample alert is a resolved lifecycle row.

```bash
python scripts/seed.py --stack-name patient-monitoring-<your-name>-<taskid>
```

## Tests

```bash
pytest tests/unit            # unit tests, no AWS
pytest tests/integration     # requires a deployed stack
```

Test plan and evidence: [`tests/test-plan.md`](tests/test-plan.md)

## Team

Six contributors. Repository created and coordinated by Tanmay Sharma; all
members contribute across the workstreams in `docs/architecture.md` §7.

## Credits

See [`docs/references.md`](docs/references.md) for datasets, libraries, AWS
documentation and AI tools used, as the course requires.
