# Architecture Diagram and Request Flow

This page shows how the pieces of the system connect and explains, in plain
language, what happens on each request. It is a companion to
[`architecture.md`](architecture.md) §2, which remains the design of record,
and [`api.md`](api.md), which is the authoritative contract for every request
and response.

All data in this system is synthetic: three invented patients (`P001`, `P002`,
`P003`) produced by the simulator. It is an educational prototype, not a
medical device. See [`disclaimers.md`](disclaimers.md).

## How to read this page

The diagrams show the finished design, and part of it is not built yet. Every
step that is not merged is marked the same way everywhere on this page:

- in the system diagram, a **dotted arrow** whose label ends in
  `[planned: TASK]`;
- in the request flows and the plain-language steps, the text
  `[planned: TASK]`.

Anything without that mark is merged and works today. The task IDs match the
[status table](#built-today-versus-planned) at the end of the page.

## The whole system

Each contributor deploys their own copy of everything inside the box (one
CloudFormation stack, `patient-monitoring-<Env>`), so one person's testing
never touches another's data. Every box inside the stack is labelled with its
logical ID in [`infra/template.yaml`](../infra/template.yaml).

```mermaid
flowchart TB
    sim["Simulator<br/>(Python, on a laptop)<br/>3 synthetic patients"]
    browser["Operator's browser<br/>(React dashboard)"]

    subgraph stack["One stack: patient-monitoring-{Env} (us-east-1)"]
        direction TB
        FrontendDistribution["FrontendDistribution<br/>CloudFront, HTTPS"]
        FrontendOriginAccessControl["FrontendOriginAccessControl<br/>signs CloudFront's S3 reads"]
        FrontendBucket[("FrontendBucket<br/>S3, private")]
        FrontendBucketPolicy["FrontendBucketPolicy<br/>only this distribution may read"]
        UserPool["UserPool<br/>Cognito"]
        UserPoolClient["UserPoolClient<br/>browser app client"]
        HttpApi["HttpApi<br/>API Gateway HTTP API<br/>SigV4 on POST /readings, CORS"]
        IngestFunction["IngestFunction<br/>Lambda"]
        ApiFunction["ApiFunction<br/>Lambda"]
        IngestRole["IngestRole<br/>execution role"]
        ApiRole["ApiRole<br/>execution role"]
        PatientsTable[("PatientsTable<br/>DynamoDB")]
        ReadingsTable[("ReadingsTable<br/>DynamoDB, TTL 7 days")]
        AlertsTable[("AlertsTable<br/>DynamoDB, GSI1, GSI2")]
        IngestLogGroup["IngestLogGroup<br/>CloudWatch Logs, 7 days"]
        ApiLogGroup["ApiLogGroup<br/>CloudWatch Logs, 7 days"]
    end

    sim -. "POST /readings, SigV4-signed [planned: SIM-03]" .-> HttpApi
    browser -. "load the hosted dashboard [planned: WEB-09]" .-> FrontendDistribution
    FrontendDistribution -- "read files through" --> FrontendOriginAccessControl
    FrontendOriginAccessControl --> FrontendBucket
    FrontendBucketPolicy -- "allows" --> FrontendBucket
    browser -- "sign in" --> UserPoolClient
    UserPoolClient --> UserPool
    browser -- "GET every 3 s (CORS)" --> HttpApi
    HttpApi -- "POST /readings" --> IngestFunction
    HttpApi -- "dashboard routes" --> ApiFunction
    IngestFunction -- "runs as" --> IngestRole
    ApiFunction -- "runs as" --> ApiRole
    IngestFunction -. "write [planned: ING-03]" .-> ReadingsTable
    IngestFunction -. "update current state [planned: ING-03]" .-> PatientsTable
    IngestFunction -. "create alerts [planned: ALR-04]" .-> AlertsTable
    ApiFunction -- "Scan (3 items)" --> PatientsTable
    ApiFunction -- "Query by patient" --> ReadingsTable
    ApiFunction -- "Query GSI2, Update" --> AlertsTable
    IngestFunction -- "logs" --> IngestLogGroup
    ApiFunction -- "logs" --> ApiLogGroup
```

Today the dashboard runs locally with `npm run dev`. A local page can use
fixture responses for layout checks because the deployed API permits
cross-origin reads from the stack's CloudFront origin only. Serving the
dashboard from that origin is the planned `WEB-09` step.

## What each part does

| Part | In plain language |
|---|---|
| **Simulator** | A Python program that pretends to be three bedside devices. Every few seconds it sends one batch with a reading for each patient. Scenarios such as `falling_oxygen` make one vital sign drift so alerts can be demonstrated. |
| **`HttpApi`** | The single front door. It sends `POST /readings` to the ingest function and the four dashboard routes to the API function. It rejects a `POST /readings` that is not signed with AWS credentials (SigV4) before any code runs. CORS permits cross-origin reads only from this stack's CloudFront origin. |
| **`IngestFunction`** | Checks each incoming reading against the data dictionary and reports which were rejected and why, without echoing patient values. Storing the good readings is `[planned: ING-03]`. |
| **`ApiFunction`** | Answers the dashboard: the current state of all patients, a patient's reading history, the alert list, and acknowledging or resolving an alert. |
| **`IngestRole`, `ApiRole`** | The execution roles each function runs as. `IngestRole` allows logging, `PutItem` on readings and `UpdateItem` on patients. `ApiRole` allows logging, `Scan` on patients, `Query` on readings and on the alerts `GSI2` index, and `GetItem`/`UpdateItem` on alerts. Neither can touch another contributor's tables. |
| **`PatientsTable`** | One item per patient holding the latest vitals and when they arrived. Connection state (`connected`, `delayed`, `disconnected`) is not stored; the API function works it out from `latest_reading_at` on every request. |
| **`ReadingsTable`** | Every reading, keyed by patient and time, so history is a single fast Query. Items delete themselves after seven days. |
| **`AlertsTable`** | One item per alert with its severity and lifecycle (`active` → `acknowledged` → `resolved`). `GSI2` lists alerts by status, newest first. |
| **`FrontendBucket`, `FrontendDistribution`** | The bucket privately stores the built dashboard; CloudFront serves it over HTTPS and, through `FrontendOriginAccessControl` and `FrontendBucketPolicy`, is the only thing allowed to read it. Uploading the build is `[planned: WEB-09]`. |
| **`UserPool`, `UserPoolClient`** | Sign operators in and issue the token the dashboard sends with `GET /patients`. Checking that token at the API is `[planned: AUT-03]`. |
| **`IngestLogGroup`, `ApiLogGroup`** | Keep each function's logs for seven days. The API function writes one structured log line per request with no patient values; the ingest function's per-request line is `[planned: ING-06]`. |

## Request flows

### 1. A device reading arrives

```mermaid
sequenceDiagram
    autonumber
    participant S as Simulator
    participant G as HttpApi
    participant I as IngestFunction
    participant R as ReadingsTable
    participant P as PatientsTable
    S->>S: sign the request with AWS credentials, SigV4 [planned: SIM-03]
    S->>G: POST /readings {"readings": [...]} (1-50 readings)
    G->>G: check the SigV4 signature
    alt unsigned or badly signed
        G-->>S: 403 Forbidden from API Gateway (no project code runs)
    else signed by an allowed identity
        G->>I: invoke with the request
        I->>I: validate the batch, then each reading
        alt body is not a valid batch
            I-->>S: 400 INVALID_BATCH
        else batch is valid
            I->>R: store each valid reading [planned: ING-03]
            I->>P: update that patient's latest state [planned: ING-03]
            I-->>S: 200 {accepted, rejected, duplicate, errors}
        end
    end
```

In plain language:

1. The simulator signs the request with its AWS credentials (SigV4)
   `[planned: SIM-03]`; the simulator cannot sign yet.
2. It sends a batch of 1 to 50 readings to `POST /readings`.
3. API Gateway checks the signature. An unsigned or badly signed request gets
   `403 Forbidden` from API Gateway itself, outside the project's error
   envelope, and the ingest function never runs.
4. A signed request reaches the ingest function. If the batch as a whole is
   broken (not JSON, no `readings` list, or the wrong number of readings), the
   reply is `400 INVALID_BATCH`.
5. Otherwise every reading is checked on its own. A bad reading (for example
   `spo2` out of range) is counted as rejected and named in `errors`, but it
   does not stop the good readings in the same batch.
6. Good readings are written to `readings`, and the patient's current state in
   `patients` is updated `[planned: ING-03]`. Today they are validated and
   counted, but not stored. Later steps add duplicate detection
   `[planned: ING-04]`, protection against an older reading overwriting a newer
   one `[planned: ING-05]`, and alert rules `[planned: ALR-02…ALR-04]`.
7. For a valid batch the reply is `200` after successful processing, with counts
   that satisfy
   `accepted + rejected + duplicate` equals the number of readings sent.
   If the function encounters an unexpected failure, it returns
   `500 INTERNAL_ERROR`.

### 2. The dashboard shows patients and alerts

```mermaid
sequenceDiagram
    autonumber
    participant B as Browser (React dashboard)
    participant C as UserPool
    participant G as HttpApi
    participant A as ApiFunction
    participant D as DynamoDB tables
    B->>B: load the dashboard from CloudFront [planned: WEB-09]
    B->>C: sign in
    C-->>B: token (JWT)
    loop every 3 seconds
        B->>G: GET /patients (Authorization: Bearer token)
        G->>G: check the token [planned: AUT-03]
        G->>A: invoke
        A->>D: read the three patients
        A->>A: work out connection state from latest_reading_at
        A-->>B: 200 [three patients]
    end
    B->>G: GET /patients/P002/readings?limit=100
    G->>A: invoke
    A->>D: Query readings for P002, newest first
    A-->>B: 200 [readings]
    B->>G: GET /alerts?status=active
    G->>A: invoke
    A->>D: Query alerts GSI2 by status
    A-->>B: 200 [alerts, newest first]
```

In plain language:

1. The operator opens the CloudFront address and the browser downloads the
   dashboard `[planned: WEB-09]`. Today it runs locally with `npm run dev`.
2. The operator signs in with Cognito and receives a token.
3. Every three seconds the dashboard calls `GET /patients`, sending the token.
   API Gateway does not check it yet `[planned: AUT-03]`. The API function
   reads the three patients and labels each device `connected` (last reading
   under 15 s ago), `delayed` (15-30 s) or `disconnected` (over 30 s).
4. Opening a patient calls `GET /patients/{patient_id}/readings`, which reads
   only that patient's readings, newest first, up to `limit` (default 100, at
   most 500).
