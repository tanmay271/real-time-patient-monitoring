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

The ingest API, alert lifecycle, authenticated dashboard, and personal-stack
deployment path are implemented. The remaining work and measured success
criteria are tracked in [GitHub Issues](https://github.com/tanmay271/real-time-patient-monitoring/issues)
and [`tests/test-plan.md`](tests/test-plan.md). In particular, the SC-4
throughput target is still open in [#156](https://github.com/tanmay271/real-time-patient-monitoring/issues/156).

## Quick start

These commands use PowerShell from the repository root. Install Python 3.13,
Node 20, the AWS CLI, and the AWS SAM CLI. AWS steps require credentials for
your own project stack in `us-east-1`.

```powershell
git clone https://github.com/tanmay271/real-time-patient-monitoring.git
cd real-time-patient-monitoring
python -m pip install -r requirements-dev.txt
python simulator/simulator.py --scenario normal --iterations 2 --interval 0
```

The last command prints two JSON batches without contacting AWS. For every
scenario and the exact commands to run normal, falling-oxygen, and
disconnected-device streams, use [`simulator/README.md`](simulator/README.md).

### Deploy your own stack

The account administrator must first give your IAM identity the scoped
deployment permissions described in [`infra/README.md`](infra/README.md).
Choose your own IAM username as the `Env` value, never `demo`.

```powershell
$env:AWS_PROFILE = Read-Host 'Your project AWS profile'
$envName = Read-Host 'Your IAM username'
$stack = "patient-monitoring-$envName"
sam build -t infra/template.yaml
sam deploy -t .aws-sam/build/template.yaml --stack-name $stack --region us-east-1 --resolve-s3 --capabilities CAPABILITY_IAM --parameter-overrides "Env=$envName"
python scripts/seed.py --stack-name $stack
```

Seeding creates sample data only when the records are absent. Use your own
fresh stack; do not seed the shared demo stack. To send simulator readings,
follow [`simulator/README.md`](simulator/README.md). `POST /readings` needs
SigV4 signing and an `execute-api:Invoke` grant for this stack's exact method
ARN. A Cognito dashboard account does not provide that permission.

### View the dashboard

Publish the frontend to your own stack from the repository root:

```powershell
.\scripts\deploy-frontend.ps1 -StackName $stack -Profile $env:AWS_PROFILE
```

The script builds the app, uploads it to the stack's private S3 bucket,
invalidates CloudFront, and prints the site address. Sign in with a user from
that stack's Cognito pool. See [`docs/demo-users.md`](docs/demo-users.md) for
administrator-created test-user setup. For local development and the layout
preview, see [`frontend/README.md`](frontend/README.md). The deployed API
allows browser requests from its CloudFront site, not from localhost.

## Seeding

`scripts/seed.py` adds three synthetic patient records, one reading, and one
resolved alert to a fresh personal or task stack. A rerun does not overwrite
existing items. Run it only for a stack you own; the shared demo stack has a
separate release procedure.

## Tests

```powershell
python -m pytest tests/unit -q
sam validate -t infra/template.yaml
npm --prefix frontend ci
npm --prefix frontend run build
```

Unit tests use moto and do not call AWS. Live measurements require an isolated
task stack and are recorded in [`tests/test-plan.md`](tests/test-plan.md) with
their evidence. CI runs the unit suite, SAM validation, frontend build, and
identifier guard on each PR.

## Limits and teardown

This application uses only invented patient IDs and readings. Its alert
thresholds are educational settings, and it is not clinically validated. The
dashboard needs Cognito sign-in; simulator requests need separate IAM signing.
The SC-4 load test recorded a failure at the current account's Lambda
concurrency limit; see [`docs/evidence/TST-10-load-test.txt`](docs/evidence/TST-10-load-test.txt)
and [#156](https://github.com/tanmay271/real-time-patient-monitoring/issues/156).

Delete your own test stack when finished. Confirm the exact stack name before
running this command, and follow the verification steps in
[`infra/README.md`](infra/README.md). Keep the shared SAM artifact bucket and
the demo stack.

```powershell
sam delete --stack-name $stack --region us-east-1
```

Keep API URLs, Cognito IDs, and credentials out of committed files. Use stack
outputs and a gitignored `frontend/.env` for local configuration.

## Team

Six contributors. Repository created and coordinated by Tanmay Sharma; all
members contribute across the workstreams in `docs/architecture.md` §7.

## Credits

See [`docs/references.md`](docs/references.md) for datasets, libraries, AWS
documentation and AI tools used, as the course requires.
