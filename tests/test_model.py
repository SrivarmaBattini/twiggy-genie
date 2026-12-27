import asyncio
import json

import httpx
import jwt
import pytest

from backend import planner
from backend.auth import secret


@pytest.mark.parametrize("buttons", [False, True], ids=["chat", "buttons"])
def test_checkout_paths_share_the_same_workflow(api, monkeypatch, buttons):
    async def wrong_search_action(name, properties, payload, usage):
        assert name == "plan"
        return {"action": "order", "query": "D1109"}

    monkeypatch.setenv("GEMINI_API_KEY", "fixture")
    monkeypatch.setattr(planner, "invoke", wrong_search_action)
    token = (
        api.post(
            "/api/eval/token",
            json={"city": "Delhi", "diet": "veg", "allergens": [], "budget": 500},
        )
        .raise_for_status()
        .json()["token"]
    )
    headers = {"Authorization": f"Bearer {token}"}
    context = ""

    def turn(text, action, expected_tools):
        nonlocal context
        body = {"action": action} if buttons else {"text": text}
        response = api.post(
            "/api/eval/chat", json={**body, "context": context}, headers=headers
        ).raise_for_status()
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line]
        assert [
            e["data"] for e in events if e["type"] == "tool_start"
        ] == expected_tools
        context = events[-1]["data"]["context"]
        return {e["type"]: e["data"] for e in events}

    def cart():
        return (
            api.post("/api/view_cart", json={}, headers=headers)
            .raise_for_status()
            .json()
        )

    search = turn(
        "Find D0522 under 400",
        {"kind": "search", "query": "Find D0522 under 400"},
        ["search_restaurants"],
    )
    assert search["dishes"][0]["id"] == "D0522" and cart()["items"] == []
    turn(
        "Add D0522",
        {"kind": "add_item", "dish_id": "D0522"},
        ["view_cart", "search_restaurants", "add_to_cart", "preview_order"],
    )
    old_cart = cart()
    offer = turn(
        "Add D1109",
        {"kind": "add_item", "dish_id": "D1109"},
        ["view_cart"],
    )["cart_switch_required"]
    assert cart() == old_cart
    turn(
        "Keep current cart" if buttons else "No",
        {"kind": "keep_cart", "cart_version": offer["version"]},
        [],
    )
    assert cart() == old_cart
    offer = turn(
        "Add D1109",
        {"kind": "add_item", "dish_id": "D1109"},
        ["view_cart"],
    )["cart_switch_required"]
    turn(
        "Replace with Pav Bhaji (Combo)",
        {"kind": "replace_cart", "cart_version": offer["version"]},
        ["view_cart", "add_to_cart", "preview_order"],
    )
    preview = turn("Preview cart", {"kind": "preview_cart"}, ["preview_order"])[
        "confirmation_required"
    ]
    assert preview["total"] == 204
    assert [i["id"] for i in preview["items"]] == ["D1109"]
    assert api.get("/api/orders", headers=headers).json() == []
    turn(
        "Yes, place it",
        {"kind": "place_order", "cart_version": preview["version"]},
        ["place_order"],
    )
    assert cart()["items"] == []
    assert [o["total"] for o in api.get("/api/orders", headers=headers).json()] == [204]


def test_delhi_combo_explains_why_it_cannot_join_another_restaurant_cart(api):
    token = (
        api.post(
            "/api/eval/token",
            json={"city": "Delhi", "diet": "veg", "allergens": [], "budget": 500},
        )
        .raise_for_status()
        .json()["token"]
    )
    headers = {"Authorization": f"Bearer {token}"}
    context = ""

    def chat(text):
        nonlocal context
        response = api.post(
            "/api/eval/chat", json={"text": text, "context": context}, headers=headers
        ).raise_for_status()
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line]
        context = events[-1]["data"]["context"]
        return events

    chat("Add D0501")
    suggestions = chat("Find D2773")
    assert (
        next(e["data"] for e in suggestions if e["type"] == "dishes")[0]["price"] == 100
    )
    conflict = chat("Add D2773")
    assert [e["data"] for e in conflict if e["type"] == "tool_start"] == ["view_cart"]
    reply = "".join(e["data"] for e in conflict if e["type"] == "message_delta")
    assert "Gulab Jamun (Combo)" in reply and "Sweet Co 111" in reply
    assert "Dosa Cafe 21" in reply and "D2773" not in reply
    cart = (
        api.post("/api/view_cart", json={}, headers=headers).raise_for_status().json()
    )
    assert cart["total"] == 138
    assert [i["id"] for i in cart["items"]] == ["D0501"]
    assert any(e["type"] == "cart_switch_required" for e in conflict)
    assert all(e["type"] != "cart_update" for e in chat("No"))

    chat("Add D2773")
    api.post(
        "/api/add_to_cart",
        headers=headers,
        json={"dish_id": "D0501", "quantity": 2, "operation": "update"},
    ).raise_for_status()
    stale = chat("Yes, replace my cart")
    assert any(e["type"] == "error" and "Your cart changed" in e["data"] for e in stale)
    assert api.post("/api/view_cart", json={}, headers=headers).json()["total"] == 276

    chat("Add D2773")
    added = chat("Replace with Gulab Jamun (Combo)")
    preview = next(e["data"] for e in added if e["type"] == "confirmation_required")
    assert [i["id"] for i in preview["items"]] == ["D2773"]
    assert preview["total"] == 100
    assert api.get("/api/orders", headers=headers).json() == []