5. The alert panel calls `GET /alerts`, optionally filtered by `status`.

### 3. An operator acknowledges, then resolves, an alert

```mermaid
sequenceDiagram
    autonumber
    participant B as Browser
    participant G as HttpApi
    participant A as ApiFunction
    participant L as AlertsTable
    B->>G: PATCH /alerts/{alert_id} {"action": "acknowledge"} [planned dashboard button: WEB-07]
    G->>A: invoke with the caller's token claims [planned: AUT-03]
    alt no signed-in user in the claims
        A-->>B: 401 UNAUTHENTICATED
    else signed in
        A->>L: if status = active, set status = acknowledged, acknowledged_by, acknowledged_at
        alt condition held
            A-->>B: 200 alert (acknowledged, resolved_at null)
        else condition failed
            A->>L: look up why
            A-->>B: 404 NOT_FOUND (no such alert) or 400 INVALID_ALERT_TRANSITION
        end
    end
    B->>G: PATCH /alerts/{alert_id} {"action": "resolve"} [planned dashboard button: WEB-07]
    G->>A: invoke with the caller's token claims [planned: AUT-03]
    alt no signed-in user in the claims
        A-->>B: 401 UNAUTHENTICATED
    else signed in
        A->>L: if status = acknowledged, set status = resolved, resolved_at
        alt condition held
            A-->>B: 200 alert (resolved, acknowledged_by and acknowledged_at unchanged)
        else condition failed
            A->>L: look up why
            A-->>B: 404 NOT_FOUND (no such alert) or 400 INVALID_ALERT_TRANSITION
        end
    end
```

