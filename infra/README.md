# Infrastructure

This SAM template defines the shared infrastructure resources for the
synthetic patient-monitoring application, using the naming convention
documented in `template.yaml`. This file also
covers the IAM group and policy in `infra/iam-policy.json` (`INF-03`) — the
mechanism that lets six collaborators share one AWS account without being
able to touch each other's resources.

## Deploy

From the repository root, deploy a contributor's isolated stack with:

```text
sam build -t infra/template.yaml
sam deploy -t .aws-sam/build/template.yaml --stack-name patient-monitoring-<your-name> --region us-east-1 --resolve-s3 --capabilities CAPABILITY_IAM --parameter-overrides Env=<your-name>
```

A one-off, task-scoped stack (used for a single task's deploy-and-verify
step, then torn down) uses the same build command and this deploy command:

```text
sam deploy -t .aws-sam/build/template.yaml --stack-name patient-monitoring-<your-name>-<taskid> --region us-east-1 --resolve-s3 --capabilities CAPABILITY_IAM --parameter-overrides Env=<your-name>-<taskid>
```

See
"Scoping approach" below for why the IAM policy has to know about this
second naming shape too.

## Frontend hosting (`INF-05`)

After `sam deploy`, upload the built frontend with:

```text
aws s3 sync <build-dir> s3://patient-monitoring-<Env>-frontend
```

Serve it from the `FrontendDistributionDomainName` stack output. Building and
uploading the actual React app is a separate task (`WEB-09`) and is not done
here.

## Ingest function (`ING-01`)

The ingest function receives the table names through the `PATIENTS_TABLE` and
`READINGS_TABLE` environment variables. Its dedicated execution role allows
the Lambda basic execution policy for logging, `dynamodb:PutItem` on the
readings table, and `dynamodb:UpdateItem` on the patients table.

