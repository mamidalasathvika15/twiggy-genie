"""Cart changes. Every write passes the guardrails before it reaches the database."""

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..config import settings
from ..errors import TwiggyError
from ..models import CartItem, Dish, Profile
from . import catalog, guardrails
from .schemas import CartLine, CartOut


def items(db: Session, user_id: int) -> list[CartItem]:
    return list(db.scalars(select(CartItem).where(CartItem.user_id == user_id).order_by(CartItem.id)))


def view(db: Session, profile: Profile) -> CartOut:
    rows = items(db, profile.user_id)
    if not rows:
        return CartOut()
    r = rows[0].dish.restaurant
    lines = [
        CartLine(
            dish_id=i.dish_id, name=i.dish.name, quantity=i.quantity, unit_price=i.dish.price,
            line_total=i.dish.price * i.quantity, veg_type=i.dish.veg_type, spice_level=i.dish.spice_level,
            allergens=i.dish.allergens,
        )
        for i in rows
    ]  # fmt: skip
    total = sum(line.line_total for line in lines)
    warnings = []
    if profile.default_budget and total > profile.default_budget:
        warnings.append(f"This is above your ₹{profile.default_budget:,} budget.")
    if total > settings.high_value_limit:
        warnings.append(f"This is above ₹{settings.high_value_limit:,}, so you will be asked twice.")
    unknown = guardrails.unverifiable_allergens(profile.allergens)
    if unknown:
        warnings.append(f"Menus have no tag for {', '.join(unknown)}. Check with the restaurant.")
    return CartOut(
        restaurant_id=r.id, restaurant_name=r.name, items=lines, total=total,
        eta_minutes=max(catalog.dish_eta(profile, i.dish) for i in rows), warnings=warnings,
    )  # fmt: skip


def assert_orderable(profile: Profile, dish: Dish) -> None:
    r = dish.restaurant
    if not r.is_open:
        raise TwiggyError("RESTAURANT_CLOSED", f"{r.name} is closed and is not taking orders.")
    if r.city != profile.city or catalog.distance_to(profile, r) > settings.max_delivery_km:
        raise TwiggyError("OUT_OF_DELIVERY_AREA", f"{r.name} is in {r.city} and does not deliver to {profile.city}.")
    guardrails.assert_allowed(dish, profile.diet, profile.allergens)


def _check_quantity(quantity: int, minimum: int) -> None:
    if not minimum <= quantity <= settings.max_quantity:
        raise TwiggyError(
            "INVALID_QUANTITY", f"Quantity must be between {minimum} and {settings.max_quantity}.", 422
        )


def add(
    db: Session, profile: Profile, dish_id: str, quantity: int = 1, replace_cart: bool = False,
    exclude_allergens: list[str] | None = None, diet: str | None = None,
) -> CartOut:  # fmt: skip
    _check_quantity(quantity, 1)
    dish = db.get(Dish, dish_id.strip().upper())
    if not dish:
        raise TwiggyError("DISH_NOT_FOUND", f"There is no dish with id {dish_id[:20]!r}.", 404)
    assert_orderable(profile, dish)
    guardrails.assert_allowed(  # things the user said in this chat, on top of the saved profile
        dish, catalog.strictest_diet(profile.diet, diet), guardrails.normalize_allergens(exclude_allergens)
    )
    rows = items(db, profile.user_id)
    if rows and rows[0].dish.restaurant_id != dish.restaurant_id:
        if not replace_cart:
            raise TwiggyError(
                "CART_HAS_OTHER_RESTAURANT",
                f"The cart has items from {rows[0].dish.restaurant.name}. Ask the user, then set replace_cart to start over.",
            )
        clear(db, profile.user_id)
        rows = []
    existing = next((i for i in rows if i.dish_id == dish.id), None)
    if existing:
        _check_quantity(existing.quantity + quantity, 1)
        existing.quantity += quantity
    else:
        db.add(CartItem(user_id=profile.user_id, dish_id=dish.id, quantity=quantity, dish=dish))
    db.flush()
    return view(db, profile)


def set_quantity(db: Session, profile: Profile, dish_id: str, quantity: int) -> CartOut:
    _check_quantity(quantity, 0)
    item = next((i for i in items(db, profile.user_id) if i.dish_id == dish_id.strip().upper()), None)
    if not item:
        raise TwiggyError("NOT_IN_CART", "That dish is not in the cart.", 404)
    if quantity == 0:
        db.delete(item)
    else:
        assert_orderable(profile, item.dish)
        item.quantity = quantity
    db.flush()
    return view(db, profile)


def clear(db: Session, user_id: int) -> None:
    db.execute(delete(CartItem).where(CartItem.user_id == user_id))
    db.flush()
