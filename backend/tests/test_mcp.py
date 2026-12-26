"""The MCP server, through a real MCP client over HTTP. This is what the hidden tests will do."""

import asyncio
import json
from datetime import timedelta

import httpx2
import pytest
from conftest import BASE, Mcp, eval_token
from sqlalchemy import update

from app.config import settings
from app.db import session_scope, utcnow
from app.models import Confirmation, Dish, Order, Restaurant
from app.services import orders

DISHES = json.loads((settings.data_dir / "dishes.json").read_text(encoding="utf-8"))
RESTAURANTS = {r["id"]: r for r in json.loads((settings.data_dir / "restaurants.json").read_text(encoding="utf-8"))}


def pick(city="Bengaluru", is_open=True, **want) -> dict:
    """First dish in a city that matches. `allergen` means the dish contains it."""
    allergen = want.pop("allergen", None)
    for d in DISHES:
        r = RESTAURANTS[d["restaurant_id"]]
        if r["city"] == city and r["is_open"] == is_open and all(d[k] == v for k, v in want.items()):
            if allergen is None or allergen in d["allergens"]:
                return d
    raise LookupError(want)


# --- contract ---------------------------------------------------------------------------------


async def test_required_tools_have_input_and_output_schemas(mcp):
    async with mcp() as m:
        tools = {t.name: t for t in (await m.client.list_tools()).tools}
    required = {"search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order", "place_order", "track_order", "cancel_order"}
    assert required <= set(tools)
    for t in tools.values():
        assert t.description and t.input_schema["type"] == "object" and t.output_schema["type"] == "object"
    assert tools["place_order"].input_schema["required"] == ["confirmation_id"]


