"""The offline engine: no model, no key, no cost.

Genie uses it when no LLM key is set or the provider is down, so ordering keeps working. It covers
common requests only; the language model handles freer wording. Both use the same tools and guards.
"""

from collections.abc import Awaitable, Callable

from ..services.catalog import tokens
from .nlu import Parsed
from .toolbox import ToolResult

Call = Callable[[str, dict], Awaitable[ToolResult]]


def _dishes(result: ToolResult) -> list[dict]:
    return [
        {**d, "restaurant": r["name"], "restaurant_id": r["restaurant_id"]}
        for r in result.data.get("restaurants", [])
        for d in r["dishes"]
    ]


def _names(dishes: list[dict], n: int = 2) -> str:
    picked, seen = [], set()
    for d in dishes:
        base = d["name"].split(" (")[0]
        if base not in seen:
            seen.add(base)
            picked.append(f"{d['name']} from {d['restaurant']} (₹{d['price']})")
    return " or ".join(picked[:n])


async def _add(call: Call, dish: dict, quantity: int, intro: str = "") -> str:
    result = await call("add_to_cart", {"dish_id": dish["dish_id"], "quantity": quantity})
    if result.ok:
        return intro
    if result.error.get("code") == "CART_HAS_OTHER_RESTAURANT":
        return f"{result.error['message'].split(' Ask the user')[0]} Say “clear the cart” and I'll start again with {dish['name']}."
    return result.error.get("message", "I couldn't add that dish.")


async def _edit(p: Parsed, call: Call, cart: dict) -> str:
    items = cart["items"]
    # In "swap the paneer for a dosa", the part before "for" names what to take out.
    before, _, after = p.text.partition(" for ") if p.edit == "swap" else (p.text, "", "")
    named = [i for i in items if tokens(i["name"]) & tokens(before) & set(p.dish.split())] if p.dish else []
    target = named[0] if named else items[-1] if len(items) == 1 or p.edit == "quantity" else None
    if target is None:
        return "Which dish should I change: " + " or ".join(i["name"] for i in items) + "?"
    if p.edit == "remove":
        await call("update_cart_item", {"dish_id": target["dish_id"], "quantity": 0})
        return f"I removed {target['name']}."
    if p.edit == "quantity":
        quantity = p.quantity or (target["quantity"] * 2 if "double" in p.text else target["quantity"] + 1)
        result = await call("update_cart_item", {"dish_id": target["dish_id"], "quantity": quantity})
        return "" if result.ok else result.error.get("message", "")

    max_spice = target["spice_level"] - 1 if "less spicy" in p.text or "kam" in p.text else p.max_spice
    wanted = tokens(after) & set(p.dish.split())

    def fits(d: dict) -> bool:
        return (
            d["dish_id"] != target["dish_id"]
            and d["name"].split(" (")[0] != target["name"].split(" (")[0]
            and (max_spice is None or d["spice_level"] <= max_spice)
            and (p.min_spice is None or d["spice_level"] >= p.min_spice)
            and wanted <= tokens(d["name"])
        )

    menu = await call("get_menu", {"restaurant_id": cart["restaurant_id"]})
    options = sorted(filter(fits, menu.data.get("dishes", [])), key=lambda d: -d["rating"])
    if not options:
        return f"{cart['restaurant_name']} has nothing that fits. I kept {target['name']} in the cart."
    await call("add_to_cart", {"dish_id": options[0]["dish_id"], "quantity": target["quantity"]})
    await call("update_cart_item", {"dish_id": target["dish_id"], "quantity": 0})
    return f"I swapped {target['name']} for {options[0]['name']}."