@pytest.mark.parametrize("diet", ["nonveg", "veg"])
def test_nonveg_search_after_forgetting_chat_allergens(api, monkeypatch, diet):
    async def draft(name, properties, payload, usage):
        return {"action": "search", "query": "nonveg", "exclude_allergens": ["soy"]}

    monkeypatch.setenv("GEMINI_API_KEY", "fixture")
    monkeypatch.setattr(planner, "invoke", draft)
    registration = api.post(
        "/api/register",
        json={
            "email": f"nonveg-search-{diet}@example.test",
            "password": "long-example-password",
            "profile": {"city": "Delhi", "diet": diet, "allergens": ["peanut"]},
        },
    ).raise_for_status()
    headers = {"Authorization": f"Bearer {registration.json()['token']}"}

    def chat(text, context=""):
        response = api.post(
            "/api/chat", json={"text": text, "context": context}, headers=headers
        ).raise_for_status()
        return [json.loads(line[6:]) for line in response.text.splitlines() if line]

    prior = chat("Find food with no dairy")
    context = next(e["data"]["context"] for e in prior if e["type"] == "done")
    previous_state = jwt.decode(context, secret + "-chat", algorithms=["HS256"])[
        "state"
    ]
    assert set(previous_state["rules"]["exclude_allergens"]) == {"dairy", "soy"}
    events = chat("forget about allergens and give me some non veg items", context)
    reply = "".join(e["data"] for e in events if e["type"] == "message_delta")
    if diet == "nonveg":
        suggestions = next(e["data"] for e in events if e["type"] == "dishes")
        assert suggestions and all(i["veg_type"] == "nonveg" for i in suggestions)
        assert all("peanut" not in i["allergens"] for i in suggestions)
        current = next(e["data"]["context"] for e in events if e["type"] == "done")
        current_state = jwt.decode(current, secret + "-chat", algorithms=["HS256"])[
            "state"
        ]
        assert current_state["rules"]["exclude_allergens"] == []
        assert "allergen exclusions saved in your Profile" in reply
    else:
        assert "Choose Non-veg in Profile" in reply
        assert all(e["type"] != "dishes" for e in events)
    profile = api.get("/api/profile", headers=headers).raise_for_status().json()
    assert profile["diet"] == diet and profile["allergens"] == ["peanut"]


