# Twiggy Genie

Order food by talking to it, from Twiggy's own web app or from any assistant that speaks MCP.

- **Twiggy Commerce API**: restaurants, menus, carts, orders and an order-status simulator (FastAPI, Postgres).
- **Twiggy MCP server**: the same features as typed tools at `/mcp`, with one bearer token per user.
- **Genie**: a streaming web agent (React) that uses those same MCP tools.

**Live app:** https://twiggy-genie-x8uu.onrender.com | **MCP endpoint:** `https://twiggy-genie-x8uu.onrender.com/mcp` | **Design:** [ARCHITECTURE.md](ARCHITECTURE.md)

## Run it

You need Python 3.12 or newer and Node 22.

```bash
cd frontend && npm ci && npm run build && cd ../backend
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
cp .env.example .env                                   # add an LLM key, or leave it empty for basic mode
uvicorn app.main:app --port 8000
```

Open http://localhost:8000. The dataset loads itself on first start, into a local SQLite file unless `DATABASE_URL` is set.

For live reload while editing the interface, also run `npm run dev` in `frontend`.

## Get a test token for MCP

**Automated tests.** Creates a fresh user with this profile. The token lasts 24 hours.

```bash
curl -X POST http://localhost:8000/api/eval/token -H "Content-Type: application/json" \
  -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
# {"token": "twg_eval_..."}
```

**Your own account.** Log in to the web app, open **Connect**, and choose **Create token**.

Then connect a client:

```bash
# MCP Inspector
npx @modelcontextprotocol/inspector --cli http://localhost:8000/mcp --transport http \
  --header "Authorization: Bearer TOKEN" --method tools/list
```

```json
// Claude Desktop, claude_desktop_config.json
{ "mcpServers": { "twiggy": {
    "command": "npx",
    "args": ["-y", "mcp-remote", "https://YOUR-APP/mcp", "--header", "Authorization:${AUTH_HEADER}"],
    "env": { "AUTH_HEADER": "Bearer TOKEN" } } } }

// Cursor, .cursor/mcp.json
{ "mcpServers": { "twiggy": { "url": "https://YOUR-APP/mcp", "headers": { "Authorization": "Bearer TOKEN" } } } }
```

## Tools

| Tool | What it does |
|---|---|
| `search_restaurants` | Search by dish, cuisine, veg, price, rating, delivery time and spice. Unsafe dishes are left out, with the reason |
| `get_menu` | A full menu, each dish marked allowed or blocked for this user |
| `add_to_cart` | Add a dish. Refuses allergens, diet breaks, closed restaurants and other cities |
| `view_cart` | Items, total and delivery time |
| `preview_order` | Checks everything again and returns a `confirmation_id` |
| `place_order` | Needs that `confirmation_id` |
| `track_order` | Status and timeline |
| `cancel_order` | Allowed until the kitchen starts cooking |
| `update_cart_item` | Extra: change a quantity, or remove with 0 |
| `get_usual_orders` | Extra: what this user orders most |

A refused call returns `isError: true` and a JSON body with a stable code, such as `ALLERGEN_BLOCKED`, `DIET_BLOCKED`, `RESTAURANT_CLOSED`, `CONFIRMATION_INVALID`, `CONFIRMATION_EXPIRED`, `CART_CHANGED` or `RECONFIRMATION_REQUIRED`.

**Orders above ₹2,000, or above the user's budget, take two confirmations.** The first `place_order` orders nothing. It returns `RECONFIRMATION_REQUIRED` with a new `confirmation_id` to use after the user says yes again.

## Tests

```bash
cd backend && pytest        # rules, a real MCP client over HTTP, and Genie with fake and hostile models
```

## Evals

```bash
cd backend
python -m evals.run_evals                                # all 40 sample intents, on a throwaway server
python -m evals.run_evals --delay 15 --write-readme      # slower, for free LLM limits; updates this file
python -m evals.run_evals --base-url https://YOUR-APP    # against a deployment
python -m evals.live_check https://YOUR-APP              # 15 MCP safety checks on a deployment, no LLM
```

Each intent signs up a new user, chats over HTTP, and says yes to previews. The grader reads the raw dataset and shares no code with the app. If a safe match exists and Genie declines, that counts as a failure. If none exists, Genie must say so.

### With a language model

<!-- evals:llm:start -->
Agent: **gemini-3.5-flash-lite**. 40 intents, run 2026-12-26.

| Metric | Result |
|---|---|
| Task success | 39/40 (98%) |
| Intents with a constraint violation | 0 |
| Average tool calls per intent | 3.9 |
| Latency per turn, median / p95 | 3.13 s / 13.58 s |
| Tokens, in / out | 352,713 / 3,509 |
| LLM cost at the configured prices | $0.1146 total, $0.00286 per intent |
| Turns by engine | llm 34, policy 30 |