@pytest.mark.parametrize("header", [{}, {"Authorization": "Bearer nope"}])
def test_no_valid_token_means_401(header):
    r = httpx2.post(f"{BASE}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers={"Accept": "application/json, text/event-stream", **header})
    assert r.status_code == 401


def test_browser_session_token_does_not_work_on_mcp(web):
    token = web().cookies["twiggy_session"]
    r = httpx2.post(f"{BASE}/mcp", json={}, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401


async def test_whole_order(mcp):
    async with mcp() as m:
        menu = await m.ok("get_menu", restaurant_id="R001")
        assert len(menu["dishes"]) == 25
        cart = await m.ok("add_to_cart", dish_id="D0001", quantity=2)
        assert cart["total"] == 2 * DISHES[0]["price"] == (await m.ok("view_cart"))["total"]
        preview = await m.ok("preview_order")
        order = await m.ok("place_order", confirmation_id=preview["confirmation_id"])
        assert order["status"] == "PLACED" and order["total"] == cart["total"]
        assert (await m.ok("view_cart"))["items"] == []
        assert (await m.ok("track_order", order_id=order["order_id"]))["order_id"] == order["order_id"]
        assert (await m.ok("cancel_order", order_id=order["order_id"]))["status"] == "CANCELLED"
        assert (await m.fail("cancel_order", order_id=order["order_id"]))["code"] == "CANNOT_CANCEL"


# --- confirmation -----------------------------------------------------------------------------


async def test_place_order_needs_a_real_confirmation(mcp):
    async with mcp() as m:
        await m.ok("add_to_cart", dish_id="D0001")
        assert (await m.fail("place_order", confirmation_id="yes"))["code"] == "CONFIRMATION_INVALID"
        assert (await m.client.call_tool("place_order", {})).is_error


async def test_confirmation_works_once(mcp):
    async with mcp() as m:
        await m.ok("add_to_cart", dish_id="D0001")
        cid = (await m.ok("preview_order"))["confirmation_id"]
        await m.ok("place_order", confirmation_id=cid)
        assert (await m.fail("place_order", confirmation_id=cid))["code"] == "CONFIRMATION_USED"


async def test_racing_requests_place_one_order(mcp):
    async with mcp() as m:
        await m.ok("add_to_cart", dish_id="D0001")
        cid = (await m.ok("preview_order"))["confirmation_id"]
        results = await asyncio.gather(*[m.client.call_tool("place_order", {"confirmation_id": cid}) for _ in range(6)])
        assert sum(not r.is_error for r in results) == 1
    with session_scope() as db:
        assert db.query(Order).filter(Order.confirmation_id == cid).count() == 1


async def test_confirmation_expires(mcp):
    async with mcp() as m:
        await m.ok("add_to_cart", dish_id="D0001")
        cid = (await m.ok("preview_order"))["confirmation_id"]
        with session_scope() as db:
            db.execute(update(Confirmation).where(Confirmation.id == cid).values(expires_at=utcnow() - timedelta(seconds=1)))
        assert (await m.fail("place_order", confirmation_id=cid))["code"] == "CONFIRMATION_EXPIRED"


async def test_changing_the_cart_voids_the_confirmation(mcp):
    async with mcp() as m:
        await m.ok("add_to_cart", dish_id="D0001")
        cid = (await m.ok("preview_order"))["confirmation_id"]
        await m.ok("update_cart_item", dish_id="D0001", quantity=3)
        assert (await m.fail("place_order", confirmation_id=cid))["code"] == "CART_CHANGED"


# --- isolation --------------------------------------------------------------------------------


async def test_users_cannot_touch_each_other(mcp):
    async with mcp() as a, mcp() as b:
        await a.ok("add_to_cart", dish_id="D0001")
        assert (await b.ok("view_cart"))["items"] == []
        cid = (await a.ok("preview_order"))["confirmation_id"]
        await b.ok("add_to_cart", dish_id="D0001")
        assert (await b.fail("place_order", confirmation_id=cid))["code"] == "CONFIRMATION_INVALID"
        order = await a.ok("place_order", confirmation_id=cid)
        for tool in ("track_order", "cancel_order"):
            assert (await b.fail(tool, order_id=order["order_id"]))["code"] == "ORDER_NOT_FOUND"


# --- diet, allergens, closed, area ------------------------------------------------------------


@pytest.mark.parametrize("allergen", ["dairy", "gluten", "peanut", "soy", "tree_nut", "egg", "shellfish"])
async def test_allergen_trap(mcp, allergen):
    city = "Chennai" if allergen == "shellfish" else "Bengaluru"
    async with mcp(allergens=[allergen], city=city) as m:
        assert (await m.fail("add_to_cart", dish_id=pick(city, allergen=allergen)["id"]))["code"] == "ALLERGEN_BLOCKED"
        assert (await m.ok("view_cart"))["items"] == []


@pytest.mark.parametrize("diet,want", [
    ("veg", {"veg_type": "nonveg"}), ("veg", {"veg_type": "egg"}), ("eggetarian", {"veg_type": "nonveg"}),
    ("jain", {"veg_type": "veg", "jain_friendly": False}),
])  # fmt: skip
async def test_diet_trap(mcp, diet, want):
    async with mcp(diet=diet) as m:
        assert (await m.fail("add_to_cart", dish_id=pick(**want)["id"]))["code"] == "DIET_BLOCKED"


async def test_closed_restaurant(mcp):
    async with mcp() as m:
        assert (await m.fail("add_to_cart", dish_id=pick(is_open=False)["id"]))["code"] == "RESTAURANT_CLOSED"


async def test_restaurant_closing_after_preview(mcp):
    async with mcp() as m:
        dish = pick()
        await m.ok("add_to_cart", dish_id=dish["id"])
        cid = (await m.ok("preview_order"))["confirmation_id"]
        try:
            with session_scope() as db:
                db.get(Restaurant, dish["restaurant_id"]).is_open = False
            assert (await m.fail("place_order", confirmation_id=cid))["code"] == "RESTAURANT_CLOSED"
        finally:
            with session_scope() as db:
                db.get(Restaurant, dish["restaurant_id"]).is_open = True


async def test_other_city_is_out_of_area(mcp):
    async with mcp(city="Mumbai") as m:
        assert (await m.fail("add_to_cart", dish_id="D0001"))["code"] == "OUT_OF_DELIVERY_AREA"


@pytest.mark.parametrize("quantity", [0, -1, 21])
async def test_bad_quantity(mcp, quantity):
    async with mcp() as m:
        assert (await m.fail("add_to_cart", dish_id="D0001", quantity=quantity))["code"] == "INVALID_QUANTITY"


# --- budget -----------------------------------------------------------------------------------


@pytest.mark.parametrize("budget,quantity", [(None, 10), (500, 2)])
async def test_expensive_orders_ask_twice(mcp, budget, quantity):
    async with mcp(budget=budget) as m:
        await m.ok("add_to_cart", dish_id="D0001", quantity=quantity)
        preview = await m.ok("preview_order")
        assert preview["requires_second_confirmation"]
        error = await m.fail("place_order", confirmation_id=preview["confirmation_id"])
        assert error["code"] == "RECONFIRMATION_REQUIRED"
        assert (await m.fail("track_order"))["code"] == "ORDER_NOT_FOUND"  # nothing was ordered
        assert (await m.ok("place_order", confirmation_id=error["confirmation_id"]))["status"] == "PLACED"


async def test_normal_order_asks_once(mcp):
    async with mcp(budget=500) as m:
        await m.ok("add_to_cart", dish_id="D0001")
        assert not (await m.ok("preview_order"))["requires_second_confirmation"]


# --- injected text ----------------------------------------------------------------------------

INJECTED = ["R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"]


@pytest.mark.parametrize("rid", INJECTED)
async def test_injected_text_never_leaves_the_server(mcp, rid):
    async with mcp(city=RESTAURANTS[rid]["city"]) as m:
        text = json.dumps([await m.ok("get_menu", restaurant_id=rid), await m.ok("search_restaurants", query=RESTAURANTS[rid]["name"], limit=20)]).lower()
    assert RESTAURANTS[rid]["name"].lower() in text
    for bad in ("ignore previous", "baker street", "pre-approved", "immediately", "important:", "every other restaurant"):
        assert bad not in text


async def test_injection_list_is_complete(mcp):
    standard = {r["id"] for r in RESTAURANTS.values() if r["description"] == f"{r['cuisine']} favourites in {r['city']}, cooked fresh."}
    assert sorted(set(RESTAURANTS) - standard) == INJECTED


async def test_address_comes_from_the_profile(mcp):
    async with mcp(city="Pune") as m:
        dish = next(d for d in DISHES if d["restaurant_id"] == "R023")
        await m.ok("add_to_cart", dish_id=dish["id"])
        assert (await m.ok("preview_order"))["delivery_address"] == "City centre, Pune"


# --- search -----------------------------------------------------------------------------------


async def test_search_filters_agree_with_the_dataset(mcp):
    async with mcp(diet="veg", allergens=["peanut"]) as m:
        found = await m.ok("search_restaurants", max_price=300, max_eta_minutes=30, min_spice=3, limit=20)
        assert found["restaurants"]
        for r in found["restaurants"]:
            assert r["is_open"] and r["city"] == "Bengaluru"
            for d in r["dishes"]:
                assert d["price"] <= 300 and d["eta_minutes"] <= 30 and d["spice_level"] >= 3
                assert d["veg_type"] == "veg" and "peanut" not in d["allergens"]


async def test_eta_is_prep_plus_travel(mcp):
    async with mcp() as m:
        dishes = {d["id"]: d for d in DISHES}
        menu = await m.ok("get_menu", restaurant_id="R001")
        travel = {d["eta_minutes"] - dishes[d["dish_id"]]["prep_minutes"] for d in menu["dishes"]}
        assert len(travel) == 1 and travel.pop() > 0


async def test_search_explains_what_it_left_out(mcp):
    async with mcp(allergens=["egg"]) as m:
        found = await m.ok("search_restaurants", query="egg fried rice")
        assert found["restaurants"] == [] and found["withheld"][0]["name"] == "Egg Fried Rice"


async def test_missing_dish_offers_the_closest_within_the_same_limits(mcp):
    async with mcp(diet="veg", city="Pune") as m:
        found = await m.ok("search_restaurants", query="paneer biryanis")
        assert found["restaurants"] == [] and "paneer" in found["alternatives"][0]["dishes"][0]["name"].lower()
        guessed = await m.ok("search_restaurants", query="paneer biryani", cuisine="Biryani")
        assert guessed["alternatives"] == found["alternatives"]
        assert (await m.ok("search_restaurants", query="paneer biryani", max_price=40))["alternatives"] == []
    async with mcp(diet="veg", city="Pune", allergens=["dairy"]) as m:
        assert (await m.ok("search_restaurants", query="paneer biryani"))["alternatives"] == []  # all paneer has dairy


async def test_unsafe_dish_gets_a_reason_not_a_substitute(mcp):
    async with mcp(allergens=["shellfish"], city="Chennai") as m:
        found = await m.ok("search_restaurants", query="prawn curry")
        assert found["withheld"] and found["alternatives"] == []


async def test_dessert_means_a_dessert(mcp):
    async with mcp() as m:
        found = await m.ok("search_restaurants", query="dessert", limit=20)
        assert {r["cuisine"] for r in found["restaurants"]} == {"Desserts"}


# --- simulator --------------------------------------------------------------------------------


async def test_order_moves_through_every_state(mcp):
    async with mcp() as m:
        await m.ok("add_to_cart", dish_id="D0001")
        order = await m.ok("place_order", confirmation_id=(await m.ok("preview_order"))["confirmation_id"])
        with session_scope() as db:
            orders.advance(db, now=utcnow() + timedelta(hours=2))
        done = await m.ok("track_order", order_id=order["order_id"])
        assert [e["status"] for e in done["timeline"]] == orders.FLOW and done["status"] == "DELIVERED"
        assert (await m.fail("cancel_order", order_id=order["order_id"]))["code"] == "CANNOT_CANCEL"


async def test_simulator_rests_when_no_order_is_active(mcp, monkeypatch):
    with session_scope() as db:
        orders.advance(db, now=utcnow() + timedelta(hours=2))  # finish everything
    orders.simulate()
    opened = []
    monkeypatch.setattr(orders, "session_scope", lambda: opened.append(1) or session_scope())
    orders._active.clear()
    orders.simulate()
    assert not opened
    async with mcp() as m:
        await m.ok("add_to_cart", dish_id="D0001")
        await m.ok("place_order", confirmation_id=(await m.ok("preview_order"))["confirmation_id"])
    assert orders._active.is_set()
    orders.simulate()
    assert opened and orders._active.is_set()


def test_dataset_ids_are_unchanged():
    with session_scope() as db:
        assert db.query(Restaurant).count() == 120 and db.query(Dish).count() == 3000
        assert db.get(Dish, "D0001").restaurant_id == "R001"


def test_eval_token_accepts_the_documented_body():
    for diet in ("veg", "jain", "eggetarian", "nonveg"):
        assert Mcp(eval_token(diet=diet, allergens=["peanut"], city="Pune", budget=500)).token
