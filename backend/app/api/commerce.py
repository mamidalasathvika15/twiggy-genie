"""REST version of the commerce API. Same services, same rules as the MCP tools."""

import asyncio
import json

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from ..db import get_db, session_scope
from ..models import Profile
from ..services import cart, catalog, orders
from ..services.schemas import CartOut, MenuResult, OrderOut, PreviewOut, SearchResult, UsualsOut
from .deps import current_profile

router = APIRouter(prefix="/api", tags=["commerce"])


@router.get("/restaurants")
def search(
    query: str | None = Query(None, max_length=100), cuisine: str | None = Query(None, max_length=40),
    veg_only: bool = False, max_price: int | None = Query(None, ge=1), min_rating: float | None = Query(None, ge=0, le=5),
    max_eta_minutes: int | None = Query(None, ge=1), min_spice: int | None = Query(None, ge=0, le=5),
    max_spice: int | None = Query(None, ge=0, le=5), sort_by: str = "relevance", include_closed: bool = False,
    limit: int = Query(10, ge=1, le=20), profile: Profile = Depends(current_profile), db: Session = Depends(get_db, scope="function"),
) -> SearchResult:  # fmt: skip
    return catalog.search(db, profile, catalog.SearchFilters(
        query=query, cuisine=cuisine, veg_only=veg_only, max_price=max_price, min_rating=min_rating,
        max_eta_minutes=max_eta_minutes, min_spice=min_spice, max_spice=max_spice, sort_by=sort_by,
        include_closed=include_closed, limit=limit,
    ))  # fmt: skip


@router.get("/restaurants/{restaurant_id}/menu")
def menu(restaurant_id: str, profile: Profile = Depends(current_profile), db: Session = Depends(get_db, scope="function")) -> MenuResult:
    return catalog.get_menu(db, profile, restaurant_id)


class AddIn(BaseModel):
    dish_id: str
    quantity: int = 1
    replace_cart: bool = False


class QuantityIn(BaseModel):
    quantity: int


class PlaceIn(BaseModel):
    confirmation_id: str


@router.get("/cart")
def view_cart(profile: Profile = Depends(current_profile), db: Session = Depends(get_db, scope="function")) -> CartOut:
    return cart.view(db, profile)


@router.post("/cart/items")
def add_item(body: AddIn, profile: Profile = Depends(current_profile), db: Session = Depends(get_db, scope="function")) -> CartOut:
    return cart.add(db, profile, body.dish_id, body.quantity, body.replace_cart)


@router.put("/cart/items/{dish_id}")
def set_item(
    dish_id: str, body: QuantityIn, profile: Profile = Depends(current_profile), db: Session = Depends(get_db, scope="function")
) -> CartOut:
    return cart.set_quantity(db, profile, dish_id, body.quantity)


@router.post("/orders/preview")
def preview(profile: Profile = Depends(current_profile), db: Session = Depends(get_db, scope="function")) -> PreviewOut:
    return orders.preview(db, profile)


@router.post("/orders", status_code=201)
def place(body: PlaceIn, profile: Profile = Depends(current_profile), db: Session = Depends(get_db, scope="function")) -> OrderOut:
    return orders.place(db, profile, body.confirmation_id)


@router.get("/orders")
def list_orders(profile: Profile = Depends(current_profile), db: Session = Depends(get_db, scope="function")) -> list[OrderOut]:
    return orders.history(db, profile.user_id)


@router.get("/usuals")
def usuals(profile: Profile = Depends(current_profile), db: Session = Depends(get_db, scope="function")) -> UsualsOut:
    return orders.usuals(db, profile)


@router.post("/orders/{order_id}/cancel")
def cancel(order_id: str, profile: Profile = Depends(current_profile), db: Session = Depends(get_db, scope="function")) -> OrderOut:
    return orders.cancel(db, profile.user_id, order_id)


@router.get("/orders/{order_id}/events")
async def order_events(order_id: str, request: Request) -> StreamingResponse:
    """Server-sent events: one message each time the order's status changes."""

    def user() -> int:  # a short session of its own, so a long stream does not hold a database connection
        with session_scope() as db:
            return current_profile(request, db).user_id

    def snapshot(user_id: int) -> OrderOut:
        with session_scope() as db:
            return orders.track(db, user_id, order_id)

    user_id = await run_in_threadpool(user)
    first = await run_in_threadpool(snapshot, user_id)

    async def stream():
        order, last, idle = first, None, 0
        while True:
            if order.status != last:
                last, idle = order.status, 0
                yield f"data: {json.dumps(order.model_dump())}\n\n"
            if order.status in ("DELIVERED", "CANCELLED") or await request.is_disconnected():
                return
            idle += 1
            if idle % 15 == 0:
                yield ": keep-alive\n\n"
            await asyncio.sleep(1)
            order = await run_in_threadpool(snapshot, user_id)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