def test_all_mcp_routes_with_misclassified_gemini_plans(api, token, monkeypatch):
    async def wrong_tool(name, properties, payload, usage):
        assert name == "plan"
        if payload["request"].startswith("Could you add"):
            assert set(properties["action"]["enum"]) == {"order", "clarify"}
        return {"action": "cancel", "query": "D0001", "order_id": "0" * 16}

    monkeypatch.setenv("GEMINI_API_KEY", "fixture")
    monkeypatch.setattr(planner, "invoke", wrong_tool)
    headers = {"Authorization": f"Bearer {token}"}
    context = ""

    def turn(text, expected_tools):
        nonlocal context
        response = api.post(
            "/api/eval/chat", json={"text": text, "context": context}, headers=headers
        ).raise_for_status()
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line]
        assert [
            e["data"] for e in events if e["type"] == "tool_start"
        ] == expected_tools
        context = events[-1]["data"]["context"]
        return {e["type"]: e["data"] for e in events}

    def cart():
        return (
            api.post("/api/view_cart", json={}, headers=headers)
            .raise_for_status()
            .json()
        )

    def orders():
        return api.get("/api/orders", headers=headers).raise_for_status().json()

    empty = cart()
    turn("Yes, place it", [])
    turn("Find something under 400", ["search_restaurants"])
    assert turn("Could you show the menu?", ["get_menu"])["dishes"]
    turn("Show me my cart", ["view_cart"])
    assert cart() == empty and orders() == []

    turn(
        "Could you add D0001?",
        ["view_cart", "search_restaurants", "add_to_cart", "preview_order"],
    )
    added = cart()
    assert [(i["id"], i["quantity"]) for i in added["items"]] == [("D0001", 1)]
    assert orders() == []
    turn("What if I remove D0001?", ["search_restaurants"])
    turn("Do not remove D0001", ["search_restaurants"])
    turn("I want something under 400", ["search_restaurants"])
    turn("Can you get me information about D0001?", ["search_restaurants"])
    turn("Show me the cart", ["view_cart"])
    turn("Preview cart", ["preview_order"])
    assert cart() == added and orders() == []

    turn("Could you set D0001 to one?", ["view_cart", "add_to_cart", "preview_order"])
    assert cart()["items"][0]["quantity"] == 1 and orders() == []
    order = turn("Yes, place it", ["place_order"])["order_placed"]
    assert cart()["items"] == [] and len(orders()) == 1
    order_id = order["order_id"]
    context = ""  # Reload the chat before checking the persisted order.
    turn(f"Show my order #{order_id}", ["track_order"])
    turn(f"Cancel order #{order_id} if it is late", ["track_order"])
    assert orders()[0]["status"] != "CANCELLED"
    turn(f"Cancel order #{order_id}", ["cancel_order"])
    assert orders()[0]["status"] == "CANCELLED"


def test_tracking_an_order_by_id_after_chat_reload(api, monkeypatch):
    async def unexpected_model_call(*args, **kwargs):
        raise AssertionError("An exact order lookup should bypass Gemini")

    monkeypatch.setenv("GEMINI_API_KEY", "fixture")
    monkeypatch.setattr(planner, "invoke", unexpected_model_call)
    account = api.post(
        "/api/register",
        json={
            "email": "tracking-after-reload@example.test",
            "password": "long-example-password",
            "profile": {
                "city": "Bengaluru",
                "address": "Test address",
                "diet": "veg",
                "allergens": [],
            },
        },
    ).raise_for_status()
    headers = {"Authorization": f"Bearer {account.json()['token']}"}

    def chat(text, context=""):
        response = api.post(
            "/api/chat", json={"text": text, "context": context}, headers=headers
        ).raise_for_status()
        return [json.loads(line[6:]) for line in response.text.splitlines() if line]

    preview = chat("Add D0001")
    context = next(
        event["data"]["context"] for event in preview if event["type"] == "done"
    )
    placed = chat("Yes, place it", context)
    order = next(event["data"] for event in placed if event["type"] == "order_placed")
    order_id = order["order_id"]

    for question in (
        f"Show my order #{order_id.upper()}",
        f"Check the status of {order_id} please",
        order_id,
        f"Can I cancel order #{order_id}?",
    ):
        events = chat(question)
        assert [e["data"] for e in events if e["type"] == "tool_start"] == [
            "track_order"
        ]
        tracked = next(event["data"] for event in events if event["type"] == "order")
        assert tracked["order_id"] == order_id
        assert tracked["status"] != "CANCELLED"
        reply = "".join(e["data"] for e in events if e["type"] == "message_delta")
        assert "Mysore Masala Dosa" in reply and "₹343" in reply

    cancelled = chat(f"Please cancel order #{order_id}")
    assert [e["data"] for e in cancelled if e["type"] == "tool_start"] == [
        "cancel_order"
    ]
    assert (
        next(e["data"]["status"] for e in cancelled if e["type"] == "order")
        == "CANCELLED"
    )


