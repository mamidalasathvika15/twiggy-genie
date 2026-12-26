"""One chat turn, start to finish.

    message → safety facts (code) → yes/no gate (code) → ask-or-act gate (code)
            → engine: language model, or rules → preview (code)

The model decides what to search for and what to put in the cart. Code decides when an order is placed.
"""

import asyncio
import json
import logging
import time
from collections import defaultdict
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from starlette.concurrency import run_in_threadpool

from ..config import settings
from ..db import session_scope
from ..services import accounts
from . import llm, rules
from .nlu import Parsed, is_no, is_yes, parse
from .toolbox import Limits, Toolbox, ToolResult, open_toolbox

log = logging.getLogger("twiggy.genie")
Event = dict
CART_TOOLS = {"add_to_cart", "update_cart_item"}
_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)  # one turn at a time per user


def meal_ideas(now: datetime | None = None) -> list[str]:
    """Suggestions that fit the time of day in India."""
    hour = (now or datetime.now(ZoneInfo("Asia/Kolkata"))).hour
    if 5 <= hour < 11:
        return ["Idli sambar for breakfast", "Masala dosa under ₹300", "Something light and quick"]
    if 11 <= hour < 16:
        return ["A thali for lunch", "Biryani for two", "Something healthy in 30 minutes"]
    if 16 <= hour < 19:
        return ["Chaat for a snack", "Something spicy under ₹200", "A dessert under ₹250"]
    if 19 <= hour < 23:
        return ["Dinner under ₹350", "Biryani for two", "Something spicy in 40 minutes"]
    return ["A late-night dessert", "Something quick and mild", "Noodles under ₹300"]


def clarifying_question(p: Parsed, cart_empty: bool, already_asked: bool) -> str | None:
    """Ask or act? Ask only when there is truly nothing to act on, and never twice in a row."""
    if p.edit and cart_empty:
        return "Your cart is empty, so I'm not sure what to change. Which dish would you like?"
    if already_asked or p.has_request or p.action or p.edit:
        return None
    vague = {"something", "anything", "food", "hungry", "order", "eat", "kuch", "bhook", "khana", "nice", "good", "tasty", "dinner", "lunch", "breakfast", "snack"}
    if vague & set(p.text.replace("?", "").replace(".", "").split()):
        ideas = meal_ideas()
        return f"Happy to. What are you in the mood for? For example: {ideas[0].lower()}, or {ideas[1].lower()}."
    return None


def _preview_text(preview: dict) -> str:
    cart = preview["cart"]
    items = ", ".join(f"{i['quantity']} × {i['name']}" for i in cart["items"])
    text = f"That's {items} from {cart['restaurant_name']}: ₹{preview['total']:,}, arriving in about {preview['eta_minutes']} minutes."
    if preview["requires_second_confirmation"]:
        text += f" That is {' and '.join(preview['second_confirmation_reasons'])}."
    return text + " Shall I place it?"


def _summary(tool: str, r: ToolResult) -> str:
    """One readable line for the tool trace."""
    if not r.ok:
        return r.error.get("message", "Failed")
    d = r.data
    if tool == "search_restaurants":
        text = f"{d['total_restaurants']} matching restaurants" if d["total_restaurants"] != 1 else "1 matching restaurant"
        if d["alternatives"]:
            text += ", but close alternatives exist"
        return text + (f", {len(d['withheld'])} unsafe dishes left out" if d["withheld"] else "")
    if tool == "get_menu":
        return f"{len(d['dishes'])} suitable dishes at {d['restaurant']['name']}"
    if tool in ("add_to_cart", "update_cart_item", "view_cart"):
        return f"{sum(i['quantity'] for i in d['items'])} in cart, ₹{d['total']:,}"
    if tool == "preview_order":
        return f"₹{d['total']:,}, about {d['eta_minutes']} minutes"
    if tool == "get_usual_orders":
        return f"{len(d['usuals'])} usual dishes"
    return f"{d.get('order_id', '')} {d.get('status', '')}".strip()


