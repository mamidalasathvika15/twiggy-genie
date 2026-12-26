import math

from ..config import settings
from ..errors import TwiggyError

CITY_ALIASES = {"bangalore": "Bengaluru", "new delhi": "Delhi", "bombay": "Mumbai", "madras": "Chennai"}
# Centre of each city's restaurants in the dataset. Used when the user gives no exact location.
CITY_CENTRES: dict[str, tuple[float, float]] = {}


def load_city_centres(restaurants: list[dict]) -> None:
    by_city: dict[str, list[dict]] = {}
    for r in restaurants:
        by_city.setdefault(r["city"], []).append(r)
    for city, rows in by_city.items():
        CITY_CENTRES[city] = (
            round(sum(r["lat"] for r in rows) / len(rows), 5),
            round(sum(r["lng"] for r in rows) / len(rows), 5),
        )


def normalize_city(value: str) -> str:
    key = " ".join(value.lower().split())
    if key in CITY_ALIASES:
        return CITY_ALIASES[key]
    for city in CITY_CENTRES:
        if city.lower() == key:
            return city
    raise TwiggyError("UNKNOWN_CITY", f"Twiggy delivers in: {', '.join(sorted(CITY_CENTRES))}.", 422)


def distance_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance (haversine)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (
        math.sin((p2 - p1) / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lng2 - lng1) / 2) ** 2
    )
    return 6371 * 2 * math.asin(math.sqrt(a))


def travel_minutes(km: float) -> int:
    return math.ceil(km * settings.road_factor / settings.rider_kmph * 60)
