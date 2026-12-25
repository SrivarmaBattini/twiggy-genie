import asyncio
import json

import httpx
import pytest

from backend import planner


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
    preview, _ = chat("Deliver to Flat 4, 12 MG Road")
    assert preview["confirmation_required"]["delivery_address"] == "Flat 4, 12 MG Road"
    assert preview["confirmation_required"]["total"] == 343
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
