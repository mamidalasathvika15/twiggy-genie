"""Typed results shared by the REST API and the MCP tools, so both always agree."""

from pydantic import BaseModel, Field


class DishOut(BaseModel):
    dish_id: str
    name: str
    price: int = Field(description="Price in rupees")
    veg_type: str = Field(description="veg, egg or nonveg")
    jain_friendly: bool
    spice_level: int = Field(description="0 (none) to 5 (very hot)")
    allergens: list[str]
    rating: float
    eta_minutes: int = Field(description="Preparation time plus travel time to the user's address")
    allowed: bool = Field(description="False when the user's diet or allergens rule this dish out")
    blocked_because: list[str] = []


class RestaurantOut(BaseModel):
    restaurant_id: str
    name: str
    city: str
    cuisine: str
    description: str
    rating: float
    price_band: int
    is_open: bool
    open_hours: str
    distance_km: float


class RestaurantMatch(RestaurantOut):
    dishes: list[DishOut] = Field(description="Best matching dishes that are safe for this user")


class WithheldDish(BaseModel):
    name: str
    reason: str
    cuisine: str = Field(description="Try this cuisine for a safe alternative")


class SearchResult(BaseModel):
    restaurants: list[RestaurantMatch]
    total_restaurants: int
    withheld: list[WithheldDish] = Field(
        default=[], description="Dishes that matched the query but are unsafe for this user"
    )
    alternatives: list[RestaurantMatch] = Field(
        default=[],
        description="Only when the dish asked for is not sold in this city: the closest dishes that meet the same filters",
    )
    note: str = ""


class MenuResult(BaseModel):
    restaurant: RestaurantOut
    dishes: list[DishOut]


class CartLine(BaseModel):
    dish_id: str
    name: str
    quantity: int
    unit_price: int
    line_total: int
    veg_type: str
    spice_level: int
    allergens: list[str]


class CartOut(BaseModel):
    restaurant_id: str | None = None
    restaurant_name: str | None = None
    items: list[CartLine] = []
    total: int = Field(default=0, description="Total in rupees")
    eta_minutes: int | None = None
    warnings: list[str] = []


class PreviewOut(BaseModel):
    confirmation_id: str = Field(description="Pass this to place_order after the user says yes")
    expires_at: str
    cart: CartOut
    total: int
    eta_minutes: int
    delivery_address: str
    requires_second_confirmation: bool = Field(
        description="True when the total is above ₹2,000 or the user's budget; place_order will ask again"
    )
    second_confirmation_reasons: list[str] = []
    next_step: str


class OrderEventOut(BaseModel):
    status: str
    at: str


class OrderOut(BaseModel):
    order_id: str
    status: str = Field(
        description="PLACED, ACCEPTED, PREPARING, OUT_FOR_DELIVERY, DELIVERED or CANCELLED"
    )
    restaurant_id: str
    restaurant_name: str
    items: list[CartLine]
    total: int
    eta_minutes: int
    delivery_address: str
    placed_at: str
    can_cancel: bool
    timeline: list[OrderEventOut]


class UsualDish(BaseModel):
    dish_id: str
    name: str
    price: int
    restaurant_id: str
    restaurant_name: str
    restaurant_is_open: bool
    times_ordered: int
    usual_quantity: int


class UsualsOut(BaseModel):
    usuals: list[UsualDish]
