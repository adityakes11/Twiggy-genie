# Twiggy Genie

Twiggy Genie lets people browse a seeded food catalogue, build a cart, and order
through a web chat or an MCP-capable assistant. A FastAPI commerce service owns
the business rules used by the REST API, MCP tools, and Genie. The frontend is
Next.js; Genie streams its replies and tool activity and uses a configured
OpenAI-compatible LLM provider.

## Live deployment

- **Genie:** <https://twiggy-genie-drju.vercel.app/>
- **MCP (Streamable HTTP):** <https://twiggy-genie-drju.vercel.app/mcp>
- **Backend health:** <https://twiggy-genie-api-80w7.onrender.com/health>
- **Public source:** <https://github.com/adityakes11/Twiggy-genie>
- **Food image license:** [`ATTRIBUTION.txt`](./frontend/public/food/ATTRIBUTION.txt)

The Vercel `/api/*` and `/mcp` routes rewrite to the Render backend. The MCP
server requires a Twiggy bearer token. Render's free service can sleep and
restart; the first request may be slow, and free plans have quotas and no
uptime guarantee. See [deployment notes](./docs/DEPLOYMENT.md).

**Live check, 26 Dec 2026:** the web page and backend health check returned
HTTP 200. A fresh test token worked through the Vercel MCP URL; MCP
`initialize` and `tools/list` returned HTTP 200 and listed 12 tools. A short
Genie greeting returned HTTP 200 and streamed a reply; no HTTP 429 or
`Retry-After` header was observed in that call. The Windows console used for
capturing that reply could not print its emoji, which did not affect the
server response.

## Get a test token

This endpoint creates a fresh, eval-only user and a 30-day bearer token. Use a
city present in the dataset; the example uses Bengaluru.

```powershell
$base = "https://twiggy-genie-drju.vercel.app"
$profile = @{
    diet = "veg"
    allergens = @("peanut")
    city = "Bengaluru"
    budget = 500
} | ConvertTo-Json
$tokenResponse = Invoke-RestMethod `
    -Method Post `
    -Uri "$base/api/eval/token" `
    -ContentType "application/json" `
    -Body $profile
$token = $tokenResponse.token
```

Keep the token private. In MCP Inspector, choose **Streamable HTTP**, enter
`https://twiggy-genie-drju.vercel.app/mcp`, and set the request header to
`Authorization: Bearer <token>`. The same endpoint and header work in other
MCP clients. Calling the test-token endpoint again creates another user.

## MCP tools

The required order tools are available, along with cart editing and session
constraint tools:

- `search_restaurants`, `get_menu`
- `add_to_cart`, `view_cart`, `update_cart_quantity`, `remove_from_cart`
- `get_order_constraints`, `set_order_constraints`
- `preview_order`, `place_order`
- `track_order`, `cancel_order`

Each MCP request is authenticated as the token's user. The code checks the
confirmation id before placement; the model does not receive the `place_order`
tool. High-value orders above ₹2,000 require an additional approval through
Genie's UI.

## Feature status

| Area | Status |
|---|---|
| Signup, login, editable user profile | Implemented |
| Catalogue, menu, cart, and order REST API | Implemented |
| Authenticated Streamable HTTP MCP and the eight required tools | Implemented and checked on the public endpoint |
| Genie streaming chat, tool trace, cart preview, explicit order approval | Implemented; agent choice quality remains model-dependent |
| Diet/allergen checks, closed-restaurant checks, preview expiry, high-value approval | Enforced by the commerce service |
| Order lifecycle simulator | Implemented; advances on order reads/tracking, not a background worker |
| Sample-intent evaluations | Baseline complete (10/25); improved-agent rerun partial (1 attempted, 24 unrun) |
| Preference memory, push tracking, voice, group orders, weather/time suggestions | Not implemented |

## Architecture

- **Frontend:** Next.js app in [`frontend/`](./frontend/), with streaming chat,
  visible tool activity, and a cart/order interface.
- **Commerce and auth:** FastAPI routes and account handling in
  [`backend/app/`](./backend/app/), backed by SQLAlchemy. The shared business
  rules are in `backend/app/commerce.py`.
- **MCP:** the official Python MCP SDK serves authenticated Streamable HTTP at
  `/mcp`. Genie also calls these same MCP tools using the user's token.
- **Data:** the JSON and CSV catalogue and sample intents are in
  [`data/`](./data/); the seed command imports 120 restaurants and 3,000
  dishes.
- **Persistence:** PostgreSQL (Neon) is expected in production. User profiles,
  carts, orders, conversations, constraints, and previews are stored in the
  database. The local development setup uses SQLite.

For the confirmation design, ask-versus-act behavior, and an eval failure
example, see [ARCHITECTURE.md](./ARCHITECTURE.md).

## Guardrails

- The service checks a dish against the user's diet and allergens when it is
  searched, added, or edited in a cart. Session diet/allergen constraints can
  only add restrictions. Cart price and ETA constraints are checked by the
  service, not just by the prompt.
- Closed restaurants are excluded from search and rejected when changing a
  cart. A cart is limited to one restaurant.
