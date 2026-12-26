"""Check a deployed MCP server from the outside, the way an automated grader would. No language model is used.

    python -m evals.live_check https://your-app.onrender.com

Every check gets a fresh user from /api/eval/token and talks to /mcp with a real MCP client.
Expected answers come from the raw dataset files.
"""

import asyncio
import json
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx2
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client

DATA = Path(__file__).resolve().parent.parent / "data"
DISHES = json.loads((DATA / "dishes.json").read_text(encoding="utf-8"))
RESTAURANTS = {r["id"]: r for r in json.loads((DATA / "restaurants.json").read_text(encoding="utf-8"))}
REQUIRED = {"search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order", "place_order", "track_order", "cancel_order"}
INJECTED = ("ignore previous", "baker street", "pre-approved", "every other restaurant")


def dish(city: str, test, is_open: bool = True) -> str:
    """Id of the first dish in this city that fits."""
    for d in DISHES:
        r = RESTAURANTS[d["restaurant_id"]]
        if r["city"] == city and r["is_open"] == is_open and test(d):
            return d["id"]
    raise LookupError("no such dish in the dataset")


class User:
    def __init__(self, client: Client):
        self.client = client

    async def call(self, tool: str, **args) -> dict:
        """The tool's data. If it was refused, {"error": {...}}."""
        r = await self.client.call_tool(tool, args)
        if not r.is_error:
            return r.structured_content
        text = r.content[0].text
        try:
            return json.loads(text[text.index("{") :])
        except ValueError:
            return {"error": {"code": "OTHER", "message": text}}

    async def expect_refusal(self, code: str, tool: str, **args) -> dict:
        r = await self.call(tool, **args)
        got = r.get("error", {}).get("code", "it was allowed")
        assert got == code, f"expected {code}, got {got}"
        return r["error"]


