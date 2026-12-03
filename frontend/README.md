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

Once the API is part of the template, get your stack's API invoke URL from its
CloudFormation outputs and set `VITE_API_BASE_URL` to that value in `.env`
only. Never put the URL in a committed file. The value is read at build time and
is public in the browser bundle, so it must not contain secrets. With no valid
value, the page reports that the API base URL is not configured. When configured,
the overview shows cards for all three synthetic patients and polls `GET /patients`
every 3 s, updating the values without reloading the page. Polls never overlap:
if one takes longer than 3 s, the next starts as soon as it settles. A request
still pending after 10 s is abandoned. Failed polls leave the last displayed
values in place.

The Active alerts panel polls `GET /alerts?status=active` every 3 s using
the same polling rules as the patient overview. It lists critical alerts first,
then warnings, with the newest alerts first within each severity. Creation times
that match the UTC wire format are shown as received with a trailing `Z`. The
panel displays “Waiting for alert data.” until the first successful response and
“No active alerts.” when a successful response contains no active records. If
active records arrive and none has a usable ID, the panel displays “The panel
could not display the active alert records it received.” AUT-03 will require a
Cognito JWT for `GET /alerts`, and AUT-06 will add the token to browser requests.
Between those changes, requests will fail and the panel will stay in the waiting
state on page load.

Setting the invoke URL alone does not show live values on a local page. The
deployed API has no CORS rule, and API-07 plans a rule for the CloudFront origin
only, so API-07 will not enable localhost. A local page calling the deployed API
shows the three cards with placeholders. Local viewing of values needs an HTTPS
endpoint that allows the local origin, or intercepted responses.

Build and preview the static frontend with:

```powershell
npm run build
npm run preview
```

To upload a production build, run the command from this directory, replacing
`<Env>` with your stack's `Env` value:

```powershell
aws s3 sync dist s3://patient-monitoring-<Env>-frontend
```

Production deployment is owned by WEB-09. A local page calling the deployed API
shows the three cards with placeholders; API-07's planned CloudFront-origin CORS
rule does not enable localhost.
