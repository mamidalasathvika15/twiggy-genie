"""Preview, place, track and cancel orders, plus the status simulator."""

import hashlib
import json
import secrets
import threading
from collections import Counter, defaultdict
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..config import settings
from ..db import session_scope, utcnow
from ..errors import TwiggyError
from ..models import Confirmation, Dish, Order, OrderEvent, OrderItem, Profile
from . import cart as carts
from . import catalog, guardrails
from .schemas import CartLine, CartOut, OrderEventOut, OrderOut, PreviewOut, UsualDish, UsualsOut

FLOW = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
SECONDS_IN = {
    "PLACED": settings.sim_placed,
    "ACCEPTED": settings.sim_accepted,
    "PREPARING": settings.sim_preparing,
    "OUT_FOR_DELIVERY": settings.sim_out_for_delivery,
}
CANCELLABLE = ("PLACED", "ACCEPTED")  # once the kitchen starts, food is being made


# Is any order still moving? With none, the simulator leaves the database alone, so a serverless
# database can go to sleep. Reading an order also advances it, so a missed wake-up does no harm.
_active = threading.Event()
_active.set()  # after a restart, look once


def simulate() -> None:
    """One simulator tick. Costs nothing when no order is active."""
    if not _active.is_set():
        return
    _active.clear()
    with session_scope() as db:
        advance(db)
        if db.scalars(select(Order.id).where(Order.next_change_at.is_not(None)).limit(1)).first():
            _active.set()


def _fingerprint(profile: Profile, cart: CartOut) -> str:
    """Hash of everything the user agreed to. If any of it changes, the old yes is void."""
    agreed = {
        "restaurant": cart.restaurant_id,
        "items": sorted((i.dish_id, i.quantity, i.unit_price) for i in cart.items),
        "address": [profile.address, profile.lat, profile.lng],
    }
    return hashlib.sha256(json.dumps(agreed, sort_keys=True).encode()).hexdigest()


def _checked_cart(db: Session, profile: Profile) -> CartOut:
    """Re-run every rule. A restaurant may have closed, or the profile changed, since the add."""
    rows = carts.items(db, profile.user_id)
    if not rows:
        raise TwiggyError("CART_EMPTY", "The cart is empty. Add a dish first.")
    for row in rows:
        carts.assert_orderable(profile, row.dish)
    return carts.view(db, profile)


def _new_confirmation(db: Session, profile: Profile, cart: CartOut, reasons: list[str], stage: int):
    row = Confirmation(
        id="cnf_" + secrets.token_urlsafe(18), user_id=profile.user_id, fingerprint=_fingerprint(profile, cart),
        total=cart.total, reconfirm_reasons=reasons, stage=stage,
        expires_at=utcnow() + timedelta(seconds=settings.confirmation_ttl_seconds),
    )  # fmt: skip
    db.add(row)
    db.flush()
    return row


def preview(db: Session, profile: Profile, max_total: int | None = None) -> PreviewOut:
    cart = _checked_cart(db, profile)
    reasons = []
    if cart.total > settings.high_value_limit:
        reasons.append(f"above ₹{settings.high_value_limit:,}")
    if profile.default_budget and cart.total > profile.default_budget:
        reasons.append(f"above your ₹{profile.default_budget:,} budget")
    if max_total and cart.total > max_total:
        reasons.append(f"above the ₹{max_total:,} limit you gave")
    row = _new_confirmation(db, profile, cart, reasons, stage=1)
    return PreviewOut(
        confirmation_id=row.id, expires_at=row.expires_at.isoformat(), cart=cart, total=cart.total,
        eta_minutes=cart.eta_minutes or 0, delivery_address=f"{profile.address}, {profile.city}",
        requires_second_confirmation=bool(reasons), second_confirmation_reasons=reasons,
        next_step="Show this to the user and wait for a clear yes. Do not call place_order before that.",
    )  # fmt: skip


