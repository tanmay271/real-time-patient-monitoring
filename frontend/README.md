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
