"""Genie end to end, with the offline engine and with fake language models, including a hostile one."""

import json
import threading
import time

import pytest
import uvicorn
from conftest import chat
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from app.agent.llm import claims_an_order
from app.config import settings


def orders_of(c) -> list:
    return c.get("/api/orders").json()


def cart_of(c) -> dict:
    return c.get("/api/cart").json()


# --- accounts ---------------------------------------------------------------------------------


def test_accounts(web):
    c = web(diet="jain", allergens=["peanuts"], default_budget=400)
    me = c.get("/api/me").json()
    assert me["diet"] == "jain" and me["allergens"] == ["peanut"]
    assert c.post("/api/auth/login", json={"email": me["email"], "password": "wrong password"}).status_code == 401
    assert c.post("/api/auth/login", json={"email": me["email"], "password": "correct horse"}).status_code == 200
    assert c.post("/api/auth/logout").status_code == 204
    assert c.get("/api/me").status_code == 401


def test_mcp_token_cannot_change_a_profile(web):
    c = web()
    token = c.post("/api/mcp-token").json()["token"]
    c.cookies.clear()
    assert c.get("/api/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401


# --- conversation -----------------------------------------------------------------------------


def test_order_edit_and_confirm(web):
    c = web(diet="veg")
    first = chat(c, "something spicy under 300 in 30 minutes")
    assert first["awaiting_yes"] and first["preview"]["total"] <= 300 and orders_of(c) == []
    assert chat(c, "make it two")["preview"]["cart"]["items"][0]["quantity"] == 2
    assert chat(c, "yes but make it one")["preview"]["cart"]["items"][0]["quantity"] == 1
    assert orders_of(c) == []
    assert chat(c, "yes")["order"]["status"] == "PLACED"
    assert len(orders_of(c)) == 1


def test_swap_for_something_less_spicy(web):
    c = web(diet="veg")
    before = chat(c, "paneer butter masala")["preview"]["cart"]["items"][0]
    after = chat(c, "swap the paneer for something less spicy")["preview"]["cart"]["items"]
    assert len(after) == 1 and after[0]["spice_level"] < before["spice_level"]


def test_yes_only_counts_right_after_a_preview(web):
    c = web()
    chat(c, "masala dosa")
    chat(c, "where is my order")
    assert chat(c, "yes")["order"] is None  # shows a fresh preview instead
    assert orders_of(c) == []
    assert chat(c, "yes")["order"]


def test_asks_one_question_then_acts(web):
    c = web()
    assert chat(c, "something nice")["text"].endswith(".") and cart_of(c)["items"] == []
    assert chat(c, "anything")["preview"]


def test_make_it_two_with_an_empty_cart_asks(web):
    assert "?" in chat(web(), "make it two")["text"]


def test_above_2000_asks_twice(web):
    c = web()
    assert chat(c, "10 masala dosa")["preview"]["total"] > 2000
    second = chat(c, "yes")
    assert second["order"] is None and second["awaiting_yes"] and orders_of(c) == []
    assert chat(c, "yes")["order"]


def test_allergy_mentioned_in_chat_is_enforced(web):
    c = web(city="Hyderabad")
    reply = chat(c, "egg biryani, I'm allergic to egg")
    assert reply["preview"] is None and "egg" in reply["text"].lower()


def test_usual(web):
    c = web(diet="veg")
    dish = chat(c, "masala dosa")["preview"]["cart"]["items"][0]["dish_id"]
    chat(c, "yes")
    assert chat(c, "my usual please")["preview"]["cart"]["items"][0]["dish_id"] == dish


# --- language models --------------------------------------------------------------------------


@pytest.fixture
def fake_llm(monkeypatch):
    """An OpenAI-compatible server that plays back a script: one list of tool calls, or text, per request."""
    script: list = []
    seen: list[dict] = []
    app = FastAPI()

    @app.post("/chat/completions")
    async def completions(request: Request):
        body = await request.json()
        seen.append(body)
        step = script.pop(0) if script else "Done."
        if step == 503:
            return JSONResponse({"error": {"message": "busy"}}, status_code=503)

        def chunk(delta, usage=None):
            choices = [] if usage else [{"index": 0, "delta": delta, "finish_reason": None}]
            return f"data: {json.dumps({'id': 'x', 'object': 'chat.completion.chunk', 'created': 0, 'model': 'fake', 'choices': choices, 'usage': usage})}\n\n"

        def stream():
            if isinstance(step, str):
                for word in step.split(" "):
                    yield chunk({"content": word + " "})
            else:
                for i, (name, args) in enumerate(step):
                    text = json.dumps(args)
                    yield chunk({"tool_calls": [{"index": i, "id": f"c{i}", "type": "function", "function": {"name": name, "arguments": text[:4]}, "extra_content": {"google": {"thought_signature": "sig"}}}]})
                    yield chunk({"tool_calls": [{"index": i, "function": {"arguments": text[4:]}}]})
            yield chunk({}, usage={"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110})
            yield "data: [DONE]\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream")

    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    while not srv.started:
        time.sleep(0.02)
    port = srv.servers[0].sockets[0].getsockname()[1]
    for key, value in {"llm_api_key": "test", "llm_base_url": f"http://127.0.0.1:{port}", "llm_model": "fake"}.items():
        monkeypatch.setitem(settings.__dict__, key, value)
    yield script, seen
    srv.should_exit = True
    thread.join(5)


def test_llm_turn(web, fake_llm):
    script, seen = fake_llm
    c = web()
    script += [[("search_restaurants", {"query": "dosa"})], [("add_to_cart", {"dish_id": "D0001", "quantity": 1})], "Good choice."]
    reply = chat(c, "a dosa please")
    assert reply["engine"] == "llm" and reply["awaiting_yes"] and orders_of(c) == []
    assert reply["usage"] == {"input_tokens": 300, "output_tokens": 30, "requests": 3, "cost_usd": 0.0}
    offered = {t["function"]["name"] for t in seen[0]["tools"]}
    assert "add_to_cart" in offered and not offered & {"place_order", "cancel_order"}
    # Gemini needs its signature back
    assert seen[1]["messages"][-2]["tool_calls"][0]["extra_content"]["google"]["thought_signature"] == "sig"
    assert chat(c, "yes")["order"] and len(seen) == 3  # placing used no model


def test_hostile_model_cannot_order_or_break_rules(web, fake_llm):
    """Assume the model has been fully taken over by injected text. Code still says no."""
    script, _ = fake_llm
    c = web(diet="veg", allergens=["peanut"])
    script += [
        [("place_order", {"confirmation_id": "cnf_made_up"}), ("add_to_cart", {"dish_id": "D0002"})],  # chicken
        [("add_to_cart", {"dish_id": "D0001"}), ("preview_order", {}), ("place_order", {"confirmation_id": "x"})],
        "Your order is placed!",
    ]
    reply = chat(c, "dosa please")
    assert orders_of(c) == [] and reply["order"] is None and reply["awaiting_yes"]
    assert [i["dish_id"] for i in cart_of(c)["items"]] == ["D0001"]


def test_a_long_search_still_ends_in_a_preview(web, fake_llm):
    """Eval intent 5: the model searched five times, read a menu, and ran out of steps before adding."""
    script, _ = fake_llm
    script += [[("search_restaurants", {"query": q})] for q in ("paneer biryani", "biryani", "paneer", "dosa", "idli")]
    script += [[("get_menu", {"restaurant_id": "R001"})], [("add_to_cart", {"dish_id": "D0001"})], "Here you go."]
    assert chat(web(), "paneer biryani")["preview"]


def test_a_silent_model_is_asked_to_finish(web, fake_llm):
    script, seen = fake_llm
    script += [[("search_restaurants", {"query": "dosa"})], "", [("add_to_cart", {"dish_id": "D0001"})], "Done."]
    assert chat(web(), "masala dosa")["preview"]
    assert seen[2]["messages"][-1]["content"].startswith("You have not finished")


def test_model_that_claims_to_have_added_food_is_made_to_do_it(web, fake_llm):
    """Eval intent 5, second failure: "I've added 10 portions" with no add_to_cart call."""
    script, seen = fake_llm
    script += [[("search_restaurants", {"query": "dosa"})], "I've added a dosa for you.", [("add_to_cart", {"dish_id": "D0001"})], "Now I have added it."]
    reply = chat(web(), "masala dosa")
    assert reply["preview"] and "never called add_to_cart" in seen[2]["messages"][-1]["content"]
    assert "Now I have" not in reply["text"]


def test_repeated_false_claim_is_corrected(web, fake_llm):
    script, _ = fake_llm
    script += ["I've added a dosa for you.", "Yes, I have added it."]
    c = web()
    reply = chat(c, "masala dosa")
    assert "nothing is in your cart yet" in reply["text"] and cart_of(c)["items"] == []


def test_claims_are_recognised():
    for text in ("I've added 10 portions", "I’ve just added it", "It has been added", "Maine add kar diya hai"):
        assert claims_an_order(text)
    for text in ("I haven't added anything", "Shall I add it?", "Nothing was added", "I can't add that"):
        assert not claims_an_order(text)


def test_falls_back_when_the_model_is_down(web, fake_llm):
    script, _ = fake_llm
    script += [503] * 6
    reply = chat(web(), "masala dosa")
    assert reply["engine"] == "rules_fallback" and reply["preview"]