async def _new_request(p: Parsed, call: Call, city: str, max_total: int | None) -> str:
    quantity = max(1, min(p.quantity or 1, 20))
    filters = {
        "query": " ".join(x for x in (p.restaurant, p.dish) if x) or None, "cuisine": None if p.dish else p.cuisine,
        "max_eta_minutes": p.max_eta, "min_spice": p.min_spice, "max_spice": p.max_spice,
        "max_price": max_total // quantity if max_total else None,
    }  # fmt: skip
    found = await call("search_restaurants", filters)
    dishes = _dishes(found)
    if dishes:
        return await _add(call, dishes[0], quantity)

    label = p.dish or p.restaurant or (p.cuisine or "").lower() or "that"
    withheld = found.data.get("withheld", [])
    if withheld:  # it exists but is unsafe for this person: explain, suggest, add nothing
        why = f"I can't order {label} for you: {withheld[0]['name']} {withheld[0]['reason']}."
        others = _dishes(await call("search_restaurants", {**filters, "query": None, "cuisine": withheld[0]["cuisine"]}))
        others = others or _dishes(await call("search_restaurants", {**filters, "query": None, "cuisine": None}))
        return f"{why} You could have {_names(others)} instead. Would you like one of those?" if others else why
    if p.restaurant:
        others = _dishes(await call("search_restaurants", {**filters, "query": p.dish or None}))
        return f"I couldn't find {p.restaurant.title()} in {city}. {_names(others)} is close to what you want. Shall I add one?"
    if max_total:
        # Look above the limit so we can say what is possible, but do not add it.
        over = _dishes(await call("search_restaurants", {**filters, "max_price": 100_000, "sort_by": "price"}))
        if over:
            return f"Nothing safe for you matches {label} under ₹{max_total}. The closest is {_names(over, 1)}. Want that instead?"
    if p.max_eta:
        later = _dishes(await call("search_restaurants", {**filters, "max_eta_minutes": None, "sort_by": "eta"}))
        if later:
            return f"Nothing matches within {p.max_eta} minutes. The quickest is {_names(later, 1)}, in {later[0]['eta_minutes']} minutes. Want that instead?"
    for word in reversed(p.dish.split()) if " " in p.dish else []:  # "paneer biryani" → biryani, then paneer
        close = _dishes(await call("search_restaurants", {**filters, "query": word}))
        if close:
            return await _add(call, close[0], quantity, f"I couldn't find {p.dish} in {city}. The closest is {close[0]['name']}.")
    return f"I couldn't find {label} in {city} right now. What else would you like?"


async def run(p: Parsed, call: Call, cart: dict, city: str, max_total: int | None, allow_cancel: bool, answering: bool) -> str:
    if p.action == "track":
        result = await call("track_order", {})
        if not result.ok:
            return result.error["message"]
        o = result.data
        return f"Your order from {o['restaurant_name']} is {o['status'].replace('_', ' ').lower()}."
    if p.action == "cancel_order" and allow_cancel:
        latest = await call("track_order", {})
        if not latest.ok:
            return latest.error["message"]
        result = await call("cancel_order", {"order_id": latest.data["order_id"]})
        return f"Cancelled your order from {result.data['restaurant_name']}." if result.ok else result.error["message"]
    if p.action == "clear":
        for item in cart["items"]:
            await call("update_cart_item", {"dish_id": item["dish_id"], "quantity": 0})
        return "Your cart is empty. What would you like?"
    if p.action == "show_cart":
        await call("view_cart", {})
        if not cart["items"]:
            return "Your cart is empty."
        return "Your cart has " + ", ".join(f"{i['quantity']} × {i['name']}" for i in cart["items"]) + f", ₹{cart['total']:,} in total."
    if p.action == "checkout":
        if not cart["items"]:
            return "Your cart is empty. What would you like to eat?"
        await call("preview_order", {})
        return ""
    if p.action == "usual":
        usuals = (await call("get_usual_orders", {"restaurant": p.restaurant or None})).data.get("usuals", [])
        usuals = [u for u in usuals if u["restaurant_is_open"]]
        if not usuals:
            return "I don't have a usual for you yet. What would you like today?"
        u = usuals[0]
        return await _add(call, u, u["usual_quantity"], f"Your usual from {u['restaurant_name']}.")
    if p.edit and cart["items"]:
        return await _edit(p, call, cart)
    if p.has_request:
        return await _new_request(p, call, city, max_total)
    if not answering:
        return "I can find food, change your cart, or track an order. Tell me a dish, a cuisine or a budget."
    # They answered our question with "anything": choose something well rated.
    found = _dishes(await call("search_restaurants", {}))
    return await _add(call, found[0], 1, "Here's a well-rated pick.") if found else "Tell me a dish, a cuisine or a budget and I'll find it."
