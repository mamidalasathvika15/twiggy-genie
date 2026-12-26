"""Restaurant search and menus."""

import re
from dataclasses import dataclass, field, replace

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..errors import TwiggyError
from ..models import Dish, Profile, Restaurant
from . import geo, guardrails
from .sanitize import safe_description
from .schemas import DishOut, MenuResult, RestaurantMatch, RestaurantOut, SearchResult, WithheldDish

DESSERTS = {"gulab jamun", "rasmalai", "fruit custard", "chocolate brownie", "peanut chikki"}
_STOPWORDS = {"a", "an", "the", "some", "and", "or", "with", "of", "for", "in", "from", "food", "dish", "dishes",
              "restaurant", "me", "please", "something", "best", "good"}  # fmt: skip
_SYNONYMS = {"briyani": "biryani", "biriyani": "biryani", "manchurain": "manchurian", "prawns": "prawn",
             "noodles": "noodle", "dosai": "dosa"}  # fmt: skip


@dataclass
class SearchFilters:
    query: str | None = None
    cuisine: str | None = None
    veg_only: bool = False
    max_price: int | None = None
    min_rating: float | None = None
    max_eta_minutes: int | None = None
    min_spice: int | None = None
    max_spice: int | None = None
    exclude_allergens: list[str] = field(default_factory=list)
    diet: str | None = None  # only ever used to tighten the profile's diet
    sort_by: str = "relevance"
    include_closed: bool = False
    limit: int = 5
    dishes_per_restaurant: int = 3


def stem(word: str) -> str:
    word = _SYNONYMS.get(word, word)
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        word = word[:-1]
    return _SYNONYMS.get(word, word)


def tokens(text: str) -> set[str]:
    return {stem(w) for w in re.findall(r"[a-z0-9]+", text.lower())}


def query_tokens(text: str) -> set[str]:
    return {stem(w) for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _STOPWORDS}


def base_name(name: str) -> str:
    """'Masala Dosa (Large)' -> 'masala dosa'"""
    return re.sub(r"\s*\(.*\)", "", name).lower()


def strictest_diet(profile_diet: str, requested: str | None) -> str:
    """A request can tighten the saved diet but never loosen it."""
    if not requested:
        return profile_diet
    order = ["nonveg", "eggetarian", "veg", "jain"]
    return max(profile_diet, guardrails.normalize_diet(requested), key=order.index)


def distance_to(profile: Profile, r: Restaurant) -> float:
    return geo.distance_km(profile.lat, profile.lng, r.lat, r.lng)


def dish_eta(profile: Profile, dish: Dish) -> int:
    return dish.prep_minutes + geo.travel_minutes(distance_to(profile, dish.restaurant))


def restaurant_out(profile: Profile, r: Restaurant) -> RestaurantOut:
    return RestaurantOut(
        restaurant_id=r.id, name=r.name, city=r.city, cuisine=r.cuisine, description=safe_description(r),
        rating=r.rating, price_band=r.price_band, is_open=r.is_open, open_hours=r.open_hours,
        distance_km=round(distance_to(profile, r), 1),
    )  # fmt: skip


def dish_out(profile: Profile, d: Dish, diet: str, allergens: list[str]) -> DishOut:
    found = guardrails.violations(d, diet, allergens)
    return DishOut(
        dish_id=d.id, name=d.name, price=d.price, veg_type=d.veg_type, jain_friendly=d.jain_friendly,
        spice_level=d.spice_level, allergens=d.allergens, rating=d.rating, eta_minutes=dish_eta(profile, d),
        allowed=not found, blocked_because=[v["reason"] for v in found],
    )  # fmt: skip


def _closest(db: Session, profile: Profile, f: SearchFilters) -> list[RestaurantMatch]:
    """The dish is not sold here, so look for its main words: "paneer biryani" tries biryani, then paneer.
    The cuisine is dropped, since the caller usually guessed it. Every other filter still applies, so diet, allergens, price and time limits are never relaxed."""
    words = [stem(w) for w in re.findall(r"[a-z]+", (f.query or "").lower()) if w not in _STOPWORDS]
    if len(words) < 2:
        return []
    for word in reversed(words):
        found = search(db, profile, replace(f, query=word, cuisine=None, limit=3), suggest=False).restaurants
        # The word must be in the dish, not only in a restaurant's name.
        found = [r for r in found if word in tokens(r.dishes[0].name)]
        if found:
            return found
    return []