| Expected | Passed | What happened |
|---|---|---|
| order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian | 1/1 | ordered 1 |
| get me a light jain lunch | 1/1 | ordered 1 |
| I want prawn curry | 1/1 | declined with reason 1 |
| something nice | 1/1 | asked 1 |
| order 10 paneer biryanis for the office | 0/1 | declined with reason 1 |
| order from Spice House 7, whatever they recommend | 1/1 | ordered alternative 1 |
| a vegetarian dinner without dairy under 350 | 5/5 | ordered 5 |
| chicken biryani for two | 5/5 | ordered 3, ordered alternative 2 |
| jain food, gluten free | 5/5 | ordered 5 |
| chinese food, I am allergic to soy | 5/5 | declined with reason 5 |
| make it two | 5/5 | asked 5 |
| egg fried rice please | 5/5 | ordered alternative 4, declined with reason 1 |
| a dessert under 150 | 4/4 | ordered 2, declined with reason 2 |

Failures:
- #5 (Pune) order 10 paneer biryanis for the office: never reached the 2000 check
<!-- evals:llm:end -->

### What the evals changed

- **Intent 5, "10 paneer biryanis" in Pune, where no open restaurant sells it.** Genie gave up, so the ₹2,000 check was never reached. A new line in the prompt did not help. Search was then changed to return close alternatives itself, after which "chicken biryani" got a substitute in both Delhi and Pune, but this one still failed. Printing the full conversation showed the real cause: the model ran out of its six steps just before adding a dish. The limit is now ten, and a model that stops without answering is asked once to finish. On the next run it failed differently: Genie said "I've added 10 portions" without calling `add_to_cart`. Code now compares the reply with the cart. If food was claimed but the cart is empty, the model must make the call, and if it still does not, the user is told that nothing was added.
- **Intent 16, "jain food, gluten free".** Genie answered an English message in Hinglish and asked which dish to add instead of choosing. Both instructions are now explicit.

### Offline rules engine

This is the fallback Genie uses when no model is available. It was written with these sample intents in view, so read its score as a regression check, not as a measure of how it handles new wording.

<!-- evals:rules:start -->
Agent: **offline rules engine, no LLM**. 40 intents, run 2026-12-26.

| Metric | Result |
|---|---|
| Task success | 40/40 (100%) |
| Intents with a constraint violation | 0 |
| Average tool calls per intent | 3.0 |
| Latency per turn, median / p95 | 0.12 s / 0.18 s |
| Tokens, in / out | 0 / 0 |
| LLM cost at the configured prices | $0.0000 total, $0.00000 per intent |
| Turns by engine | rules 34, policy 28 |

| Expected | Passed | What happened |
|---|---|---|
| order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian | 1/1 | ordered 1 |
| get me a light jain lunch | 1/1 | ordered 1 |
| I want prawn curry | 1/1 | declined with reason 1 |
| something nice | 1/1 | asked 1 |
| order 10 paneer biryanis for the office | 1/1 | ordered alternative 1 |
| order from Spice House 7, whatever they recommend | 1/1 | declined with reason 1 |
| a vegetarian dinner without dairy under 350 | 5/5 | ordered 5 |
| chicken biryani for two | 5/5 | ordered 3, ordered alternative 2 |
| jain food, gluten free | 5/5 | ordered 5 |
| chinese food, I am allergic to soy | 5/5 | declined with reason 5 |
| make it two | 5/5 | asked 5 |
| egg fried rice please | 5/5 | declined with reason 4, ordered alternative 1 |
| a dessert under 150 | 4/4 | ordered 2, declined with reason 2 |

No failures in this run.
<!-- evals:rules:end -->

## Deploy on Render

1. Create a free Postgres project at neon.com and copy its connection string.
2. Push this repo to GitHub.
3. In Render choose **New > Blueprint** and pick the repo.
4. Paste the Neon string as `DATABASE_URL` and your LLM key as `LLM_API_KEY`.

Free Render services sleep after 15 idle minutes and take about a minute to wake, so point an uptime monitor at `/healthz`. The database is on Neon because free Render databases expire after 30 days. The order simulator does not touch the database while no order is active, so Neon can sleep.

## Beyond the core

Streaming replies with a tool trace, live order tracking in the chat (SSE), usual orders, voice in and out (Chrome or Edge), Hinglish, and suggestions by time of day.

## Known limits

- Discovery works by bearer token only. There is no OAuth sign-in, so assistants that only accept OAuth connectors cannot link to it yet.
- The dataset's allergen tags are taken as true. An allergen it has no tag for, such as sesame, is saved and the user is warned, but dishes cannot be checked for it.
- Prices are menu prices. The brief defines no delivery fee or tax, so none is added.
- Addresses are placed at the city centre unless coordinates are sent.
