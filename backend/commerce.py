import json
import os
import secrets
import time
from typing import Annotated, Literal

from pydantic import Field, StrictInt

from .auth import Profile
from .catalog import Allergy, City, Diet, Dish, Restaurant, Strict, dishes, eta, places
from .database import db

Count = Annotated[StrictInt, Field(ge=1, le=1000)]
MAX_SEARCH_RESULTS = 25


class Rules(Strict):
    diet: Diet = "nonveg"
    exclude_allergens: list[Allergy] = []
    max_total: StrictInt | None = Field(None, gt=0)
    max_eta_minutes: int | None = Field(None, gt=0)


class Search(Rules):
    city: City | None = None
    veg_type: Literal["veg", "egg", "nonveg"] | None = None
    query: str = ""
    query_scope: Literal["any", "dish", "restaurant"] = "any"
    any_queries: list[Annotated[str, Field(min_length=1)]] | None = Field(
        None, max_length=6
    )
    cuisine: str = ""
    restaurant_id: str = ""
    restaurant_name: str = ""
    max_price: int | None = None
    min_eta_minutes: int | None = Field(None, gt=0)
    min_rating: float = 0
    min_restaurant_rating: float = 0
    min_spice_level: int = 0
    max_spice_level: int = 5
    max_prep_minutes: int = 240
    quantity: Count = 1
    sort_by: Literal["price", "rating", "eta"] = "rating"
    replace_id: str = ""
    for_new_cart: bool = False
    limit: int = Field(8, ge=1, le=MAX_SEARCH_RESULTS)


class Menu(Search):
    restaurant_id: str
    limit: int = Field(MAX_SEARCH_RESULTS, ge=1, le=MAX_SEARCH_RESULTS)


class CartAddition(Strict):
    dish_id: str
    quantity: Count = 1


class Edit(Rules, CartAddition):
    dish_id: str = ""
    operation: Literal[
        "add", "update", "remove", "replace", "replace_cart", "clear_cart"
    ] = "add"
    replace_id: str = ""
    expected_version: int | None = Field(None, ge=0)
    additional_items: list[CartAddition] | None = Field(None, max_length=9)


class Place(Strict):
    confirmation_id: str
    approval_id: str | None = None


class Lookup(Strict):
    order_id: str


class Item(Dish):
    quantity: int
    eta_minutes: int
    restaurant: str


class Results(Strict):
    restaurants: list[Restaurant]
    dishes: list[Item]
    restaurant_name_matches: list[Restaurant] = []
    dish_name_match: bool = False


class Cart(Strict):
    items: list[Item]
    total: int
    eta_minutes: int
    version: int
    rules: Rules
    city: City


class Preview(Cart):
    delivery_address: str
    confirmation_id: str
    expires: float
    extra_approval: bool


class Order(Cart):
    order_id: str
    status: str
    cancellable: bool


class Challenge(Strict):
    approval_id: str
    total: int
    status: Literal["SECOND_APPROVAL_REQUIRED"] = "SECOND_APPROVAL_REQUIRED"


class Placement(Strict):
    order: Order | None = None
    challenge: Challenge | None = None


def tighten(a, b):
    diets = ["jain", "veg", "eggetarian", "nonveg"]

    def cap(x, y):
        return min(x, y) if x and y else x or y

    return Rules(
        diet=min(a.diet, b.diet, key=diets.index),
        exclude_allergens=sorted(set(a.exclude_allergens + b.exclude_allergens)),
        max_total=cap(a.max_total, b.max_total),
        max_eta_minutes=cap(a.max_eta_minutes, b.max_eta_minutes),
    )


def check(ok, message):
    if not ok:
        raise ValueError(message)


def item(d, n, p, rules):
    r = places[d.restaurant_id]
    check(r.city == p.city, "Outside delivery city")
    check(r.is_open, "Restaurant is closed")
    check(
        rules.diet == "nonveg"
        or (d.veg_type == "veg" and (rules.diet != "jain" or d.jain_friendly))
        or (rules.diet == "eggetarian" and d.veg_type == "egg"),
        "Diet conflict",
    )
    check(
        not set(d.allergens).intersection(rules.exclude_allergens), "Allergen conflict"
    )
    minutes = eta(r, p, d.prep_minutes)
    check(
        not rules.max_eta_minutes or minutes <= rules.max_eta_minutes,
        "Delivery deadline exceeded",
    )
    return Item(**d.model_dump(), quantity=n, restaurant=r.name, eta_minutes=minutes)