`POST /readings` on the shared HTTP API reaches the function (`API-02`), which
validates the batch (`ING-02`). A valid batch returns `200` with `accepted` and
`rejected` counts, `duplicate` set to `0`, and an `errors` list for rejected
readings. An invalid batch body returns `400 INVALID_BATCH`. The function will
start persisting readings in `ING-03`. The route requires SigV4 signing (see
[Ingestion route protection](#ingestion-route-protection-aut-04)).
The stack must be named
`patient-monitoring-<Env>` so the generated role name remains inside the
developer policy pattern.

## API function (`API-03`)

The `ApiFunction` serves `GET /patients` and
`GET /patients/{patient_id}/readings` through the shared HTTP API. It reads the
bounded current-state collection from `PATIENTS_TABLE` with a strongly
consistent Scan, then derives `connection_state` from `latest_reading_at` for
each response. The readings route queries `READINGS_TABLE` by `patient_id`,
with optional `reading_time` bounds. The function role grants
`dynamodb:Scan` only on `PatientsTable` and `dynamodb:Query` only on
`ReadingsTable`. `ApiBaseUrl` is the API base URL stack output.

If one of the three synthetic current-state records is missing or incomplete,
the route returns `500 INTERNAL_ERROR` with the safe message `unexpected
failure`; it does not return a partial list. Neither route has an authorizer
until `AUT-03` adds the Cognito JWT authorizer.

## CORS (`API-07`)

The shared HTTP API allows cross-origin browser access only from the HTTPS
origin of `FrontendDistribution`. The template derives the origin from the
distribution's domain so each stack allows its own dashboard origin. The
origin has no trailing slash.

The rule allows the dashboard's `GET` and `PATCH` methods and the
`authorization` and `content-type` request headers. The simulator calls
`POST /readings` directly as a machine-to-machine route, so the browser's
CORS rule does not apply. Route protection is handled separately. `AUT-04`
will require IAM request signing for ingestion, and `AUT-03` will add the
Cognito JWT authorizer for the dashboard routes. Localhost is excluded
because browser access is scoped to the hosted dashboard.

API Gateway answers preflight `OPTIONS` requests without authentication. The
API uses explicit routes, so there is no `$default` route to catch preflight.
When `AUT-03` adds the JWT authorizer, keep `OPTIONS` and `$default` routes
absent so API Gateway continues to handle preflight outside the authorizer.

## CloudWatch log retention (`OPS-02`)

The stack explicitly manages each Lambda function's CloudWatch log group with a
seven-day retention period. Because the log groups are stack-managed resources,
`sam delete` removes them together with the rest of the contributor's stack.

## GET /alerts (API-05)

`GET /alerts` reads alerts with `Query` on `GSI2` (never Scan), with optional
`status` and `limit` query parameters. For alerts the API role's
`dynamodb:Query` is scoped to the GSI2 index, not the whole `alerts` table.
GSI2 is eventually consistent, so a poll right after a status change can briefly
be stale. The route has no authorizer until `AUT-03`; browser access needs
`API-07`.

## Ingestion route protection (`AUT-04`)

`POST /readings` is the only route with IAM (SigV4) authorization. API Gateway
rejects unsigned or incorrectly signed requests before the ingest function runs.
An API key with a usage plan requires a REST API, and this project uses an HTTP
API. The simulator's `--api-url` AWS mode (`SIM-03`) will be the first caller
required to sign requests with AWS credentials. The simulator commands documented
in `SIM-05` must carry the same signing requirement. The Cognito JWT authorizer
for the four browser dashboard routes belongs to `AUT-03`.

Callers must sign requests with SigV4 using service `execute-api` and region
`us-east-1`. The `execute-api:Invoke` grant belongs to the specific IAM user or
role the simulator uses to sign requests. Keep this grant off the shared
`patient-monitoring-developers` group. Use the exact method ARN
`arn:aws:execute-api:us-east-1:<ACCOUNT_ID>:<API_ID>/$default/POST/readings`.
A wildcard form such as `.../*/*/POST/readings` would also match that route in
every other contributor's stack and in unrelated APIs in the account.
`infra/iam-policy.json` currently has no `execute-api` statement. Whether the
shared group policy should gain such a statement remains an open question for the
account owner. Only the account owner should attach a grant to a live identity.

API Gateway itself returns `403 {"message":"Forbidden"}` for an unsigned call
and `401 {"message":"Unauthorized"}` in some malformed-credential cases. These
responses fall outside the project error envelope. HTTP APIs lack support for
customizing these gateway response bodies, and no project code runs for these
requests.

## Teardown

Remove a contributor's main stack with:

```text
sam delete --stack-name patient-monitoring-<your-name>
```

Remove a task-scoped stack the same way, with its own suffixed name:

```text
sam delete --stack-name patient-monitoring-<your-name>-<taskid>
```

## Scoping approach (`INF-03`)

The policy is attached to an IAM group (`patient-monitoring-developers`).
Every resource ARN in the policy uses the `${aws:username}` policy variable
in place of a literal name, so the one committed document scopes every group
member to their own prefix without per-user edits:

```
patient-monitoring-${aws:username}-*
```

This mirrors the `Env` parameter convention in `docs/architecture.md` §4.2 —
a collaborator deploys with `--parameter-overrides Env=<their-iam-username>`,
and every resource their stack creates is named `patient-monitoring-<their-
username>-<thing>`. Because the IAM policy substitutes the same username at
evaluation time, the resources a collaborator's own stack creates are exactly
the resources their policy lets them touch. Use the same IAM username as the
`Env` value every time — the two are tied together by this policy, not just
by convention.

**Two stack-name shapes, both covered.** A collaborator's main development
stack is named exactly `patient-monitoring-<username>` (no trailing
`-<thing>`). A task-scoped, deploy-and-delete-same-day stack (see "Deploy"
above) is named `patient-monitoring-<username>-<taskid>`, with an extra
suffix. `CloudFormationScoped` in `infra/iam-policy.json` grants both shapes
as two resource ARNs — `stack/patient-monitoring-${aws:username}/*` for the
main stack, `stack/patient-monitoring-${aws:username}-*/*` for any
task-scoped stack — so neither one needs a separate policy statement or a
per-task edit.

## What is fully scoped by resource name, and what isn't

| Service | Scoped to `patient-monitoring-${aws:username}-*`? | Notes |
|---|---|---|
| CloudFormation | Yes | `cloudformation:*` on both stack-name shapes above; `ListStacks`/`DescribeStacks`/`GetTemplateSummary` stay account-wide because they are read-only and SAM needs them before a stack name is known. |
| S3 | Yes | Scoped to the collaborator's own bucket prefix, plus the shared `aws-sam-cli-managed-default*` bucket SAM creates for deployment artifacts (that bucket is not per-prefix by design). |
| Lambda | Yes | `lambda:*` on the function-name ARN pattern. |
| DynamoDB | Yes | Data-plane actions (`GetItem`/`PutItem`/`UpdateItem`/`Query`/`Scan`) and the control-plane actions needed to let `sam deploy` create/update/delete the collaborator's own tables, all scoped to the table ARN and its `/index/*`. |
| IAM roles | Yes | `iam:CreateRole`/`PassRole` and the related role actions are scoped to a role-name pattern, not left account-wide. |
| CloudWatch Logs | Yes | Scoped to the `/aws/lambda/patient-monitoring-${aws:username}-*` log-group ARN. |
| API Gateway | No — `apigateway:*` on `arn:...::/apis*` | The HTTP API resource-ARN format does not support embedding `${aws:username}` in a way that isolates one collaborator's API from another's at the IAM layer. |
| Cognito | No — `cognito-idp:*` on `*` | Cognito user pool ARNs are assigned at creation time and aren't name-patternable the way DynamoDB table or Lambda function ARNs are. |
| CloudFront | No — `cloudfront:*` on `*` | Distribution ARNs are account/ID-based, not name-based, so there is no prefix to scope against. |

Per `docs/architecture.md:300`: ARN-pattern support for the `${aws:username}`
variable varies by service, and is not assumed uniform. The services above
that aren't scoped by resource name aren't an oversight — their ARN formats
don't expose a collaborator-name-shaped resource identifier to scope against.

## Data-plane least privilege, not end-to-end

Per `docs/architecture.md:302`: this policy claims *data-plane* least
privilege — a collaborator can read and write only their own DynamoDB tables,
invoke/update only their own Lambda functions, and operate only within their
own CloudFormation stack and log groups. It does not claim end-to-end least
privilege. `iam:CreateRole` and `iam:PassRole` are required for `sam deploy`
to create each stack's Lambda execution roles, and a permission set that
allows that self-service deployment is close to power-user in practice —
there is no tighter IAM-role scoping available that still lets a
collaborator deploy their own stack unassisted. This is stated here rather
than left implicit.

## Adding a new collaborator

1. Create an IAM user for them in the console (or via CLI), with a username
   that will double as their `Env` value.
2. Add that user to the `patient-monitoring-developers` group.

No policy edit is needed — the `${aws:username}` variable in
`infra/iam-policy.json` resolves per-user automatically, so the group policy
already covers the new collaborator's prefix the moment they're added.

## Cross-prefix denial verification

Verified against the account: a user scoped to the `tanmay` prefix was denied
both a cross-prefix table read and a cross-prefix stack change set, not given
a "not found" response.

`dynamodb:DescribeTable` on `patient-monitoring-otheruser-smoke`:

```
AccessDeniedException: User: arn:aws:iam::<ACCOUNT_ID>:user/tanmay is not
authorized to perform: dynamodb:DescribeTable on resource:
arn:aws:dynamodb:us-east-1:<ACCOUNT_ID>:table/patient-monitoring-otheruser-smoke
because no identity-based policy allows the dynamodb:DescribeTable action
```

`cloudformation:CreateChangeSet` on stack `patient-monitoring-otheruser`:

```
AccessDenied: User: arn:aws:iam::<ACCOUNT_ID>:user/tanmay is not authorized
to perform: cloudformation:CreateChangeSet on resource:
arn:aws:cloudformation:us-east-1:<ACCOUNT_ID>:stack/patient-monitoring-otheruser/*
because no identity-based policy allows the cloudformation:CreateChangeSet
action
```