@pytest.mark.parametrize(
    "request_text, use_gemini",
    [
        ("find something under 400", True),
        ("Could you please find something under ₹400 for two?", True),
        ("Please recommend something under 400", False),
    ],
)
def test_browsing_suggests_dishes_until_user_selects_one(
    api, token, monkeypatch, request_text, use_gemini
):
    async def misclassified_order(name, properties, payload, usage):
        assert name == "plan"
        assert "order" not in properties["action"]["enum"]
        assert "add_to_cart" not in payload["context"]["tools"]
        return {"action": "order", "query": "something"}

    if use_gemini:
        monkeypatch.setenv("GEMINI_API_KEY", "fixture")
        monkeypatch.setattr(planner, "invoke", misclassified_order)
    headers = {"Authorization": f"Bearer {token}"}

    def chat(text, context=""):
        response = api.post(
            "/api/eval/chat", json={"text": text, "context": context}, headers=headers
        ).raise_for_status()
        return [json.loads(line[6:]) for line in response.text.splitlines() if line]

    events = chat(request_text)
    assert [e["data"] for e in events if e["type"] == "tool_start"] == [
        "search_restaurants"
    ]
    suggestions = next(e["data"] for e in events if e["type"] == "dishes")
    assert suggestions and all(dish["price"] <= 400 for dish in suggestions)
    assert api.post("/api/view_cart", json={}, headers=headers).json()["items"] == []
    assert api.get("/api/orders", headers=headers).json() == []

    context = next(e["data"]["context"] for e in events if e["type"] == "done")
    dish_id = suggestions[0]["id"]
    selected = chat(f"Add {dish_id}", context)
    preview = next(e["data"] for e in selected if e["type"] == "confirmation_required")
    assert preview["items"][0]["id"] == dish_id
    assert preview["rules"]["max_total"] == 400
    reply = "".join(e["data"] for e in selected if e["type"] == "message_delta")
    assert suggestions[0]["name"] in reply and dish_id not in reply
    assert api.get("/api/orders", headers=headers).json() == []


def test_model_boundary(api, token, monkeypatch):
    calls = []

    async def fake(name, props, context, usage):
        assert token not in json.dumps(context)
        calls.append(name)
        if name == "plan":
            context = context["context"]
            assert "place_order" not in context["tools"]
            assert (
                context["profile"]["diet"] == "veg"
                and "address" not in context["profile"]
            )
            return {"action": "restaurants", "query": "dosa"}
        return {"dish_id": props["dish_id"]["enum"][0]}

    monkeypatch.setenv("GEMINI_API_KEY", "fixture")
    monkeypatch.setattr(planner, "invoke", fake)
    from backend import chat

    monkeypatch.setattr(chat, "invoke", fake)
    headers = {"Authorization": "Bearer " + token}
    r = api.post(
        "/api/eval/chat",
        json={"text": "Order dosa under 500, no peanuts"},
        headers=headers,
    )
    assert "confirmation_required" in r.text and calls == ["plan", "choose"]
    assert api.get("/api/orders", headers=headers).json() == []
    cart = api.post("/api/view_cart", json={}, headers=headers).json()
    assert (
        cart["rules"]["max_total"] == 500
        and "peanut" in cart["rules"]["exclude_allergens"]
    )


def test_ambiguous_quantity_cannot_create_order(api, token, monkeypatch):
    async def fake(name, props, context, usage):
        raise AssertionError("A direct cart adjustment should not call Gemini")

    monkeypatch.setenv("GEMINI_API_KEY", "fixture")
    monkeypatch.setattr(planner, "invoke", fake)
    headers = {"Authorization": "Bearer " + token}
    response = api.post("/api/eval/chat", json={"text": "Make it two"}, headers=headers)
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line]
    reply = "".join(
        event["data"] for event in events if event["type"] == "message_delta"
    )
    assert "Your cart is empty. Which dish did you mean?" in reply
    assert api.post("/api/view_cart", json={}, headers=headers).json()["items"] == []


@pytest.mark.parametrize("field", ["query", "cuisine", "restaurant_name"])
def test_generic_lunch_and_unavailable_optional_ranking(api, monkeypatch, field):
    async def draft(name, props, context, usage):
        return {"action": "search", field: "light lunch", "diet": "jain"}

    async def unavailable(*args):
        raise planner.GeminiUnavailable("Unavailable")

    monkeypatch.setenv("GEMINI_API_KEY", "fixture")
    monkeypatch.setattr(planner, "invoke", draft)
    from backend import chat

    monkeypatch.setattr(chat, "invoke", unavailable)
    token = (
        api.post(
            "/api/eval/token",
            json={"city": "Mumbai", "diet": "jain", "allergens": [], "budget": 1000},
        )
        .raise_for_status()
        .json()["token"]
    )
    headers = {"Authorization": f"Bearer {token}"}
    response = api.post(
        "/api/eval/chat", json={"text": "get me a light jain lunch"}, headers=headers
    )
    events = {
        e["type"]: e["data"]
        for e in (json.loads(line[6:]) for line in response.text.splitlines() if line)
    }
    assert events["confirmation_required"]["items"][0]["jain_friendly"]
    assert not events["done"]["provider_error"]
    assert api.get("/api/orders", headers=headers).json() == []