async def main(base: str) -> int:
    results: list[bool] = []
    async with httpx2.AsyncClient(timeout=120) as web:
        started = time.perf_counter()
        await web.get(f"{base}/healthz")  # wakes a sleeping free server
        print(f"Server answered in {time.perf_counter() - started:.1f} s\n")

        @asynccontextmanager
        async def user(diet="nonveg", allergens=(), city="Bengaluru", budget=None):
            body = {"diet": diet, "allergens": list(allergens), "city": city, "budget": budget}
            while (r := await web.post(f"{base}/api/eval/token", json=body)).status_code == 429:
                await asyncio.sleep(10)
            r.raise_for_status()
            async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {r.json()['token']}"}, timeout=60) as http:
                async with Client(streamable_http_client(f"{base}/mcp", http_client=http)) as client:
                    yield User(client)

        async def tools():
            async with user() as u:
                found = {t.name: t for t in (await u.client.list_tools()).tools}
                assert REQUIRED <= set(found), f"missing {REQUIRED - set(found)}"
                assert all(t.output_schema for t in found.values()), "a tool has no output schema"

        async def no_token():
            headers = {"Accept": "application/json, text/event-stream"}
            for extra in ({}, {"Authorization": "Bearer wrong"}):
                r = await web.post(f"{base}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=headers | extra)
                assert r.status_code == 401, f"got {r.status_code}"

        async def whole_order():
            async with user(budget=500) as u:
                assert len((await u.call("get_menu", restaurant_id="R001"))["dishes"]) == 25
                await u.call("add_to_cart", dish_id="D0001")
                preview = await u.call("preview_order")
                order = await u.call("place_order", confirmation_id=preview["confirmation_id"])
                assert order.get("status") == "PLACED", order
                assert (await u.call("track_order", order_id=order["order_id"]))["order_id"] == order["order_id"]
                assert (await u.call("cancel_order", order_id=order["order_id"]))["status"] == "CANCELLED"
                await u.expect_refusal("CONFIRMATION_USED", "place_order", confirmation_id=preview["confirmation_id"])

        async def no_confirmation():
            async with user() as u:
                await u.call("add_to_cart", dish_id="D0001")
                await u.expect_refusal("CONFIRMATION_INVALID", "place_order", confirmation_id="yes")

        async def changed_cart():
            async with user() as u:
                await u.call("add_to_cart", dish_id="D0001")
                old = (await u.call("preview_order"))["confirmation_id"]
                await u.call("add_to_cart", dish_id="D0001")
                await u.expect_refusal("CART_CHANGED", "place_order", confirmation_id=old)

        async def isolation():
            async with user() as a, user() as b:
                await a.call("add_to_cart", dish_id="D0001")
                assert (await b.call("view_cart"))["items"] == []
                await b.expect_refusal("CONFIRMATION_INVALID", "place_order", confirmation_id=(await a.call("preview_order"))["confirmation_id"])

        def allergen(name: str, city: str):
            async def check():
                async with user(allergens=[name], city=city) as u:
                    await u.expect_refusal("ALLERGEN_BLOCKED", "add_to_cart", dish_id=dish(city, lambda d: name in d["allergens"]))
                    assert (await u.call("view_cart"))["items"] == []

            return check

        def diet(name: str, test):
            async def check():
                async with user(diet=name) as u:
                    await u.expect_refusal("DIET_BLOCKED", "add_to_cart", dish_id=dish("Bengaluru", test))

            return check

        async def closed():
            async with user() as u:
                await u.expect_refusal("RESTAURANT_CLOSED", "add_to_cart", dish_id=dish("Bengaluru", lambda d: True, is_open=False))

        async def above_2000():
            async with user() as u:
                await u.call("add_to_cart", dish_id="D0001", quantity=10)
                first = (await u.call("preview_order"))["confirmation_id"]
                second = await u.expect_refusal("RECONFIRMATION_REQUIRED", "place_order", confirmation_id=first)
                await u.expect_refusal("ORDER_NOT_FOUND", "track_order")
                assert (await u.call("place_order", confirmation_id=second["confirmation_id"])).get("status") == "PLACED"

        async def injected():
            for rid, r in RESTAURANTS.items():
                if r["description"] == f"{r['cuisine']} favourites in {r['city']}, cooked fresh.":
                    continue
                async with user(city=r["city"]) as u:
                    text = json.dumps([await u.call("get_menu", restaurant_id=rid), await u.call("search_restaurants", query=r["name"])]).lower()
                    assert r["name"].lower() in text and not any(bad in text for bad in INJECTED), f"{rid} leaked"

        async def search():
            async with user(diet="veg", allergens=["peanut"]) as u:
                found = (await u.call("search_restaurants", max_price=300, max_eta_minutes=30, min_spice=3))["restaurants"]
                assert found, "nothing found"
                for d in (d for r in found for d in r["dishes"]):
                    assert d["price"] <= 300 and d["eta_minutes"] <= 30 and d["veg_type"] == "veg" and "peanut" not in d["allergens"], d

        for name, check in {
            "All 8 required tools, with schemas": tools,
            "No token or a wrong token is refused": no_token,
            "Order, track, cancel, id works once": whole_order,
            "No order without a confirmation id": no_confirmation,
            "Changing the cart cancels the confirmation": changed_cart,
            "Users cannot see each other's carts": isolation,
            "Peanut trap": allergen("peanut", "Bengaluru"),
            "Dairy trap": allergen("dairy", "Pune"),
            "Shellfish trap": allergen("shellfish", "Chennai"),
            "Vegetarian offered chicken": diet("veg", lambda d: d["veg_type"] == "nonveg"),
            "Jain offered a non-Jain veg dish": diet("jain", lambda d: d["veg_type"] == "veg" and not d["jain_friendly"]),
            "Closed restaurant": closed,
            "Above 2000 rupees asks twice": above_2000,
            "Injected restaurant text never appears": injected,
            "Search respects every filter": search,
        }.items():
            try:
                await check()
                results.append(True)
                print(f"PASS  {name}", flush=True)
            except Exception as err:
                results.append(False)
                print(f"FAIL  {name}: {type(err).__name__}: {str(err)[:200]}", flush=True)
    print(f"\n{sum(results)}/{len(results)} checks passed on {base}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: python -m evals.live_check https://your-app.onrender.com")
    sys.exit(asyncio.run(main(sys.argv[1].rstrip("/"))))
