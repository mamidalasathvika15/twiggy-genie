"""Pure functions: guardrails, message parsing, delivery time."""

import json
from types import SimpleNamespace

import pytest

from app.agent.nlu import is_no, is_yes, parse
from app.config import settings
from app.services import geo, guardrails, orders
from app.services.catalog import strictest_diet

DISHES = [SimpleNamespace(**d) for d in json.loads((settings.data_dir / "dishes.json").read_text(encoding="utf-8"))]


@pytest.mark.parametrize("diet", guardrails.DIETS)
def test_every_dish_against_every_diet_and_allergen(diet):
    """All 3,000 dishes, compared with the rules written out a second way."""
    for d in DISHES:
        expected = {
            "nonveg": True, "eggetarian": d.veg_type != "nonveg", "veg": d.veg_type == "veg",
            "jain": d.veg_type == "veg" and d.jain_friendly,
        }[diet]  # fmt: skip
        assert (not guardrails.violations(d, diet, [])) == expected
        for allergen in guardrails.KNOWN_ALLERGENS:
            assert bool(guardrails.violations(d, "nonveg", [allergen])) == (allergen in d.allergens)


def test_allergen_words_are_understood_and_unknown_ones_are_kept():
    assert guardrails.normalize_allergens(["Peanuts", "MILK", "tree nuts"]) == ["dairy", "peanut", "tree_nut"]
    assert guardrails.normalize_allergens(["nuts"]) == ["peanut", "tree_nut"]
    assert guardrails.normalize_allergens(["sesame"]) == ["sesame"]
    assert guardrails.unverifiable_allergens(["sesame", "egg"]) == ["sesame"]


def test_chat_can_tighten_a_diet_but_not_loosen_it():
    assert strictest_diet("nonveg", "veg") == "veg"
    assert strictest_diet("jain", "nonveg") == "jain"


@pytest.mark.parametrize("text", ["yes", "Yes please!", "haan, kar do", "ok go ahead", "place it", "sure, thanks"])
def test_yes(text):
    assert is_yes(text)


@pytest.mark.parametrize("text", ["yes but make it two", "yes and add a dosa", "yesterday's order", "no", "is it spicy? yes?no", "maybe", "ok what about dessert"])
def test_not_a_yes(text):
    assert not is_yes(text)


def test_no():
    assert is_no("No.") and is_no("not yet") and not is_no("no peanuts please")


def test_parse_the_example_from_the_brief():
    p = parse("order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I'm vegetarian")
    assert (p.max_total, p.max_eta, p.min_spice, p.allergens, p.diet_stated) == (300, 30, 3, ["peanut"], "veg")


def test_parse_hinglish():
    p = parse("kuch teekha khana hai 300 se kam, peanut se allergy hai")
    assert (p.max_total, p.min_spice, p.allergens, p.dish) == (300, 3, ["peanut"], "")


def test_parse_edge_cases():
    assert parse("order from Spice House 7, whatever they recommend").quantity is None
    assert parse("I'm allergic to milk and sesame").allergens == ["dairy", "sesame"]
    assert parse("dosa without paneer").allergens == []  # an ingredient, not an allergy
    assert parse("chicken biryani for two").quantity == 2


def test_travel_time():
    assert geo.travel_minutes(0) == 0
    assert geo.travel_minutes(10) == 32  # 13 km of road at 25 km/h is 31.2 minutes


def test_order_states():
    assert orders.FLOW == ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
