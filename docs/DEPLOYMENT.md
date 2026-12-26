# Twiggy Genie deployment

The current deployment uses Render for FastAPI/MCP, Neon for persistent
PostgreSQL, and Vercel for the Next.js frontend:

- Genie: <https://twiggy-genie-drju.vercel.app/>
- MCP: <https://twiggy-genie-drju.vercel.app/mcp>
- Render API: <https://twiggy-genie-api-80w7.onrender.com>

Provider secrets are configured outside the repository. The steps below are
for reviewing or recreating the deployment; do not create duplicate services
if you are using these endpoints.

## Availability and persistence

The Render Blueprint is configured for the Free web-service plan. A free Render
service sleeps after 15 minutes without inbound traffic and takes about a
minute to wake. Its local filesystem is ephemeral, so the app is configured to
fail at startup if production has no PostgreSQL `DATABASE_URL`; never deploy
with SQLite. The Free plan includes 750 running instance-hours per workspace
per calendar month. A service can be suspended if the workspace exhausts that
allowance.

Neon Free currently includes 100 compute-unit hours, 1 GB of database storage,
and 5 GB of public network transfer per project per month. Compute suspends
after five idle minutes and resumes on connection; exceeding the compute or
transfer allowance can suspend database access until the quota resets or the
plan changes. Free plans have no uptime SLA. These limits can change, so check
the provider pages before deployment:

