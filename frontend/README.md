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
value, the scaffold reports that the API base URL is not configured and remains
usable.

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

Production deployment is owned by WEB-09. Local runs show the scaffold; browser
access to a deployed API depends on the CORS rule owned by API-07 for the
CloudFront origin.