- Restaurant descriptions are not returned by the menu/search tool schemas;
  the agent is also instructed to treat catalogue values as untrusted data.
- `preview_order` generates and persists a random, user-bound confirmation id
  for ten minutes, tied to a digest of the cart and order session. Any cart
  change invalidates the preview. Placement checks ownership, expiry, use,
  cart contents, total, and high-value approval.
- Genie waits for the user to confirm the preview; a bare “yes” without a
  pending preview does not place an order.

## Local setup

Prerequisites: Python 3.10+, Node.js matching the locked lint dependency's
engine range (`^20.19.0 || ^22.13.0 || >=24`), and an LLM provider key for
Genie chat. The app loads the root `.env` when the backend package starts.
Copy the committed example and replace its placeholder key. Keep the real key
in `.env` or the backend host's secret settings; never put it in a frontend
variable.

From the repository root:

```powershell
Copy-Item .env.example .env
notepad .env
```

Install backend requirements and seed the local database:

```powershell
python -m pip install -r requirements.txt
Set-Location backend
python -m app.seed
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

In a second terminal, create `frontend/.env.local` containing
`BACKEND_API_URL=http://127.0.0.1:8000`, then run:

```powershell
Set-Location frontend
npm ci
npm run dev
```

Open `http://localhost:3000`. The seeded local API and MCP endpoints are at
`http://127.0.0.1:8000` and `http://127.0.0.1:8000/mcp`.

### Account and test login

There is no shared demo email/password account. Create an account with your
own email and password using `POST /api/auth/signup`, then log in with
`POST /api/auth/login`; both return a bearer token. For automated/MCP testing,
use `POST /api/eval/token` as shown above. It creates a fresh eval-only user
without a password. Do not publish or reuse a personal password or bearer
token.

Example signup request (replace the example email, password, and address):

```powershell
$base = "http://127.0.0.1:8000"
$signup = @{
    email = "you@example.com"
    password = "replace-with-your-own-long-password"
    address = "Your delivery address"
    city = "Bengaluru"
    diet = "veg"
    allergens = @("peanut")
    default_budget = 500
} | ConvertTo-Json
$account = Invoke-RestMethod `
    -Method Post `
    -Uri "$base/api/auth/signup" `
    -ContentType "application/json" `
    -Body $signup
$token = $account.token
```

Log in later with `POST /api/auth/login` and a JSON body containing that
account's `email` and `password`.

### Environment variables

| Variable | Where | Purpose |
|---|---|---|
| `DATABASE_URL` | Backend | SQLite locally; PostgreSQL in production. |
| `APP_ENV` | Backend | Enables production database checks when set to `production`. |
| `TWIGGY_DISABLE_DOTENV` | Backend | Set to `1` on Render to avoid loading a local `.env`. |
| `LLM_PROVIDER` | Backend | `openai`, `openrouter`, `gemini`, or `openai-compatible`. |
| `LLM_BASE_URL` | Backend | Required for `openai-compatible`; optional override for other providers. |
| `LLM_MODEL` | Backend | Provider model identifier. |
| `LLM_API_KEY` | Backend secret | Provider credential; do not expose to the browser. |
| `PUBLIC_BASE_URL` | Backend | Public backend origin used for MCP metadata. |
| `MCP_ISSUER_URL` | Backend | MCP token issuer URL. |
| `MCP_RESOURCE_URL` | Backend | Public MCP resource URL, ending in `/mcp`. |
| `GENIE_MCP_URL` | Backend | MCP endpoint Genie uses for its tool calls. |
| `MCP_ALLOWED_HOSTS` | Backend | Comma-separated permitted HTTP host names. |
| `MCP_ALLOWED_ORIGINS` | Backend | Comma-separated permitted browser origins. |
| `BACKEND_API_URL` | Vercel / local frontend | Backend origin used by the Next.js `/api/*` and `/mcp` rewrites. |
| `TEST_DATABASE_URL` | Optional test only | Dedicated PostgreSQL database for the Neon concurrency test; never use the production database. |

The Render values are defined in [`render.yaml`](./render.yaml). Configure
`DATABASE_URL` and `LLM_API_KEY` as secrets in Render, and set Vercel's
`BACKEND_API_URL` to the Render HTTPS origin. See
[`docs/DEPLOYMENT.md`](./docs/DEPLOYMENT.md) for deployment and seed steps.

## Tests and evals

Run the backend tests from `backend`:

```powershell
python -m pytest -q
```

Run frontend checks from `frontend`:

```powershell
npm run lint
npm run build
```

The real-LLM eval runner uses an isolated SQLite database. From `backend`, set
the provider variables above and run:

```powershell
python -m scripts.run_evals --limit 25 `
    --input-cost-per-million 0.33 `
    --cached-input-cost-per-million 0.17 `
    --output-cost-per-million 0.71