def summarize(cart, p, rules, v):
    check(
        all(k in dishes and 1 <= n <= 1000 for k, n in cart.items()),
        "Invalid dish or quantity",
    )
    items = [item(dishes[k], n, p, rules) for k, n in cart.items()]
    check(
        len({i.restaurant_id for i in items}) <= 1,
        "One restaurant per cart. Remove existing items first.",
    )
    total = sum(i.price * i.quantity for i in items)
    if rules.max_total is not None:
        check(
            total <= rules.max_total,
            f"Total ₹{total} exceeds ₹{rules.max_total}. Review your budget or quantity.",
        )
    return Cart(
        items=items,
        total=total,
        version=v,
        city=p.city,
        rules=rules,
        eta_minutes=max((i.eta_minutes for i in items), default=0),
    )


def search(q, cart, p, rules):
    rest = (
        {} if q.for_new_cart else {k: n for k, n in cart.items() if k != q.replace_id}
    )
    base = summarize(rest, p, rules, 0)
    query = q.query.casefold()
    alternatives = [term.casefold() for term in q.any_queries or []]
    hits = []
    matched_restaurants = {}
    dish_name_match = False
    for d in dishes.values():
        r = places[d.restaurant_id]
        if (
            r.city != p.city
            or q.veg_type is not None
            and d.veg_type != q.veg_type
            or q.city
            and q.city != r.city
            or q.restaurant_id
            and r.id != q.restaurant_id
        ):
            continue
        if (
            q.restaurant_name.lower() not in r.name.lower()
            or q.cuisine.lower() not in r.cuisine.lower()
        ):
            continue
        dish_text = f"{d.name} {d.id}".casefold()
        restaurant_text = f"{r.name} {r.id}".casefold()
        catalog_text = {
            "dish": dish_text,
            "restaurant": restaurant_text,
            "any": f"{restaurant_text} {dish_text} {r.cuisine.casefold()}",
        }[q.query_scope]
        if query not in catalog_text or (
            alternatives and not any(term in catalog_text for term in alternatives)
        ):
            continue
        if (
            q.max_price is not None
            and d.price > q.max_price
            or rules.max_total is not None
            and d.price * q.quantity + base.total > rules.max_total
        ):
            continue
        if (
            d.rating < q.min_rating
            or r.rating < q.min_restaurant_rating
            or d.prep_minutes > q.max_prep_minutes
            or not q.min_spice_level <= d.spice_level <= q.max_spice_level
        ):
            continue
        try:
            candidate = item(d, q.quantity, p, rules)
        except ValueError:
            continue
        if q.min_eta_minutes is None or candidate.eta_minutes >= q.min_eta_minutes:
            hits.append(candidate)
            if query and query in restaurant_text:
                matched_restaurants[r.id] = r
            if query and query in dish_text:
                dish_name_match = True
    hits.sort(
        key=lambda i: (
            {"price": i.price, "rating": -i.rating, "eta": i.eta_minutes}[q.sort_by],
            i.price,
            i.id,
        )
    )
    selected = hits[: q.limit]
    return Results(
        restaurants=[places[k] for k in dict.fromkeys(i.restaurant_id for i in hits)][
            : q.limit
        ],
        dishes=selected,
        restaurant_name_matches=list(matched_restaurants.values())[: q.limit],
        dish_name_match=dish_name_match,
    )


def status(row):
    elapsed = max(0, time.time() - row["created"])
    return (
        "CANCELLED"
        if row["cancelled"]
        else ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"][
            min(4, int(elapsed / float(os.getenv("STEP_SECONDS", "60"))))
        ]
    )


def as_order(row):
    s = status(row)
    return Order(
        **json.loads(row["snapshot"])["cart"],
        order_id=row["id"],
        status=s,
        cancellable=s in ["PLACED", "ACCEPTED", "PREPARING"],
    )


def history(uid):
    with db() as c:
        return [
            as_order(x)
            for x in c.execute(
                "select * from orders where uid=? order by created desc", (uid,)
            )
        ]