class Turn:
    def __init__(self, box: Toolbox, state: dict):
        self.box, self.state = box, state
        self.events: asyncio.Queue[Event] = asyncio.Queue()
        self.cart_changed = False
        self.preview_wanted = False
        self.trace: list[dict] = []

    async def call(self, tool: str, args: dict) -> ToolResult:
        """Run a tool for an engine: tighten the arguments, record it, tell the browser."""
        if tool == "place_order":  # not offered to the model; refuse it even if one is made up
            return ToolResult(False, {"error": {"code": "NOT_ALLOWED", "message": "Only the user's yes can place an order."}}, "")
        if tool == "preview_order":  # the turn always ends with one preview, made in finish()
            self.preview_wanted = True
            return ToolResult(True, {"status": "The app will show the preview now."}, "")
        return await self._run(tool, args)

    async def _run(self, tool: str, args: dict) -> ToolResult:
        args = self.box.limits.tighten(tool, args)
        entry = {"id": len(self.trace), "name": tool, "args": args}
        self.trace.append(entry)
        await self.events.put({"type": "tool_start", **entry})
        started = time.perf_counter()
        result = await self.box.call(tool, args)
        entry.update(ok=result.ok, summary=_summary(tool, result), ms=round((time.perf_counter() - started) * 1000))
        await self.events.put({"type": "tool_end", **entry})
        if result.ok and tool in CART_TOOLS:
            self.cart_changed = True
            self.state["pending"] = None  # whatever was previewed before is no longer the cart
        if result.ok and tool in CART_TOOLS | {"view_cart"}:
            await self.events.put({"type": "cart", "cart": result.data})
        if result.ok and tool == "search_restaurants":
            self.state["shown"] = [
                {"dish_id": d["dish_id"], "name": d["name"], "price": d["price"], "restaurant": r["name"]}
                for r in result.data["restaurants"] + result.data["alternatives"] for d in r["dishes"][:2]
            ][:8]  # fmt: skip
        return result

    async def preview(self) -> tuple[str, dict | None]:
        result = await self._run("preview_order", {})
        if not result.ok:
            return result.error.get("message", "I couldn't prepare the order."), None
        self.state["pending"] = {"confirmation_id": result.data["confirmation_id"], "stage": 1}
        await self.events.put({"type": "preview", "preview": result.data})
        return _preview_text(result.data), result.data

    async def place(self) -> tuple[str, dict | None]:
        """Only reached when this message is a clear yes and the previous reply was a preview."""
        pending = self.state.pop("pending")
        result = await self._run("place_order", {"confirmation_id": pending["confirmation_id"]})
        if result.ok:
            o = result.data
            self.state["max_total"] = None
            self.state["shown"] = []
            await self.events.put({"type": "cart", "cart": {"items": [], "total": 0, "warnings": []}})
            await self.events.put({"type": "order", "order": o})
            return f"Order placed with {o['restaurant_name']}. It should arrive in about {o['eta_minutes']} minutes, and I'll post updates here.", o
        if result.error.get("code") == "RECONFIRMATION_REQUIRED":
            self.state["pending"] = {"confirmation_id": result.error["confirmation_id"], "stage": 2}
            await self.events.put({"type": "reconfirm", "total": result.error["total"], "reasons": result.error["reasons"]})
            return f"Just checking, because ₹{result.error['total']:,} is {' and '.join(result.error['reasons'])}. Nothing is ordered yet. Do you still want to go ahead?", None
        if result.error.get("code") in ("CONFIRMATION_EXPIRED", "CART_CHANGED", "CONFIRMATION_USED"):
            text, _ = await self.preview()
            return "That preview is out of date, so here is a fresh one. " + text, None
        return result.error.get("message", "I couldn't place the order."), None


def _load(user_id: int) -> tuple[str, dict]:
    with session_scope() as db:
        p = accounts.get_profile(db, user_id)
        profile = {"diet": p.diet, "allergens": p.allergens, "city": p.city, "default_budget": p.default_budget}
        return accounts.issue_token(db, user_id, "genie", timedelta(minutes=10)), profile


def _drop(token: str) -> None:
    with session_scope() as db:
        accounts.revoke_token(db, token)