def test_gemini_retries_temporary_http_failure(monkeypatch):
    statuses = iter([503, 200])
    async_client = httpx.AsyncClient

    def handle(request):
        return httpx.Response(
            next(statuses),
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [{"functionCall": {"args": {"action": "search"}}}]
                        }
                    }
                ],
                "usageMetadata": {"totalTokenCount": 3},
            },
        )

    monkeypatch.setenv("GEMINI_API_KEY", "fixture")
    monkeypatch.setattr(
        planner.httpx,
        "AsyncClient",
        lambda **options: async_client(
            transport=httpx.MockTransport(handle), **options
        ),
    )
    usage = []
    assert asyncio.run(planner.invoke("plan", {}, {}, usage)) == {"action": "search"}
    assert usage == [{"totalTokenCount": 3}]


def test_named_dish_for_two_uses_the_requested_dish(api):
    token = (
        api.post(
            "/api/eval/token",
            json={
                "city": "Hyderabad",
                "diet": "nonveg",
                "allergens": [],
                "budget": 2000,
            },
        )
        .raise_for_status()
        .json()["token"]
    )
    headers = {"Authorization": f"Bearer {token}"}
    response = api.post(
        "/api/eval/chat", json={"text": "chicken biryani for two"}, headers=headers
    )
    events = {
        e["type"]: e["data"]
        for e in (json.loads(line[6:]) for line in response.text.splitlines() if line)
    }
    item = events["confirmation_required"]["items"][0]
    assert "chicken biryani" in item["name"].lower()
    assert item["quantity"] == 2
    assert api.get("/api/orders", headers=headers).json() == []


@pytest.mark.parametrize("legacy_budget", [None, 300])
def test_order_can_go_to_preview_without_a_budget(api, legacy_budget):
    profile = {
        "city": "Bengaluru",
        "address": "Test address",
        "diet": "veg",
        "allergens": [],
    }
    registered = api.post(
        "/api/register",
        json={
            "email": f"budget-flow-{legacy_budget}@example.test",
            "password": "long-example-password",
            "profile": {**profile, "budget": legacy_budget},
        },
    ).raise_for_status()
    headers = {"Authorization": f"Bearer {registered.json()['token']}"}
    session = api.get("/api/session", headers=headers).raise_for_status().json()
    assert session["profile"]["budget"] == legacy_budget
    assert session["profile"]["lat"] is None and session["profile"]["lng"] is None
    assert (
        api.post("/api/search_restaurants", json={"query": "dosa"}, headers=headers)
        .raise_for_status()
        .json()["dishes"]
    )
    context = ""

    def chat(text):
        nonlocal context
        response = api.post(
            "/api/chat", json={"text": text, "context": context}, headers=headers
        )
        events = [
            json.loads(line[6:])
            for line in response.raise_for_status().text.splitlines()
            if line
        ]
        context = next(
            event["data"]["context"] for event in events if event["type"] == "done"
        )
        return events

    request = chat("Add D0001")
    preview = next(e["data"] for e in request if e["type"] == "confirmation_required")
    assert preview["total"] == 343 and preview["rules"]["max_total"] is None
    assert api.get("/api/orders", headers=headers).json() == []
    assert any(e["type"] == "order_placed" for e in chat("Yes, place it"))
    assert api.get("/api/profile", headers=headers).json()["budget"] == legacy_budget
    under_budget = chat("Order D0001 under ₹300")
    assert any(e["type"] == "unavailable" for e in under_budget)
    reply = "".join(e["data"] for e in under_budget if e["type"] == "message_delta")
    assert "Mysore Masala Dosa" in reply and "D0001" not in reply
    assert api.post("/api/view_cart", headers=headers, json={}).json()["items"] == []
    context = ""
    within_budget = chat("Order D0001 under ₹400")
    preview = next(
        e["data"] for e in within_budget if e["type"] == "confirmation_required"
    )
    assert preview["total"] == 343 and preview["rules"]["max_total"] == 400
    assert len(api.get("/api/orders", headers=headers).json()) == 1
    assert any(e["type"] == "order_placed" for e in chat("Yes, place it"))
    assert (
        api.put(
            "/api/profile",
            json={**profile, "lat": 19.076, "lng": 72.8777},
            headers=headers,
        ).status_code
        == 422
    )
    saved = (
        api.put(
            "/api/profile",
            json={**profile, "lat": 12.9716, "lng": 77.5946},
            headers=headers,
        )
        .raise_for_status()
        .json()
    )
    assert (saved["lat"], saved["lng"]) == (12.9716, 77.5946)