def place(db: Session, profile: Profile, confirmation_id: str) -> OrderOut:
    now = utcnow()
    row = db.get(Confirmation, confirmation_id.strip())
    if not row or row.user_id != profile.user_id:  # the same answer for both, so ids cannot be probed
        raise TwiggyError("CONFIRMATION_INVALID", "That confirmation id is not valid. Call preview_order first.")
    if row.used_at:
        raise TwiggyError("CONFIRMATION_USED", "That confirmation id was already used. Call preview_order again.")
    if row.expires_at <= now:
        raise TwiggyError("CONFIRMATION_EXPIRED", "That confirmation has expired. Call preview_order again.")
    cart = _checked_cart(db, profile)
    if _fingerprint(profile, cart) != row.fingerprint:
        raise TwiggyError("CART_CHANGED", "The cart or address changed after the preview. Call preview_order again.")

    # Atomic claim: if two requests race with one id, only one of them can flip used_at.
    claimed = db.execute(
        update(Confirmation)
        .where(Confirmation.id == row.id, Confirmation.used_at.is_(None))
        .values(used_at=now)
        .execution_options(synchronize_session=False)
    ).rowcount
    if claimed != 1:
        raise TwiggyError("CONFIRMATION_USED", "That confirmation id was already used. Call preview_order again.")

    if row.reconfirm_reasons and row.stage == 1:
        second = _new_confirmation(db, profile, cart, row.reconfirm_reasons, stage=2)
        db.commit()  # keep the claim and the new id even though this call reports an error
        raise TwiggyError(
            "RECONFIRMATION_REQUIRED",
            f"Nothing has been ordered yet, because the total ₹{cart.total:,} is {' and '.join(row.reconfirm_reasons)}. "
            "Ask the user again, and only after a second yes call place_order with the new confirmation_id.",
            confirmation_id=second.id, total=cart.total, reasons=row.reconfirm_reasons,
        )  # fmt: skip

    order = Order(
        id="ORD-" + secrets.token_hex(5).upper(), user_id=profile.user_id, confirmation_id=row.id,
        restaurant_id=cart.restaurant_id, status="PLACED", total=cart.total,
        address=f"{profile.address}, {profile.city}", eta_minutes=cart.eta_minutes, placed_at=now,
        next_change_at=now + timedelta(seconds=SECONDS_IN["PLACED"]),
        items=[OrderItem(dish_id=i.dish_id, name=i.name, unit_price=i.unit_price, quantity=i.quantity) for i in cart.items],
        events=[OrderEvent(status="PLACED", at=now)],
    )  # fmt: skip
    db.add(order)
    carts.clear(db, profile.user_id)
    db.flush()
    db.refresh(order)
    _active.set()
    return order_out(db, order)


def order_out(db: Session, o: Order) -> OrderOut:
    dishes = {d.id: d for d in db.scalars(select(Dish).where(Dish.id.in_([i.dish_id for i in o.items])))}
    return OrderOut(
        order_id=o.id, status=o.status, restaurant_id=o.restaurant_id, restaurant_name=o.restaurant.name,
        items=[
            CartLine(
                dish_id=i.dish_id, name=i.name, quantity=i.quantity, unit_price=i.unit_price,
                line_total=i.unit_price * i.quantity, veg_type=dishes[i.dish_id].veg_type,
                spice_level=dishes[i.dish_id].spice_level, allergens=dishes[i.dish_id].allergens,
            )
            for i in o.items
        ],
        total=o.total, eta_minutes=o.eta_minutes, delivery_address=o.address, placed_at=o.placed_at.isoformat(),
        can_cancel=o.status in CANCELLABLE,
        timeline=[OrderEventOut(status=e.status, at=e.at.isoformat()) for e in o.events],
    )  # fmt: skip


def _find(db: Session, user_id: int, order_id: str | None) -> Order:
    stmt = select(Order).where(Order.user_id == user_id)
    if order_id:
        stmt = stmt.where(Order.id == order_id.strip().upper())
    order = db.scalars(stmt.order_by(Order.placed_at.desc()).limit(1)).first()
    if not order:
        raise TwiggyError("ORDER_NOT_FOUND", "No such order on this account.", 404)
    return order