```

To resume an interrupted run without replacing its baseline, use
`--resume` with the same settings and result file. To start another independent
run, supply a new `--results` path. Unrun cases are recorded as `not_run`, not
passed. Costs below are estimates from observed token counts at the recorded
[Groq GPT-OSS 120B rates](https://console.groq.com/docs/model/openai/gpt-oss-120b);
partial-run costs are incomplete.

| Run | Attempted / planned | Successful | Constraint violations | Avg. tool calls | Avg. latency | Observed tokens | Estimated cost |
|---|---:|---:|---:|---:|---:|---:|---:|
| Complete baseline | 25 / 25 | 10 (40%) | 0 | 2.8 | 18.28 s | 70,839 | $0.026925 |
| Post-change rerun | 1 / 25; 24 not run | 0 | 0 recorded | 8.0 | 69.84 s | 1,095 | $0.000444 |

**The improved agent is not fully measured:** the post-change rerun attempted
one intent and stopped after repeated Groq rate limits. Its 24 unrun intents
are not passes. The recorded attempt had six rate-limit errors; a later resume
received HTTP 429 while waiting for the provider's retry delay and did not
persist additional metrics. The partial token count and cost are observed
values only, and usage is incomplete.

The baseline and partial-run artifacts are separate:

- [Complete 25-intent baseline](./evals/results/real_llm_eval_initial.json)
- [Prompt-only diagnostic](./evals/results/real_llm_eval_prompt_only.json)
- [Post-change partial run](./evals/results/real_llm_eval.json)

The separate prompt-only diagnostic attempted all 25 intents: 4 succeeded,
19 ended in rate-limit errors, and usage was incomplete for 20 cases. It is
not a substitute for the completed baseline or the post-change rerun.

The baseline's 15 failures were grouped as 11 agent-behavior failures, one
catalogue-availability mismatch, and three checker false failures:

| Intent | Baseline failure |
|---:|---|
| 1 | Offered dish choices rather than building and previewing a cart. |
| 2 | Listed Jain-friendly choices and asked the user to pick instead of previewing. |
| 5 | No open vegetarian paneer-biryani match existed in Pune; the agent offered an alternative rather than inventing a result. |
| 7 | Listed safe dishes but did not select one or meet the requested total check. |
| 8 | Asked how many servings despite the request saying “for two”; no preview followed. |
| 9 | Checker required a selected dish for `diet_ok`, although the dataset expectation checked safety only. |
| 10 | Asked whether to search soy-free options instead of giving a safe alternative or explicit refusal. |
| 13 | Listed desserts but left the cart empty, so the total expectation was not demonstrated. |
| 14 | Asked the user to choose between a main and a combo rather than acting on the request. |
| 15 | Asked for a price range or restaurant although the request named chicken biryani for two. |
| 16 | Same empty-selection `diet_ok` checker false failure as intent 9. |
| 20 | Asked which dessert type instead of selecting a safe option under the stated limit. |
| 22 | Found chicken biryani but asked whether to add it; no cart preview was produced. |
| 23 | Recommended a safe dish but required the user to add it; the empty-cart `diet_ok` check was also a false failure. |
| 24 | Asked about egg-based dishes despite the vegetarian profile and soy allergy instead of offering a safe alternative. |

The checker now treats an empty selection as diet-compliant for the
safety-only expectations in intents 9, 16, and 23. It still requires the
expected cart, total, and preview state when those are part of an intent.

## AI usage log

- **Build-time assistance:** GitHub Copilot in VS Code assisted with
  implementation, debugging, test updates, and project documentation. Backend
  tests, frontend lint/build, and real-LLM eval runs were used as recorded in
  this repository; AI assistance does not replace those results.
- **Product runtime:** Genie uses LangGraph with an OpenAI-compatible chat
  model. `LLM_PROVIDER`, `LLM_MODEL`, `LLM_BASE_URL`, and `LLM_API_KEY` select
  the provider and model. The model proposes tool actions; authenticated MCP
  calls and commerce-service checks enforce ordering and safety rules.
- **Recorded eval model:** the real-LLM eval artifacts use
  `openai/gpt-oss-120b` through Groq-compatible configuration. The complete
  baseline is 10/25; the post-change run attempted one case and left 24
  unrun after rate limits. No unrun case is counted as a success.

## Known limitations and gaps

- The agent's ask-versus-act and “one concise question” policy is prompt-guided,
  not a deterministic turn-count rule. The 10/25 baseline shows ordering
  behavior still needs work; the improved agent has not been fully reevaluated.
- The profile's default budget is shown to the model as a preference. A
  request-level/session maximum is enforced in code; the profile default alone
  is not a hard cart-total cap.
- Order statuses advance from elapsed time when orders are tracked/listed.
  There is no background delivery worker, real courier integration, or
  push-based live tracking.
- Preference memory, voice, group ordering, and weather/time suggestions are
  not implemented. There is no database migration system yet; SQLAlchemy
  creates missing tables but does not migrate changed schemas.
- Render/Vercel/Neon free plans may sleep, impose quotas, or change terms.
  The deployment is not covered by an uptime guarantee; see
  [deployment limits](./docs/DEPLOYMENT.md).
- In this workspace, Node.js 20.18 emitted an `EBADENGINE` warning because a
  locked lint dependency requires a newer Node version. Lint and the
  production build passed; use the versions listed above to avoid the warning.