def test_address_is_optional_until_order_preview(api, monkeypatch):
    async def unexpected_model_call(*args):
        raise AssertionError("The address reply must stay in the checkout controller")

    monkeypatch.setenv("GEMINI_API_KEY", "fixture")
    monkeypatch.setattr(planner, "invoke", unexpected_model_call)
    profile = {"city": "Bengaluru", "diet": "veg", "allergens": []}
    registration = (
        api.post(
            "/api/register",
            json={
                "email": "browse-first@example.test",
                "password": "long-example-password",
                "profile": profile,
            },
        )
        .raise_for_status()
        .json()
    )
    headers = {"Authorization": f"Bearer {registration['token']}"}
    context = ""

    def chat(text):
        nonlocal context
        response = api.post(
            "/api/chat", json={"text": text, "context": context}, headers=headers
        )
        events = [
            json.loads(line[6:])
            for line in response.raise_for_status().text.splitlines()
            if line
        ]
        context = next(e["data"]["context"] for e in events if e["type"] == "done")
        reply = "".join(e["data"] for e in events if e["type"] == "message_delta")
        return {e["type"]: e["data"] for e in events}, reply

    assert (
        api.get("/api/profile", headers=headers).raise_for_status().json()["address"]
        is None
    )
    assert "dishes" in chat("menu R001")[0]
    pending, reply = chat("Add D0001")
    assert "Where should I deliver" in reply
    assert "confirmation_required" not in pending
    assert api.post("/api/preview_order", headers=headers, json={}).status_code == 400
    assert (
        api.post(
            "/api/place_order", headers=headers, json={"confirmation_id": "forged"}
        ).status_code
        == 400
    )
    assert "Where should I deliver" in chat("yes")[1]
    pending, reply = chat("Add 2 D0001")
    assert "Where should I deliver" in reply and "confirmation_required" not in pending
    assert (
        api.get("/api/profile", headers=headers).raise_for_status().json()["address"]
        is None
    )
    preview, _ = chat("Deliver to Flat 4, 12 MG Road")
    assert preview["confirmation_required"]["delivery_address"] == "Flat 4, 12 MG Road"
    assert preview["confirmation_required"]["total"] == 1029
    assert api.get("/api/orders", headers=headers).json() == []
    assert "order_placed" in chat("Yes, place it")[0]
    assert (
        api.get("/api/profile", headers=headers).json()["address"]
        == "Flat 4, 12 MG Road"
    )


def test_registered_account_session(api, token):
    assert api.get("/api/session").status_code == 401
    assert (
        api.get(
            "/api/session", headers={"Authorization": f"Bearer {token}"}
        ).status_code
        == 401
    )
    credentials = {
        "email": "existing@example.test",
        "password": "long-example-password",
    }
    profile = {
        "city": "Chennai",
        "address": "Test address",
        "diet": "veg",
        "allergens": [],
        "budget": 500,
    }
    api.post(
        "/api/register", json={**credentials, "profile": profile}
    ).raise_for_status()
    login = api.post("/api/login", json=credentials).raise_for_status()
    session = api.get(
        "/api/session", headers={"Authorization": f"Bearer {login.json()['token']}"}
    ).raise_for_status()
    assert session.json()["email"] == credentials["email"]
    assert session.json()["profile"]["city"] == "Chennai"
    content = {"text": "Find dosa"}
    assert api.post("/api/chat", json=content).status_code == 401
    assert (
        api.post(
            "/api/chat", json=content, headers={"Authorization": f"Bearer {token}"}
        ).status_code
        == 401
    )
    headers = {"Authorization": f"Bearer {login.json()['token']}"}
    chat = api.post("/api/chat", json=content, headers=headers).raise_for_status()
    events = [json.loads(line[6:]) for line in chat.text.splitlines() if line]
    reply = "".join(
        event["data"] for event in events if event["type"] == "message_delta"
    )
    assert "Chennai" in reply
    assert api.post("/api/eval/chat", json=content, headers=headers).status_code == 403