In plain language:

1. An alert moves one way only: `active` → `acknowledged` → `resolved`.
2. **Acknowledge.** The API function makes one conditional update: only if the
   alert is still `active`, it sets the status to `acknowledged` and records
   who (`acknowledged_by`, from the sign-in token, never from the request
   body) and when (`acknowledged_at`). The reply is the updated alert, with
   `resolved_at` still `null`.
3. **Resolve.** Another conditional update: only if the alert is
   `acknowledged`, it sets the status to `resolved` and records
   `resolved_at`. It does not touch `acknowledged_by` or `acknowledged_at`, so
   the reply still shows who acknowledged the alert and when.
4. If the condition fails, the function looks the alert up once to decide the
   answer: `404 NOT_FOUND` if it does not exist, otherwise
   `400 INVALID_ALERT_TRANSITION` (for example resolving an `active` alert).
   Because each step is a single conditional update, if two operators click at
   once only one succeeds and the other gets the `400`.
5. The route is merged, but two pieces around it are planned. The token claims
   arrive only once API Gateway checks the token `[planned: AUT-03]`; until
   then every call gets `401`. The dashboard buttons are
   `[planned: WEB-07]`.

## Built today versus planned

| Piece | Status | Owning task |
|---|---|---|
| Tables, functions, execution roles, HTTP API, all five routes | Merged | `DAT-02`…`DAT-04`, `ING-01`, `API-02`…`API-06` |
| Validation of incoming readings | Merged | `ING-02` |
| SigV4 signature required on `POST /readings` | Merged | `AUT-04` |
| CORS for the CloudFront origin | Merged | `API-07` |
| Dashboard sign-in and sign-out | Merged | `AUT-06` |
| Dashboard patient overview, detail and alert panel | Merged | `WEB-02`, `WEB-05`, `WEB-06` |
| Simulator signs its requests | Planned | `SIM-03` |
| Storing readings and updating patient state | Planned | `ING-03` |
| Duplicate and out-of-order protection | Planned | `ING-04`, `ING-05` |
| Ingest per-request log line | Planned | `ING-06` |
| Alert rules and alert creation | Planned | `ALR-02`…`ALR-04` |
| Token checked on the dashboard routes | Planned | `AUT-03` |
| Acknowledge and resolve buttons | Planned | `WEB-07` |
| Dashboard hosted on CloudFront | Planned | `WEB-09` |

Update this table, and the matching `[planned: TASK]` marks above, when one of
these tasks merges.
