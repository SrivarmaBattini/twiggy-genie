import time
from concurrent.futures import ThreadPoolExecutor

import jwt
import pytest

from backend.auth import Evaluation, db, evaluation, identify, profile, secret, update
from backend.catalog import dishes, distance, places
from backend.commerce import (
    Edit,
    Lookup,
    Place,
    Search,
    Strict,
    execute,
    history,
    status,
)


def make(diet="veg", city="Bengaluru", allergens=[], budget=5000):
    return identify(
        evaluation(
            Evaluation(city=city, diet=diet, allergens=allergens, budget=budget)
        )["token"]
    )


def add(u, **kw):
    return execute(u, "add_to_cart", Edit(dish_id="D0001", **kw))


def preview(u):
    return execute(u, "preview_order", Strict()).confirmation_id


def place(u, k, **kw):
    return execute(u, "place_order", Place(confirmation_id=k, **kw))


def test_login(api, token):
    p = dict(
        city="Bengaluru",
        address="Near park",
        diet="veg",
        allergens=["tree nuts"],
        budget=500,
    )
    credentials = dict(email="test@example.com", password="longpassphrase")
    assert api.post("/api/register", json=dict(profile=p, **credentials)).is_success
    t = api.post("/api/login", json=credentials).json()["token"]
    assert profile(identify(t)).allergens == ["tree_nut"]
    assert identify(t) != identify(token)
    for bad in [
        "junk",
        jwt.encode(
            {"sub": identify(t), "exp": time.time() - 1}, secret, algorithm="HS256"
        ),
    ]:
        assert (
            api.get(
                "/api/profile", headers={"Authorization": "Bearer " + bad}
            ).status_code
            == 401
        )
    for k, v in [
        ("budget", 0),
        ("allergens", ["unknown"]),
        ("city", "Goa"),
        ("diet", "any"),
    ]:
        assert (
            api.post(
                "/api/eval/token", json={**{x: p[x] for x in p if x != "address"}, k: v}
            ).status_code
            == 422
        )


@pytest.mark.parametrize(
    "allergen", ["peanut", "tree_nut", "gluten", "egg", "dairy", "soy", "shellfish"]
)
def test_allergies(api, allergen):
    d = next(
        d
        for d in dishes.values()
        if allergen in d.allergens and places[d.restaurant_id].is_open
    )
    u = make("nonveg", places[d.restaurant_id].city, [allergen])
    with pytest.raises(ValueError, match="Allergen"):
        execute(u, "add_to_cart", Edit(dish_id=d.id, diet="nonveg"))


@pytest.mark.parametrize("diet", ["veg", "eggetarian", "jain"])
def test_diets(api, diet):
    d = next(
        d
        for d in dishes.values()
        if d.restaurant_id == "R001"
        and d.veg_type == ("veg" if diet == "jain" else "nonveg")
        and not d.jain_friendly
    )
    with pytest.raises(ValueError, match="Diet"):
        execute(make(diet), "add_to_cart", Edit(dish_id=d.id))


def test_filters(api):
    u = make()

    def find(**kw):
        return execute(u, "search_restaurants", Search(query="D0001", **kw))

    assert distance((0, 0), (0, 0)) == 0
    minutes = find().dishes[0].eta_minutes
    assert minutes > 10 and find(max_eta_minutes=minutes).dishes
    assert "description" not in find().model_dump_json()
    for f in [
        dict(min_rating=4.2),
        dict(min_restaurant_rating=4.8),
        dict(max_spice_level=3),
        dict(max_prep_minutes=9),
        dict(max_eta_minutes=minutes - 1),
        dict(city="Delhi"),
        dict(cuisine="Chinese"),
        dict(max_price=342),
        dict(quantity=2, max_total=685),
    ]:
        assert not find(**f).dishes


def test_closed(api):
    d = next(d for d in dishes.values() if not places[d.restaurant_id].is_open)
    with pytest.raises(ValueError, match="closed"):
        execute(
            make("nonveg", places[d.restaurant_id].city),
            "add_to_cart",
            Edit(dish_id=d.id),
        )


def test_budget(api):
    u = make()
    add(u, max_total=500)
    with pytest.raises(ValueError, match="exceeds"):
        add(u, max_total=1000)
    assert add(u, operation="remove").total == 0
    with pytest.raises(ValueError):
        add(u, quantity=0)
    with pytest.raises(ValueError):
        add(make(budget=500), quantity=2)


def test_confirmation(api, token):
    u, v = identify(token), make()
    add(u)
    add(v)
    k = preview(u)
    with pytest.raises(ValueError):
        place(v, k)
    with pytest.raises(ValueError):
        place(u, "forged")
    assert (
        api.post(
            "/api/place_order", json={}, headers={"Authorization": "Bearer " + token}
        ).status_code
        == 422
    )
    add(u, operation="update", quantity=2)
    with pytest.raises(ValueError):
        place(u, k)
    k = preview(u)
    with db() as c:
        c.execute("update previews set expires=0 where id=?", (k,))
    with pytest.raises(ValueError):
        place(u, k)
    k = preview(u)
    update(profile(u).model_copy(update={"budget": 900}), u)
    add(u, quantity=2)
    with pytest.raises(ValueError):
        place(u, k)
    k = preview(u)

    def attempt(_):
        try:
            return place(u, k).order
        except ValueError:
            return None

    with ThreadPoolExecutor(2) as pool:
        assert sum(bool(x) for x in pool.map(attempt, range(2))) == 1
    assert len(history(u)) == 1
    add(u)
    with pytest.raises(ValueError):
        place(u, k)
    for action in ["track_order", "cancel_order"]:
        with pytest.raises(ValueError):
            execute(v, action, Lookup(order_id=history(u)[0].order_id))


def test_large(api):
    u = make()
    add(u, quantity=6)
    k = preview(u)
    challenge = place(u, k).challenge
    assert challenge.total == 2058 and not history(u)
    with pytest.raises(ValueError):
        place(u, k)
    assert place(u, k, approval_id=challenge.approval_id).order.total == 2058


def test_simulator(monkeypatch):
    monkeypatch.setenv("STEP_SECONDS", "10")
    for i, s in enumerate(
        ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
    ):
        assert status(dict(cancelled=False, created=time.time() - 10 * i)) == s
    assert status(dict(cancelled=True, created=0)) == "CANCELLED"
