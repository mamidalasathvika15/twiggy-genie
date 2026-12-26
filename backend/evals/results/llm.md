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
