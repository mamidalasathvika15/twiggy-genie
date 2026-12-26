# Architecture

```mermaid
flowchart LR
  A["Claude Desktop, Cursor, Inspector"] -->|bearer token| M["/mcp: MCP tools"]
  W["Genie web app"] -->|cookie, SSE| G["Genie agent"]
  W -->|cookie| R["REST API"]
  G -->|MCP over HTTP, short-lived token| M
  G -->|tool calling| L["LLM, or offline rules"]
  M --> S["Services: catalog, cart, orders, guardrails"]
  R --> S
  S --> D[("Postgres")]
  T["Order simulator"] --> S
```

It runs as one process. The MCP tools and the REST API are thin layers over the same services, so a rule written once applies to both. Genie calls `/mcp` over HTTP like any outside assistant and has no private way in.

| Path | Holds |
|---|---|
| `backend/app/services/guardrails.py` | Diet and allergen rules, as pure functions |
| `backend/app/services/orders.py` | Preview, confirmation, placing, tracking, simulator |
| `backend/app/services/catalog.py` | Search, menus, delivery time |
| `backend/app/mcp_server.py` | The MCP tools and token check |
| `backend/app/agent/genie.py` | One chat turn: gates, engine, preview |
| `backend/app/agent/nlu.py` | Reads limits, allergies and yes/no from a message, in code |
| `backend/evals/run_evals.py` | End-to-end evals with an independent grader |

## Why the confirmation id lives in code

A prompt is a request, and a model can be confused, talked round, or hijacked by text on a menu. So the server demands proof instead. `preview_order` stores a row holding a random id, the user, a hash of the cart (items, quantities, prices, restaurant, address) and a 10-minute expiry. `place_order` checks that the id:

1. exists and belongs to this user (the error is the same either way, so ids cannot be probed),
2. is unused and unexpired,
3. still matches the cart, which is hashed again,
4. passes every diet, allergen, area and open-restaurant check again.

It then claims the id with `UPDATE ... WHERE used_at IS NULL`. If two requests race, the database lets one win, so a double click cannot order twice. `orders.confirmation_id` is also unique.

**What this does not prove.** For an outside assistant, the server can prove a preview was made, but not that a person read it. That part depends on the client, and MCP clients can ask before running a tool marked destructive, as `place_order` is. Inside Genie we control the client, so the next section closes the gap.

## How Genie decides to ask or act

Each message passes these steps in order:

1. **Yes or no.** If the last reply was a preview and this message is a plain yes, code places the order. No model is involved. "Yes but make it two" is not a plain yes. Any other message cancels the preview, so a later stray "yes" shows a new one instead.
2. **Ask.** Code asks one question if there is nothing to act on: "make it two" with an empty cart, or "something nice" with no dish, cuisine, budget or taste. It never asks twice in a row.
3. **Act.** Otherwise the model searches and changes the cart.
4. **Preview.** If the cart changed, code makes the preview and writes its text from the server's numbers. The model cannot skip it, and the bill never depends on the model's arithmetic.

The model is never offered `place_order`, and a made-up call to it is refused. `cancel_order` is offered only when the user's message says "cancel".

A test plays a fully hostile model: it tries to order without a yes and to add chicken for a vegetarian. Nothing is ordered and the chicken is refused.

## Guardrails

| Risk | What code does |
|---|---|
| Allergen or diet | One check, used in search, menu, add, preview and place |
| Allergy mentioned only in chat | Read from the message and added to every tool call. Chat can tighten the profile, never loosen it |
| Vague allergy ("nuts") | Blocks peanuts and tree nuts |
| Above ₹2,000 or over budget | The first `place_order` orders nothing and issues a second id |
| Injected restaurant text | Raw descriptions never leave the database. Users and models get a sentence built from typed fields |
| Model says it added food but did not | Code compares the reply with the cart, makes the model act, or corrects the message |
| Injected address | No tool takes an address. It comes only from the profile |

**Why descriptions are replaced, not filtered.** A filter catches phrases someone thought of. The dataset has three kinds of attack in eight restaurants, and a fourth kind would get past a list of bad words. Not passing free text along has no such gap. The cost is losing real descriptions, which in this dataset say nothing beyond cuisine and city.

## Data model

`users` 1–1 `profiles`; `users` 1–n `api_tokens`, `cart_items`, `confirmations`, `orders`, `conversations`; `orders` 1–n `order_items`, `order_events`; `restaurants` 1–n `dishes`.

- Passwords use scrypt with a salt each. Tokens are random and stored only as SHA-256.
- Token kinds are separate. A session cookie does not work on `/mcp`, and an MCP token cannot edit a profile.
- The user id always comes from the token, never from an argument.
- `order_items` copies names and prices, so a menu change does not rewrite old orders.

## Delivery time and order status

ETA = preparation time + travel time. Travel is straight-line distance × 1.3 for roads, at 25 km/h. A cart uses its slowest dish, since dishes cook side by side.

While any order is active, a loop moves orders on every second. With none, it leaves the database alone. Reading an order also brings it up to date, so status stays right after the free host has slept. Each step is `UPDATE ... WHERE status = <old>`, so it cannot overwrite a cancel. Demo stages last 30 to 50 seconds.

`is_open` alone decides whether a restaurant takes orders, as the dataset README says. `open_hours` is shown but not enforced.

## Trade-offs

- **One worker.** Rate limits and the per-user chat lock are in memory. More workers would need Redis. Order safety does not depend on this, because it is in the database.
- **No migrations.** Tables are created at start. A longer project would use Alembic.
- **Search runs in Python** over one city's dishes, at most 500. A larger catalogue would need search in the database.
- **Offline rules** keep ordering alive when the model is down, but understand far less wording.
