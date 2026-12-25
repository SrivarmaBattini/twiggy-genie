import json
import math
import os
from pathlib import Path
from typing import Annotated, Literal

from dotenv import load_dotenv
from pydantic import BaseModel, BeforeValidator, Field, PositiveInt

root = Path(__file__).resolve().parents[1]
load_dotenv(root / "backend/.env")
centers = dict(
    Bengaluru=(12.9716, 77.5946),
    Mumbai=(19.076, 72.8777),
    Delhi=(28.6139, 77.209),
    Hyderabad=(17.385, 78.4867),
    Chennai=(13.0827, 80.2707),
    Pune=(18.5204, 73.8567),
)
City = Literal["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"]
Diet = Literal["veg", "nonveg", "jain", "eggetarian"]


def normalize(x):
    if not isinstance(x, str):
        return x
    x = x.lower().strip().replace(" ", "_").replace("-", "_")
    return {
        "peanuts": "peanut",
        "tree_nuts": "tree_nut",
        "eggs": "egg",
        "milk": "dairy",
    }.get(x, x)


Allergy = Annotated[
    Literal["peanut", "tree_nut", "dairy", "gluten", "soy", "shellfish", "egg"],
    BeforeValidator(normalize),
]


class Strict(BaseModel):
    model_config = {"extra": "forbid"}


class Rated(Strict):
    name: str = Field(min_length=1)
    rating: float = Field(ge=0, le=5)


class Restaurant(Rated):
    id: str = Field(pattern="^R[0-9]{3}$")
    city: City
    cuisine: str
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    is_open: bool
    open_hours: str
    price_band: int = Field(ge=1, le=4)


class Dish(Rated):
    id: str = Field(pattern="^D[0-9]{4}$")
    restaurant_id: str
    veg_type: Literal["veg", "egg", "nonveg"]
    jain_friendly: bool
    spice_level: int = Field(ge=0, le=5)
    allergens: list[Allergy]
    price: PositiveInt
    prep_minutes: PositiveInt


def load(name, model, count):
    rows = json.loads((root / "data" / f"{name}.json").read_text(encoding="utf8"))
    result = {}
    for row in rows:
        if model is Restaurant:
            row.pop("description")
        obj = model.model_validate(row, strict=True)
        result[obj.id] = obj
    if len(rows) != count or len(result) != count:
        raise ValueError(name)
    return result


places = load("restaurants", Restaurant, 120)
dishes = load("dishes", Dish, 3000)
menus = {k: [] for k in places}
for d in dishes.values():
    menus[d.restaurant_id].append(d)
if any(len(m) != 25 for m in menus.values()):
    raise ValueError("Incomplete menu")


def distance(a, b):
    x, y, u, v = map(math.radians, (*a, *b))
    return 12742 * math.asin(
        math.sqrt(
            math.sin((x - u) / 2) ** 2
            + math.cos(x) * math.cos(u) * math.sin((y - v) / 2) ** 2
        )
    )


def eta(r, p, prep):
    loc = centers[p.city] if p.lat is None else (p.lat, p.lng)
    return math.ceil(
        prep
        + 60
        * distance(loc, (r.lat, r.lng))
        / float(os.getenv("AVERAGE_DELIVERY_SPEED_KMPH", "20"))
    )
