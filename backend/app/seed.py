"""Load the dataset. Safe to run on every start: ids are kept and existing rows are left alone."""

import json
import re

from sqlalchemy import func, select

from .config import settings
from .db import Base, engine, session_scope
from .models import Dish, Restaurant
from .services import geo


def seed() -> None:
    restaurants = json.loads((settings.data_dir / "restaurants.json").read_text(encoding="utf-8"))
    geo.load_city_centres(restaurants)
    Base.metadata.create_all(engine)
    with session_scope() as db:
        if db.scalar(select(func.count()).select_from(Dish)):
            return
        dishes = json.loads((settings.data_dir / "dishes.json").read_text(encoding="utf-8"))
        for row in restaurants + dishes:  # names do reach the model, so allow only plain characters
            if not re.fullmatch(r"[\w &'().-]{1,60}", row["name"]):
                raise ValueError(f"Unsafe name in dataset: {row['id']}")
        for r in restaurants:
            r = dict(r)
            db.add(Restaurant(raw_description=r.pop("description"), **r))
        db.flush()
        db.add_all(Dish(**d) for d in dishes)