def track(db: Session, user_id: int, order_id: str | None = None) -> OrderOut:
    advance(db, user_id=user_id)  # correct even if the host was asleep and the background loop was not running
    return order_out(db, _find(db, user_id, order_id))


def cancel(db: Session, user_id: int, order_id: str) -> OrderOut:
    advance(db, user_id=user_id)
    order = _find(db, user_id, order_id)
    changed = db.execute(
        update(Order)
        .where(Order.id == order.id, Order.status.in_(CANCELLABLE))
        .values(status="CANCELLED", next_change_at=None)
        .execution_options(synchronize_session=False)
    ).rowcount
    if not changed:
        message = {
            "CANCELLED": "This order is already cancelled.",
            "DELIVERED": "This order was already delivered.",
        }.get(order.status, "The kitchen has started this order, so it can no longer be cancelled.")
        raise TwiggyError("CANNOT_CANCEL", message)
    db.add(OrderEvent(order_id=order.id, status="CANCELLED", at=utcnow()))
    db.flush()
    db.refresh(order)
    return order_out(db, order)


def history(db: Session, user_id: int, limit: int = 20) -> list[OrderOut]:
    advance(db, user_id=user_id)
    stmt = select(Order).where(Order.user_id == user_id).order_by(Order.placed_at.desc()).limit(limit)
    return [order_out(db, o) for o in db.scalars(stmt)]


def advance(db: Session, user_id: int | None = None, now: datetime | None = None) -> int:
    """Move due orders forward. Each step is a compare-and-set, so it cannot undo a cancel."""
    now = now or utcnow()
    stmt = select(Order).where(Order.next_change_at.is_not(None), Order.next_change_at <= now)
    if user_id is not None:
        stmt = stmt.where(Order.user_id == user_id)
    moved = 0
    for order in db.scalars(stmt):
        status, due = order.status, order.next_change_at
        while due and due <= now:
            nxt = FLOW[FLOW.index(status) + 1]
            next_due = due + timedelta(seconds=SECONDS_IN[nxt]) if nxt in SECONDS_IN else None
            ok = db.execute(
                update(Order)
                .where(Order.id == order.id, Order.status == status)
                .values(status=nxt, next_change_at=next_due)
                .execution_options(synchronize_session=False)
            ).rowcount
            if not ok:
                break
            db.add(OrderEvent(order_id=order.id, status=nxt, at=due))
            status, due, moved = nxt, next_due, moved + 1
        db.flush()
        db.refresh(order)
    return moved


def usuals(db: Session, profile: Profile, restaurant: str | None = None, limit: int = 3) -> UsualsOut:
    """What this person orders most, skipping anything that is no longer safe for them."""
    counts: Counter = Counter()
    quantities: dict[str, list[int]] = defaultdict(list)
    stmt = select(Order).where(Order.user_id == profile.user_id, Order.status != "CANCELLED")
    for order in db.scalars(stmt):
        for item in order.items:
            counts[item.dish_id] += 1
            quantities[item.dish_id].append(item.quantity)
    wanted = catalog.query_tokens(restaurant or "")
    out = []
    for dish_id, n in counts.most_common():
        dish = db.get(Dish, dish_id)
        r = dish.restaurant
        if wanted and not wanted <= catalog.tokens(r.name):
            continue
        if r.city != profile.city or guardrails.violations(dish, profile.diet, profile.allergens):
            continue
        out.append(
            UsualDish(
                dish_id=dish.id, name=dish.name, price=dish.price, restaurant_id=r.id, restaurant_name=r.name,
                restaurant_is_open=r.is_open, times_ordered=n,
                usual_quantity=Counter(quantities[dish_id]).most_common(1)[0][0],
            )
        )  # fmt: skip
        if len(out) == limit:
            break
    return UsualsOut(usuals=out)
