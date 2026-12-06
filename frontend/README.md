# Frontend

The dashboard uses Node 20 LTS, pinned in `.nvmrc`. `npm ci` installs
dependencies from the committed lockfile.

Run these commands from `frontend/`. In PowerShell, copy the example
environment file and start the development server:

```powershell
Copy-Item .env.example .env
npm ci
npm run dev
```

## Sign in

Set `VITE_COGNITO_USER_POOL_ID` from the `CognitoUserPoolId` stack output and
`VITE_COGNITO_USER_POOL_CLIENT_ID` from `CognitoUserPoolClientId` in the gitignored
`frontend/.env`. Set both before starting Vite or building the dashboard. The app
reports that sign-in is unconfigured if either value is missing or malformed.

Sign in with the email address and permanent password of your project Cognito
account. The dashboard restores your session after a page reload. **Sign out**
clears the session and stops dashboard polling.

For administrator setup and password resets, see [Demo user setup](../docs/demo-users.md).

Once the Cognito variables are set, dashboard requests carry a bearer ID token.
Point `VITE_API_BASE_URL` only at this project's API. Use intercepted responses
for local mock data so the token stays out of requests to third-party hosts.

## API setup

Once the API is part of the template, get your stack's API invoke URL from its
CloudFormation outputs and set `VITE_API_BASE_URL` to that value in `.env`
only. Never put the URL in a committed file. The value is read at build time and
is public in the browser bundle, so it must not contain secrets. With no valid
value, the signed-in page reports that the API base URL is not configured. When
configured, the overview shows cards for all three synthetic patients and polls `GET /patients`
every 3 s, updating the values without reloading the page. Polls never overlap:
if one takes longer than 3 s, the next starts as soon as it settles. A request
still pending after 10 s is abandoned. A `401` response signs you out. Other poll
failures leave the last displayed values in place.

The Active alerts panel polls `GET /alerts?status=active` every 3 s using
the same polling rules as the patient overview. It lists critical alerts first,
then warnings, with the newest alerts first within each severity. Creation times
that match the UTC wire format are shown as received with a trailing `Z`. The
panel displays “Waiting for alert data.” until the first successful response and
“No active alerts.” when a successful response contains no active records. If
active records arrive and none has a usable ID, the panel displays “The panel
could not display the active alert records it received.” The dashboard sends
the signed-in user's ID token when it requests the overview, readings, or
alerts from the API.

Use **Acknowledge** in the Active list, then switch the alert list to
**Acknowledged** to see alerts that can be resolved. Each action shows a
confirmation or failure. The browser sends the signed-in user's ID token
with each update request.

The API's CORS configuration allows only the CloudFront distribution origin.
Because localhost is outside that rule, setting the invoke URL on a local page
still leaves the three cards showing placeholders. Local viewing of values
needs an HTTPS endpoint that allows the local origin, or intercepted responses.

The patient detail view uses Recharts to show SpO2, heart rate, temperature and
blood pressure for one selected patient (`P001`, `P002` or `P003`) at a time.
It polls `GET /patients/{patient_id}/readings` every 3 s without a page reload,
using the route’s default limit of 100 readings. The API returns readings newest
first, and the charts plot them in time order, with the oldest on the left and
each point labelled with its UTC time. A failed poll keeps the last chart on
screen. A successful response with no usable readings shows “No readings to chart yet.”
These charts are an educational prototype and are not medical guidance. The same
CORS restriction applies, so a local page calling the deployed API shows the chart
empty state.

Build and preview the static frontend with:

```powershell
npm run build
npm run preview
```

## Layout check at presentation viewport sizes (`WEB-10`)

The dashboard puts three patient summaries first, the alert queue next, and
the four trend charts in a 2 x 2 grid below. Patient status uses text and a
symbol as well as colour. Select a patient ID to jump to that patient's trends.
The page fits 1024 x 768 through 1920 x 1080 without horizontal scrolling;
wide alert tables can scroll within their panel.

To check the layout without a stack or a sign-in, run `npm run dev` and open
`http://localhost:5173/layout-preview.html`. That page renders the real
dashboard with synthetic data and a stand-in sign-in session; it makes no
network requests and is not part of `npm run build`. Add `?signed_out=1` to
inspect the sign-in screen without a Cognito user.

During `TST-11` rehearsal, open the deployed dashboard on the actual
presentation laptop connected to the projector. Record the resolution and
readability check before the presentation; this does not block the WEB-10
code merge.

## Publish through CloudFront (`WEB-09`)

Use Node 20 and the AWS CLI profile for the deployed stack. Run this from the
repository root, with the exact stack name you intend to publish to:

```powershell
.\scripts\deploy-frontend.ps1 -StackName 'patient-monitoring-<your-name>'
```

The release command reads the API URL, Cognito pool, and app client from the
selected stack, installs the locked dependencies, and builds the frontend.
Before building, it checks the deployed JWT and IAM route settings and the
CloudFront-only CORS configuration for that stack.
It uses `aws s3 sync` to upload assets to that stack's private bucket before
publishing `index.html`.
Old assets remain available to browsers that still have an earlier page. The
command invalidates `/` and `/index.html` and waits for CloudFront to finish.
[CloudFront invalidation reference](https://docs.aws.amazon.com/cli/latest/reference/cloudfront/create-invalidation.html)

Open the returned CloudFront address and sign in with a demo user from the
selected pool.
Check that the overview and trends load, the browser sends bearer authentication
to the dashboard API, and sign-out returns to the form. Use the CloudFront site
for this check because the API-07 CORS configuration allows that origin.