async def run_turn(user_id: int, message: str, history: list[dict], state: dict) -> AsyncIterator[Event]:
    """Yield events for the browser. `state` is changed in place and saved by the caller."""
    async with _locks[user_id]:
        started = time.perf_counter()
        usage = llm.Usage()
        token, profile = await run_in_threadpool(_load, user_id)
        meta = {"engine": "policy", "text": "", "trace": [], "order": None, "preview": None}
        try:
            async with open_toolbox(token, _limits(message, state)) as box:
                turn = Turn(box, state)

                async def work() -> None:
                    try:
                        await _decide(turn, message, history, profile, usage, meta)
                    finally:
                        await turn.events.put({"type": "_end"})

                task = asyncio.create_task(work())
                try:
                    while (event := await turn.events.get())["type"] != "_end":
                        yield event
                    await task  # surface any error from the worker
                finally:
                    task.cancel()
                meta["trace"] = turn.trace
        finally:
            await run_in_threadpool(_drop, token)
        yield {
            "type": "done", "engine": meta["engine"], "text": meta["text"], "trace": meta["trace"],
            "order": meta["order"], "preview": meta["preview"], "awaiting_yes": bool(state.get("pending")),
            "tool_calls": len(meta["trace"]), "latency_ms": round((time.perf_counter() - started) * 1000),
            "usage": {"input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens, "requests": usage.requests, "cost_usd": round(usage.cost_usd, 6)},
        }  # fmt: skip


def _limits(message: str, state: dict) -> Limits:
    """Remember limits the user states, for the rest of the chat."""
    p = parse(message)
    state["allergens"] = sorted(set(state.get("allergens", [])) | set(p.allergens))
    if p.diet_stated:
        state["diet"] = p.diet_stated
    if p.max_total:
        state["max_total"] = p.max_total
    elif p.has_request and not p.edit and not p.adding:
        state["max_total"] = None  # a new request without a limit starts fresh
    return Limits(allergens=state["allergens"], diet=p.diet_request or state.get("diet"), max_total=state.get("max_total"))


async def _decide(turn: Turn, message: str, history: list[dict], profile: dict, usage: llm.Usage, meta: dict) -> None:
    state, parsed = turn.state, parse(message)

    async def say(text: str) -> None:
        if text:
            meta["text"] += text
            await turn.events.put({"type": "text", "delta": text})

    # 1. Yes or no to the preview we just showed. No model is involved.
    pending = state.get("pending")
    if pending and is_yes(message):
        text, meta["order"] = await turn.place()
        return await say(text)
    # Any other message withdraws the preview, so a later "yes" cannot place it by surprise.
    state["pending"] = None
    if pending and is_no(message):
        return await say("Okay, nothing was ordered. Your cart is still here if you want to change it.")

    cart = (await turn.box.call("view_cart", {})).data
    turn.box.calls -= 1  # housekeeping, not something the agent chose to do
    wants_checkout = parsed.action == "checkout" or (is_yes(message) and not state.get("asked"))
    if wants_checkout and cart["items"]:
        text, meta["preview"] = await turn.preview()
        return await say(text)

    # 2. Ask or act?
    asked_before, state["asked"] = state.get("asked", False), False
    question = clarifying_question(parsed, not cart["items"], asked_before)
    if question:
        state["asked"] = True
        return await say(question)

    # 3. Let an engine work out what to do.
    allow_cancel = "cancel" in message.lower()
    use_rules = not settings.llm_enabled
    if not use_rules:
        meta["engine"] = "llm"
        try:
            async for delta in llm.run(
                message, history, {**state, "asked": asked_before}, cart, profile, await turn.box.model_tools(allow_cancel),
                turn.call, lambda: turn.preview_wanted, usage,
                lambda: bool(cart["items"]) or turn.cart_changed,
            ):  # fmt: skip
                await say(delta)
        except llm.LLMUnavailable as err:
            log.warning("LLM unavailable (%s), using rules", err)
            await turn.events.put({"type": "notice", "text": "The AI model is busy, so I'm using basic mode for this message."})
            use_rules = not turn.cart_changed  # do not repeat work that already reached the cart
            meta["engine"] = "rules_fallback"
    else:
        meta["engine"] = "rules"
    if use_rules:
        await say(await rules.run(parsed, turn.call, cart, profile["city"], state.get("max_total"), allow_cancel, asked_before))

    # 4. If the cart changed, code shows the preview. The model cannot forget to, or skip it.
    if turn.cart_changed or turn.preview_wanted:
        cart = (await turn.box.call("view_cart", {})).data
        turn.box.calls -= 1
        if cart["items"]:
            text, meta["preview"] = await turn.preview()
            await say((" " if meta["text"] and not meta["text"].endswith((" ", "\n")) else "") + text)
        elif not meta["text"]:
            await say("Your cart is empty now. What would you like?")
    elif meta["engine"] == "llm" and not cart["items"] and llm.claims_an_order(meta["text"]):
        await say(" Correction: nothing is in your cart yet. Tell me the dish again and I'll add it.")
    if not meta["text"].strip():
        await say("I didn't catch that. Tell me a dish, a cuisine or a budget.")
    state["asked"] = meta["text"].rstrip().endswith("?") and meta["preview"] is None


def encode(event: Event) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
