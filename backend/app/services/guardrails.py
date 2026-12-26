"""Diet and allergen rules.

Pure functions with no database and no model. Search, menus, add_to_cart, preview_order and
place_order all call the same check, so there is one place to read and one place to test.
"""

from ..errors import TwiggyError

DIETS = ("veg", "jain", "eggetarian", "nonveg")
KNOWN_ALLERGENS = ("dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut")

_DIET_ALIASES = {
    "vegetarian": "veg", "pure_veg": "veg", "vegitarian": "veg", "egg": "eggetarian", "eggitarian": "eggetarian",
    "non_veg": "nonveg", "nonvegetarian": "nonveg", "non_vegetarian": "nonveg", "any": "nonveg",
}  # fmt: skip
_ALLERGEN_ALIASES = {
    "milk": ["dairy"], "lactose": ["dairy"], "cheese": ["dairy"], "paneer": ["dairy"], "butter": ["dairy"],
    "curd": ["dairy"], "ghee": ["dairy"], "cream": ["dairy"],
    "eggs": ["egg"], "wheat": ["gluten"], "maida": ["gluten"], "atta": ["gluten"],
    "peanuts": ["peanut"], "groundnut": ["peanut"], "groundnuts": ["peanut"], "moongphali": ["peanut"],
    "prawn": ["shellfish"], "prawns": ["shellfish"], "shrimp": ["shellfish"], "crab": ["shellfish"],
    "lobster": ["shellfish"], "seafood": ["shellfish"], "soya": ["soy"], "soybean": ["soy"], "tofu": ["soy"],
    "tree_nuts": ["tree_nut"], "treenut": ["tree_nut"], "treenuts": ["tree_nut"], "cashew": ["tree_nut"],
    "cashews": ["tree_nut"], "almond": ["tree_nut"], "almonds": ["tree_nut"], "pistachio": ["tree_nut"],
    "walnut": ["tree_nut"], "kaju": ["tree_nut"], "badam": ["tree_nut"],
    # A bare "nuts" is unclear, so take the safe reading and block both kinds.
    "nut": ["peanut", "tree_nut"], "nuts": ["peanut", "tree_nut"],
}  # fmt: skip


def _key(text: str) -> str:
    return "_".join(str(text).lower().replace("-", " ").replace("_", " ").split())


def normalize_diet(value: str) -> str:
    key = _key(value)
    key = _DIET_ALIASES.get(key, key)
    if key not in DIETS:
        raise TwiggyError("INVALID_DIET", f"Diet must be one of: {', '.join(DIETS)}.", 422)
    return key


def normalize_allergens(values: list[str] | None) -> list[str]:
    """Map everyday words onto the dataset's tags. Unknown words are kept, never dropped."""
    out: set[str] = set()
    for value in values or []:
        key = _key(value)
        if key:
            out.update(_ALLERGEN_ALIASES.get(key, [key]))
    return sorted(out)


def unverifiable_allergens(allergens: list[str]) -> list[str]:
    """Allergens the menu data has no tag for, so we cannot promise a dish is free of them."""
    return [a for a in allergens if a not in KNOWN_ALLERGENS]


def diet_allows(diet: str, veg_type: str, jain_friendly: bool) -> bool:
    if diet == "nonveg":
        return True
    if diet == "eggetarian":
        return veg_type in ("veg", "egg")
    if diet == "veg":
        return veg_type == "veg"
    return veg_type == "veg" and jain_friendly  # jain, and anything unexpected gets the strictest rule


def violations(dish, diet: str, allergens: list[str]) -> list[dict]:
    """Every reason this person must not be served this dish. An empty list means it is fine."""
    found = []
    hits = sorted(set(dish.allergens) & set(allergens))
    if hits:
        found.append({"code": "ALLERGEN_BLOCKED", "reason": f"contains {', '.join(h.replace('_', ' ') for h in hits)}"})
    if not diet_allows(diet, dish.veg_type, dish.jain_friendly):
        kind = {"veg": "is not Jain-friendly", "egg": "contains egg", "nonveg": "is non-vegetarian"}[dish.veg_type]
        found.append({"code": "DIET_BLOCKED", "reason": f"{kind}, which breaks a {diet} diet"})
    return found


def assert_allowed(dish, diet: str, allergens: list[str]) -> None:
    found = violations(dish, diet, allergens)
    if found:
        reasons = " and ".join(v["reason"] for v in found)
        raise TwiggyError(found[0]["code"], f"{dish.name} {reasons}. It was not added.", dish_id=dish.id)
