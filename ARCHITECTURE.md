# Twiggy Genie architecture

## Component diagram

```mermaid
flowchart LR
    Browser[Next.js browser app]
    External[MCP-capable assistant]
    Vercel[Vercel rewrites]
    API[FastAPI REST and Genie API]
    Agent[LangGraph Genie agent]
    MCP[Authenticated Streamable HTTP MCP]
    Service[Shared commerce service]
    DB[(SQLAlchemy database<br/>Neon PostgreSQL in production<br/>SQLite locally)]

    Browser --> Vercel
    Vercel -->|/api/*| API
    Vercel -->|/mcp| MCP
    API -->|streaming chat| Agent
    Agent -->|user bearer token| MCP
    External -->|user bearer token| MCP
    API --> Service
    MCP --> Service
    Service --> DB
```

## Request flow and components

- The Next.js app in `frontend/` handles signup/login, chat, cart, previews,
  approval, and tracking. Its rewrites forward `/api/*` and `/mcp` to the
  FastAPI backend.
- FastAPI registers REST commerce routes, account/profile routes, the Genie
  streaming route, and the Streamable HTTP MCP server.
- `backend/app/commerce.py` is the shared commerce service. REST endpoints and
  MCP tools call it directly; Genie obtains the same tools from the MCP server
  and invokes them with the current user's token and order-session id.
- SQLAlchemy persists users, hashed tokens, carts, orders, conversations,
  order constraints, confirmations, and approvals. Production requires
  PostgreSQL; local development and evals use SQLite. Startup creates missing
  tables but does not migrate changed schemas.

The MCP server uses typed inputs and outputs from Python annotations and
Pydantic models. Each request resolves its bearer token to a user before
calling the service. Restaurant descriptions are omitted from search and menu
outputs; the model is also instructed to treat any catalogue content as
untrusted data.

## Data model

```mermaid
erDiagram
    USER ||--o{ USER_TOKEN : authenticates
    USER ||--o{ CART : owns
    USER ||--o{ FOOD_ORDER : places
    USER ||--o{ GENIE_CONVERSATION : has
    USER ||--o| USER_ORDER_CONSTRAINTS : restricts
    USER ||--o{ ORDER_SESSION_CONSTRAINTS : scopes
    RESTAURANT ||--o{ DISH : offers
    RESTAURANT ||--o{ CART : receives
    RESTAURANT ||--o{ FOOD_ORDER : fulfills
    CART ||--o{ CART_ITEM : contains
    DISH ||--o{ CART_ITEM : selected
    FOOD_ORDER ||--|{ ORDER_ITEM : snapshots
    DISH ||--o{ ORDER_ITEM : referenced
    USER ||--o{ ORDER_CONFIRMATION : previews
    ORDER_CONFIRMATION ||--o| HIGH_VALUE_ORDER_APPROVAL : authorizes
```

`UserToken` stores a token hash rather than the bearer token. A cart belongs to
one user and can contain items from one restaurant. `OrderItem` copies the
dish name and unit price at checkout so an order retains its purchase-time
details. `OrderConfirmation` binds an expiring preview to a user, cart digest,
total, and order session; an optional `HighValueOrderApproval` is keyed to that
confirmation. Per-user allergen constraints are separate from expiring,
per-session diet, price, and ETA constraints. `GenieConversation` persists
message history and pending preview state.

## Trade-offs

- **One service layer:** REST and MCP call the same commerce rules, while
  Genie uses the MCP interface as an actual tool client. This avoids a second
  agent-only implementation, at the cost of an additional internal MCP
  request during chat.
- **PostgreSQL in production, SQLite locally:** this keeps local setup and
  isolated evals lightweight while using database-backed state in deployment.
  Database-specific concurrency behavior still needs the dedicated
  PostgreSQL test; SQLite is not a substitute for that test.
- **Persisted confirmation capability:** random, expiring ids and cart
  snapshots make approval enforceable across requests and backend restarts.
  This is more state to retain and validate than a prompt-only “yes” check,
  but it prevents the model from inventing authorization.
- **Lazy order simulator:** order status advances when an order is read or
  tracked, avoiding a worker/queue dependency for this demo. It does not
  provide real-time background transitions, courier integration, or pushed
  updates.
- **Schema creation without migrations:** startup creates missing tables for
  a fresh deployment, but `create_all` does not alter existing schemas. This
  keeps the prototype small; schema evolution requires adding a migration
  system before changing deployed models.
- **Model-guided selection, code-enforced safety:** the LLM handles natural
  language and selection from results, while the service enforces the
  non-negotiable constraints. The trade-off is that relevance and
  clarification quality remain model-dependent and require ongoing evals.

## Why the confirmation id is generated in code

`preview_order` creates a cryptographically random id in the commerce service
and persists it with the user id, a digest of the cart snapshot and order
session, the total, and a ten-minute expiry. It is an application capability,
not an LLM-generated string: `place_order` accepts it only if it belongs to
the authenticated user, is unused and unexpired, and still matches the current
cart, total, and session. Cart or constraint changes invalidate pending
confirmations.

Genie stores the pending preview on the user's conversation. A plain “yes”
only confirms that preview; without one it cannot cause an order. The model
does not receive the `place_order` tool. After an explicit confirmation,
server-side code places the order using the pending id. Above ₹2,000, the
service requires a separately persisted approval made through Genie's UI;
external MCP clients cannot bypass that approval.

## Guardrails and ask versus act

Before the model plans, Genie extracts supported price, ETA, diet, and common
allergen constraints from the message and stores them against the order
session. The commerce service combines those with the user's profile:
session restrictions cannot relax the profile diet, and allergen checks apply
to searches, menus, and cart mutations. The service also checks cart limits,
single-restaurant carts, and restaurant-open status. These checks do not depend
on model instructions.

The prompt asks Genie to act on an actionable request: choose the best safe
match from tool results, use the requested quantity (one if omitted), add it,
and show a preview. It asks a concise question when an essential choice is
missing or no safe match exists. This ask-versus-act policy is model-guided;
there is no deterministic rule guaranteeing exactly one clarifying question.
The profile's `default_budget` is included in the model context as a
preference, while explicit session maximum-price and ETA limits are enforced
by the service.

## One real eval failure and change

Baseline intent 1 was an actionable ordering request. The agent presented
candidate dishes and asked the user to choose instead of adding a safe match
and returning a cart preview, so the expected cart/preview checks failed. The
system prompt was tightened to select a safe match for actionable requests,
respect the requested quantity, add the item, and preview rather than asking
the user to choose among valid results.

That change is **not fully measured**: the post-change run attempted only one
of 25 intents before repeated Groq rate limits stopped it; the recorded case
still failed its total and preview checks. The other 24 intents were recorded
as `not_run`, not as passes. The completed 10/25 baseline and the partial
post-change run remain separate in [`evals/results/`](./evals/results/).

Separately, the baseline checker incorrectly marked an empty selection as a
diet violation for intents 9, 16, and 23, whose dataset expectations checked
safety but did not require an order. The checker was corrected to treat an
empty selection as diet-compliant while keeping cart, total, and preview
expectations strict.

## Lifecycle and known scope

Orders are created as `PLACED`. The simulator advances them through
`ACCEPTED`, `PREPARING`, `OUT_FOR_DELIVERY`, and `DELIVERED` based on elapsed
time when the user tracks or lists orders; it is not an independent background
worker and does not push tracking updates. Profile default budget is not a hard
cart-total cap. Preference memory, voice, group ordering, and weather/time
suggestions are outside the implemented scope.
