# Twiggy Genie architecture

## Components and request flow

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
