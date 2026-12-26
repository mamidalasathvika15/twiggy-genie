Agent: **offline rules engine, no LLM**. 40 intents, run 2026-12-26.

| Metric | Result |
|---|---|
| Task success | 40/40 (100%) |
| Intents with a constraint violation | 0 |
| Average tool calls per intent | 3.0 |
| Latency per turn, median / p95 | 0.07 s / 0.13 s |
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