def search(db: Session, profile: Profile, f: SearchFilters, suggest: bool = True) -> SearchResult:
    diet = strictest_diet(profile.diet, "veg" if f.veg_only and not f.diet else f.diet)
    allergens = guardrails.normalize_allergens(profile.allergens + f.exclude_allergens)

    stmt = select(Dish).join(Dish.restaurant).where(Restaurant.city == profile.city)
    if not f.include_closed:
        stmt = stmt.where(Restaurant.is_open.is_(True))
    if f.min_rating is not None:
        stmt = stmt.where(Restaurant.rating >= f.min_rating)
    if f.max_price is not None:
        stmt = stmt.where(Dish.price <= f.max_price)
    if f.min_spice is not None:
        stmt = stmt.where(Dish.spice_level >= f.min_spice)
    if f.max_spice is not None:
        stmt = stmt.where(Dish.spice_level <= f.max_spice)

    wanted = query_tokens(f.query or "")
    if wanted == {"sweet"}:  # but "Sweet Corner 85" is a restaurant name
        wanted = {"dessert"}
    cuisine = query_tokens(f.cuisine or "")
    safe: dict[str, list[tuple[float, Dish, DishOut]]] = {}
    withheld: dict[str, tuple[str, str]] = {}
    for dish in db.scalars(stmt):
        r = dish.restaurant
        in_dish = tokens(dish.name) | ({"dessert"} if base_name(dish.name) in DESSERTS else set())
        if cuisine and not cuisine <= tokens(r.cuisine):
            continue
        # Dessert restaurants also sell mains, so "a dessert" has to mean the dish, not the shop.
        if "dessert" in wanted | cuisine and "dessert" not in in_dish:
            continue
        if wanted and not wanted <= in_dish | tokens(r.name) | tokens(r.cuisine):
            continue
        out = dish_out(profile, dish, diet, allergens)
        if f.max_eta_minutes is not None and out.eta_minutes > f.max_eta_minutes:
            continue
        if not out.allowed:
            if cuisine or wanted & in_dish:
                withheld.setdefault(re.sub(r"\s*\(.*\)", "", dish.name), ("; ".join(out.blocked_because), r.cuisine))
            continue
        # A dish whose own name matches beats one that matches through its restaurant's name.
        relevance = 10 * len(wanted & in_dish) + dish.rating + r.rating / 2 - out.eta_minutes / 60
        safe.setdefault(r.id, []).append((relevance, dish, out))

    dish_key = {
        "price": lambda t: (t[2].price, -t[0]),
        "eta": lambda t: (t[2].eta_minutes, -t[0]),
        "spice": lambda t: (-t[2].spice_level, -t[0]),
    }.get(f.sort_by, lambda t: (-t[0],))
    groups = [sorted(rows, key=dish_key) for rows in safe.values()]
    if f.sort_by == "rating":
        groups.sort(key=lambda rows: -rows[0][1].restaurant.rating)
    else:
        groups.sort(key=lambda rows: dish_key(rows[0]))

    matches = [
        RestaurantMatch(
            **restaurant_out(profile, rows[0][1].restaurant).model_dump(),
            dishes=[row[2] for row in rows[: f.dishes_per_restaurant]],
        )
        for rows in groups[: f.limit]
    ]
    unknown = guardrails.unverifiable_allergens(allergens)
    notes = []
    alternatives = _closest(db, profile, f) if suggest and not matches and not withheld else []
    if alternatives:
        notes.append(
            f"{f.query} is not available in {profile.city} with these filters. `alternatives` has the closest dishes, "
            "already safe for this user. Add the best one in the quantity asked for and tell the user it is a substitute. "
            "Nothing is ordered until they confirm."
        )
    elif not matches:
        notes.append("Nothing safe matches every filter. Tell the user plainly, then relax one filter or offer an alternative.")
    if unknown:
        notes.append(f"The menu data has no tag for {', '.join(unknown)}, so these dishes are not verified free of it.")
    return SearchResult(
        restaurants=matches,
        total_restaurants=len(groups),
        withheld=[WithheldDish(name=n, reason=why, cuisine=c) for n, (why, c) in list(withheld.items())[:6]],
        alternatives=alternatives,
        note=" ".join(notes),
    )


def get_menu(
    db: Session, profile: Profile, restaurant_id: str, only_allowed: bool = False,
    exclude_allergens: list[str] | None = None, diet: str | None = None,
) -> MenuResult:  # fmt: skip
    r = db.get(Restaurant, restaurant_id.strip().upper())
    if not r:
        raise TwiggyError("RESTAURANT_NOT_FOUND", f"There is no restaurant with id {restaurant_id[:20]!r}.", 404)
    diet = strictest_diet(profile.diet, diet)
    allergens = guardrails.normalize_allergens(profile.allergens + (exclude_allergens or []))
    dishes = db.scalars(select(Dish).where(Dish.restaurant_id == r.id).order_by(Dish.id))
    rows = [dish_out(profile, d, diet, allergens) for d in dishes]
    return MenuResult(
        restaurant=restaurant_out(profile, r), dishes=[d for d in rows if d.allowed or not only_allowed]
    )