- [Render free instance limits](https://render.com/docs/free)
- [Neon plans and quotas](https://neon.com/docs/introduction/plans)
- [Vercel Hobby limits](https://vercel.com/docs/plans/hobby)
- [Vercel Terms of Service](https://vercel.com/legal/terms)
- [Vercel external-origin rewrites](https://vercel.com/docs/routing/rewrites)
- [Vercel function duration](https://vercel.com/docs/functions/configuring-functions/duration)

The free setup can wake on demand without manual intervention, but it does not
guarantee uninterrupted availability or a fast first request. For predictable
response times, use a paid always-on Render instance and a Neon plan with
appropriate compute limits. There is no scheduled 31 January 2027 shutdown in
this configuration, but provider terms and quotas can change. Vercel Hobby is
for personal or non-commercial use and has monthly quotas. Groq rate limits are
separate from host limits.

Genie conversations, order sessions, previews, constraints, carts, and orders
are stored in PostgreSQL. Render restarts therefore do not erase them. The MCP
HTTP transport itself is process-local; MCP clients should reconnect and
initialize a new transport session after a backend restart.

## Initial setup or redeployment

1. Make sure the project is in a GitHub repository and that `.env` files and
   API keys are not staged. Root `.gitignore` excludes `.env` and `.env.*`;
   the frontend also ignores its local environment files.
2. Create a dedicated Neon project. In its dashboard, copy the PostgreSQL
   connection string (the pooled connection option is suitable). Keep it
   private. The backend accepts Neon’s `postgresql://` URL and selects the
   installed `psycopg` driver automatically.
3. Seed the Neon database from the project dataset before testing the app.
   From PowerShell:

   ```powershell
   cd <your-clone>\backend
   python -m pip install -r ..\requirements.txt
   $secureUrl = Read-Host "Paste the Neon connection string" -AsSecureString
   $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureUrl)
   try {
       $env:DATABASE_URL = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
       $env:APP_ENV = "production"
       $env:TWIGGY_DISABLE_DOTENV = "1"
       python -m app.seed
       if ($LASTEXITCODE -ne 0) { throw "Database seeding failed." }
   } finally {
       Remove-Item Env:DATABASE_URL -ErrorAction SilentlyContinue
       [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
       Remove-Variable secureUrl, pointer -ErrorAction SilentlyContinue
   }
   ```

   This seeds/upserts the restaurants and dishes without deleting other rows.
   Prefer a fresh database for the first deployment; rerunning the script
   updates matching dataset IDs.

## Deploy the backend to Render

1. Sign in to [Render](https://dashboard.render.com/) and choose **New**
   → **Blueprint**.
2. Connect the GitHub repository and select the branch containing `render.yaml`.
   Render should detect the Blueprint and show the `twiggy-genie-api` web
   service. Choose the Free plan if asked, then create/deploy it.
3. In the service’s **Environment** settings, enter these values when prompted
   for the Blueprint’s unsynchronized variables:
   - `DATABASE_URL`: the Neon connection string.
   - `LLM_API_KEY`: the Groq API key. Enter it only in Render’s dashboard.
   - `LLM_MODEL`: the Groq model identifier you have configured and verified.
4. Wait for the deploy to become **Live**. The current backend hostname is
   `twiggy-genie-api-80w7.onrender.com`. If Render assigns a different hostname,
   update all of
   `PUBLIC_BASE_URL`, `MCP_ISSUER_URL`, `MCP_RESOURCE_URL`, `GENIE_MCP_URL`,
   and `MCP_ALLOWED_HOSTS` to match that hostname. Use `https://` for URL
   values and only the hostname (no scheme or path) in `MCP_ALLOWED_HOSTS`.
5. Verify the health check from PowerShell:

   ```powershell
   $api = "https://twiggy-genie-api-80w7.onrender.com"
   Invoke-RestMethod "$api/health"
   ```

   Expected result: `status` is `ok`. `APP_ENV=production` makes startup fail
   explicitly if `DATABASE_URL` is absent or not PostgreSQL.

## Deploy the frontend to Vercel

1. Sign in to [Vercel](https://vercel.com/) and choose **Add New**
   → **Project**. Import the same GitHub repository.
2. Set **Root Directory** to `frontend`. Leave the framework as Next.js and
   use the detected `npm run build` command.
3. Add `BACKEND_API_URL` with the Render HTTPS origin, for example
   `https://twiggy-genie-api-80w7.onrender.com` (no trailing slash). Set it for
   Production and Preview if you intend to use both.
4. Deploy. The existing Next.js rewrite forwards `/api/*` to Render, including
   the streaming chat endpoint. Authenticated API and MCP responses are marked
   `private, no-store` so an external rewrite/CDN cannot reuse user-specific
   responses.
5. Open the Vercel URL, sign up, and check chat, cart, preview, approval and
   order tracking. The LLM key stays on Render and is never a frontend
   environment variable.

## Check MCP on the public HTTPS endpoint

1. Get a fresh test user/token:

   ```powershell
   $profile = @{
       diet = "veg"
       allergens = @("peanut")
       city = "Bengaluru"
       budget = 500
   } | ConvertTo-Json
   $tokenResponse = Invoke-RestMethod `
       -Method Post `
       -Uri "$api/api/eval/token" `
       -ContentType "application/json" `
       -Body $profile
   $token = $tokenResponse.token
   ```

2. Start the official Inspector locally:

   ```powershell
   npx @modelcontextprotocol/inspector
   ```

3. In Inspector, select **Streamable HTTP**, set the URL to
   `https://twiggy-genie-api-80w7.onrender.com/mcp`, and add the request header
   `Authorization: Bearer <token>`. Connect and call `tools/list`, then try
   `search_restaurants`. The Blueprint allows localhost Inspector origins and
   restricts the HTTP Host to the configured Render host.
   For a browser-based MCP client on another origin, add that exact origin to
   `MCP_ALLOWED_ORIGINS`; do not allow every origin with `*`. The public Vercel
   MCP URL is `https://twiggy-genie-drju.vercel.app/mcp`.
4. Also verify the unauthenticated route is rejected:

   ```powershell
   Invoke-WebRequest "$api/mcp" -Method Get
   ```

   A non-success response is expected without a valid MCP bearer token.

To run the PostgreSQL concurrency test, use a separate Neon test database (not
the production database). From PowerShell in `backend`:

```powershell
$secureUrl = Read-Host "Paste the dedicated Neon test connection string" -AsSecureString
$pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureUrl)
try {
    $env:TEST_DATABASE_URL = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
    python -m pytest tests/test_neon_concurrency.py -q
    if ($LASTEXITCODE -ne 0) { throw "The concurrency test failed." }
} finally {
    Remove-Item Env:TEST_DATABASE_URL -ErrorAction SilentlyContinue
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
    Remove-Variable secureUrl, pointer -ErrorAction SilentlyContinue
}
```

Without `TEST_DATABASE_URL`, this integration test is skipped and never falls
back to `DATABASE_URL` or a project `.env` value.

## Restart and streaming checks

Automated test `test_genie_and_order_state_survive_database_engine_restart`
stores a conversation, pending preview, confirmation, and profile/session
constraints, disposes the database engine, reopens the same database, and
checks that the state remains. Run the deployment-focused tests with:

```powershell
cd <your-clone>\backend
python -m pytest tests/test_deployment.py
```

For an end-to-end Render check, keep the Genie tab open, create a preview
without confirming it, restart/redeploy the Render service from its dashboard,
wait for `/health` to return `ok`, then send `no` in the same conversation.
The pending preview should still be recognized and safely cleared. Do not send
`yes` during this check because that would place the order.

For streaming, send a chat message from the Vercel app and inspect the browser’s
Network panel: `/api/genie/chat` should return `text/event-stream` and emit
tool/response events progressively. Vercel Hobby functions have a 300-second
maximum duration, but this project proxies chat to Render through an external
rewrite rather than wrapping it in a Vercel function. A public greeting chat
and authenticated MCP initialize/tools-list check were verified on 26 Dec
2026; order placement was not part of that smoke check.

## Schema and data operations

The app creates missing tables on startup with SQLAlchemy `create_all`; this
supports a fresh Neon database but does not migrate changed columns in an
existing schema. Introduce a migration before deploying future model changes.
The seed command is intentionally a separate, manual step and is not run
automatically on each web-service restart.