def execute(uid, name, q):
    with db(lock_user=uid) as c:
        user = c.execute("select * from users where id=?", (uid,)).fetchone()
        p = Profile.model_validate_json(user["profile"])
        cart = json.loads(user["cart"])
        v = user["version"]
        rules = tighten(
            Rules(
                diet=p.diet,
                max_total=p.budget if user["email"] is None else None,
                exclude_allergens=p.allergens,
            ),
            Rules.model_validate_json(user["rules"]),
        )
        if isinstance(q, Rules):
            rules = tighten(rules, q)
        if isinstance(q, Search):
            return search(q, cart, p, rules)

        def save(contents, limits):
            c.execute(
                "update users set cart=?,rules=?,version=version+1 where id=?",
                (json.dumps(contents), limits.model_dump_json(), uid),
            )
            c.execute("delete from previews where uid=?", (uid,))

        if isinstance(q, Edit):
            k = q.dish_id
            if q.additional_items:
                check(
                    q.operation in {"add", "replace_cart"}, "Invalid combined cart edit"
                )
                check(
                    q.expected_version is not None,
                    "Review the current cart before adding multiple dishes",
                )
            if q.operation == "clear_cart":
                check(
                    q.expected_version == v,
                    "Your cart changed. Check the latest cart before clearing it.",
                )
                if not cart:
                    return summarize(cart, p, rules, v)
                result = summarize({}, p, Rules(), v + 1)
                save({}, result.rules)
                return result
            check(k in dishes, "Invalid dish or quantity")
            if q.operation == "replace_cart" or q.expected_version is not None:
                check(
                    q.expected_version == v,
                    "Your cart changed. Add the new dish again to review the replacement."
                    if q.operation == "replace_cart"
                    else "Your cart changed. Review the current cart and try again.",
                )
            if q.operation == "replace_cart":
                cart = {}
            if q.operation == "replace":
                check(q.replace_id in cart, "Select a dish to replace")
                del cart[q.replace_id]
            if q.operation in ["update", "remove"]:
                check(k in cart, "Dish is not in cart")
            if q.operation == "remove":
                del cart[k]
            else:
                cart[k] = q.quantity + (
                    0 if q.operation == "update" else cart.get(k, 0)
                )
            for addition in q.additional_items or ():
                cart[addition.dish_id] = (
                    cart.get(addition.dish_id, 0) + addition.quantity
                )
            result = summarize(cart, p, rules, v + 1)
            save(cart, rules if cart else Rules())
            return result
        if isinstance(q, Lookup):

            def find():
                return c.execute(
                    "select * from orders where uid=? and id=?", (uid, q.order_id)
                ).fetchone()

            row = find()
            check(row, "Order unavailable")
            if name == "cancel_order":
                check(as_order(row).cancellable, "Cannot cancel this order")
                c.execute(
                    "update orders set cancelled=1 where id=? and uid=?",
                    (q.order_id, uid),
                )
            return as_order(find())
        result = summarize(cart, p, rules, v)
        if name == "view_cart":
            return result
        check(cart, "Cart is empty")
        check(
            p.address,
            "Add a delivery address to your profile before previewing or placing an order.",
        )
        snapshot = json.dumps(
            dict(cart=result.model_dump(), profile=p.model_dump()), sort_keys=True
        )
        now = time.time()
        if name == "preview_order":
            key = secrets.token_urlsafe()
            expires = now + int(os.getenv("CONFIRM_SECONDS", "300"))
            c.execute("delete from previews where uid=?", (uid,))
            c.execute(
                "insert into previews(id,uid,snapshot,created,expires) values(?,?,?,?,?)",
                (key, uid, snapshot, now, expires),
            )
            return Preview(
                **result.model_dump(),
                delivery_address=p.address,
                confirmation_id=key,
                expires=expires,
                extra_approval=result.total > 2000,
            )
        check(name == "place_order", "Unknown action")
        row = c.execute(
            "select * from previews where uid=? and id=?", (uid, q.confirmation_id)
        ).fetchone()
        check(
            row and row["expires"] > now and row["snapshot"] == snapshot,
            "Preview expired or changed. Preview again.",
        )
        if result.total > 2000:
            if not row["stage"]:
                code = secrets.token_urlsafe()
                c.execute(
                    "update previews set stage=1,challenge=? where id=?",
                    (code, q.confirmation_id),
                )
                return Placement(
                    challenge=Challenge(approval_id=code, total=result.total)
                )
            check(q.approval_id == row["challenge"], "Additional approval required")
        oid = secrets.token_hex(8)
        c.execute(
            "insert into orders(id,uid,snapshot,created) values(?,?,?,?)",
            (oid, uid, snapshot, now),
        )
        save({}, Rules())
        return Placement(
            order=as_order(
                c.execute("select * from orders where id=?", (oid,)).fetchone()
            )
        )
