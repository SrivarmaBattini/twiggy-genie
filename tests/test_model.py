import asyncio
import json

import httpx
import jwt
import pytest

from backend import planner, replies
from backend.auth import secret


def test_cart_add_and_remove_resolve_kung_pao_variants(api, monkeypatch):
    async def wrong_plan(*args):
        return {"action": "order", "query": "D0069", "quantity": 1}

    monkeypatch.setenv("GEMINI_API_KEY", "fixture")
    monkeypatch.setattr(planner, "invoke", wrong_plan)
    token = (
        api.post(
            "/api/eval/token",
            json={"city": "Delhi", "diet": "nonveg", "allergens": [], "budget": 3000},
        )
        .raise_for_status()
        .json()["token"]
    )
    headers = {"Authorization": f"Bearer {token}"}
    context = ""

    def chat(text):
        nonlocal context
        response = api.post(
            "/api/eval/chat", headers=headers, json={"text": text, "context": context}
        ).raise_for_status()
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line]
        assert all(event["type"] != "error" for event in events)
        context = events[-1]["data"]["context"]
        return {event["type"]: event["data"] for event in events}, "".join(
            event["data"] for event in events if event["type"] == "message_delta"
        )

    def cart():
        return {
            item["id"]: item["quantity"]
            for item in api.post("/api/view_cart", headers=headers, json={})
            .raise_for_status()
            .json()["items"]
        }

    choice, reply = chat("Add Kung Pao Chicken")
    assert "Which Kung Pao Chicken option" in reply
    assert {item["name"] for item in choice["dishes"]} >= {
        "Kung Pao Chicken",
        "Kung Pao Chicken (Special)",
    }
    assert cart() == {}
    chat("Add 2 Kung Pao Chicken from Royal Point 3")
    assert cart() == {"D0052": 2}
    chat("Add Kung Pao Chicken special")
    chat("Add Kung Pao Chicken (Large)")
    assert cart() == {"D0052": 2, "D0069": 1, "D0064": 1}

    chat("Remove one Kung Pao Chicken from my cart")
    assert cart() == {"D0052": 1, "D0069": 1, "D0064": 1}
    chat("Remove Kung Pao Chicken Special")
    assert cart() == {"D0052": 1, "D0064": 1}
    chat("Remove Kung Pao Chicken (Special)")
    assert cart() == {"D0052": 1, "D0064": 1}
    chat("Remove Kung Pao Chicken")
    assert cart() == {"D0064": 1}
    chat("Remove Kung Pao Chicken")
    assert cart() == {}


@pytest.mark.parametrize("use_model", [False, True], ids=["local", "gemini"])
def test_chaat_dishes_rated_strictly_above_four(api, monkeypatch, use_model):
    if use_model:

        async def draft(name, properties, payload, usage):
            return {"action": "search", "query": "chaat dish", "min_rating": 4}

        monkeypatch.setenv("GEMINI_API_KEY", "fixture")
        monkeypatch.setattr(planner, "invoke", draft)
    token = (
        api.post(
            "/api/eval/token",
            json={"city": "Delhi", "diet": "veg", "allergens": [], "budget": 1000},
        )
        .raise_for_status()
        .json()["token"]
    )
    headers = {"Authorization": f"Bearer {token}"}
    result = api.post(
        "/api/eval/chat",
        headers=headers,
        json={"text": "Find chaat dishes rated more than 4"},
    ).raise_for_status()
    events = [json.loads(line[6:]) for line in result.text.splitlines() if line]
    dishes = next(e["data"] for e in events if e["type"] == "dishes")
    assert dishes and all(dish["rating"] > 4 for dish in dishes)
    assert any("pani puri" in dish["name"].lower() for dish in dishes)
    assert all(
        any(name in dish["name"].lower() for name in planner.CHAAT_QUERIES)
        for dish in dishes
    )
    assert (
        api.post("/api/view_cart", json={}, headers=headers)
        .raise_for_status()
        .json()["items"]
        == []
    )


@pytest.mark.parametrize(
    ("message", "action", "dish_type", "rendered", "accepted"),
    [
        (
            "Show restaurants near me",
            "restaurants",
            None,
            "Here are restaurants in Delhi.",
            True,
        ),
        (
            "Show restaurants near me",
            "restaurants",
            None,
            "Here are non-veg restaurants in Delhi.",
            False,
        ),
        (
            "Find Chilli Paneer",
            "search",
            None,
            "Chilli Paneer matches your non-vegetarian filter.",
            False,
        ),
        (
            "Find non-veg dishes",
            "search",
            "non-vegetarian",
            "Here are non-vegetarian dishes in Delhi.",
            True,
        ),
    ],
)
def test_gemini_distinguishes_dish_type_from_profile_diet(
    api, monkeypatch, message, action, dish_type, rendered, accepted
):
    async def plan_diet(*args):
        return {
            "action": action,
            "query": "chilli paneer" if message == "Find Chilli Paneer" else "",
        }

    async def render(body, usage, *, optional):
        payload = json.loads(body["contents"][0]["parts"][0]["text"])
        assert payload["filters"]["dietary_restriction"] is None
        assert payload["filters"]["dish_type"] == dish_type
        if message == "Find Chilli Paneer":
            assert all(
                item["dish_type"] == "vegetarian" for item in payload["examples"]
            )
        if dish_type:
            assert all(item["dish_type"] == dish_type for item in payload["examples"])
        return {
            "candidates": [
                {"finishReason": "STOP", "content": {"parts": [{"text": rendered}]}}
            ]
        }

    monkeypatch.setenv("GEMINI_API_KEY", "fixture")
    monkeypatch.setenv("GENIE_REPLY_MODE", "gemini")
    monkeypatch.setattr(planner, "invoke", plan_diet)
    monkeypatch.setattr(replies, "generate_content", render)
    token = (
        api.post(
            "/api/eval/token",
            json={"city": "Delhi", "diet": "nonveg", "allergens": [], "budget": 600},
        )
        .raise_for_status()
        .json()["token"]
    )
    response = api.post(
        "/api/eval/chat",
        json={"text": message},
        headers={"Authorization": f"Bearer {token}"},
    ).raise_for_status()
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line]
    assert any(
        e["type"] == ("restaurants" if action == "restaurants" else "dishes")
        for e in events
    )
    assert events[-1]["data"]["reply_source"] == ("gemini" if accepted else None)
    assert events[-1]["data"]["provider_error"] is not accepted
    assert all(e["type"] != "error" for e in events)


def test_default_mode_has_gemini_write_the_clarification(api, monkeypatch):
    async def plan_dosa(*args):
        return {"action": "search", "query": "dosa"}

    async def write_clarification(body, usage, *, optional):
        assert optional and "tools" not in body
        payload = json.loads(body["contents"][0]["parts"][0]["text"])
        assert (
            "Would you like to see dishes or restaurants?" in payload["verified_reply"]
        )
        assert payload["tool_outcomes"]["restaurants"]["examples"]
        return {
            "candidates": [
                {
                    "finishReason": "STOP",
                    "content": {
                        "parts": [
                            {
                                "text": "Did you mean dosa dishes or restaurants with dosa in their name?"
                            }
                        ]
                    },
                }
            ]
        }

    monkeypatch.delenv("GENIE_REPLY_MODE", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "fixture")
    monkeypatch.setattr(planner, "invoke", plan_dosa)
    monkeypatch.setattr(replies, "generate_content", write_clarification)
    token = (
        api.post(
            "/api/eval/token",
            json={"city": "Bengaluru", "diet": "veg", "allergens": [], "budget": 500},
        )
        .raise_for_status()
        .json()["token"]
    )
    response = api.post(
        "/api/eval/chat",
        headers={"Authorization": f"Bearer {token}"},
        json={"text": "Find dosa"},
    ).raise_for_status()
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line]
    assert events[-1]["data"]["reply_source"] == "gemini"
    assert "".join(
        e["data"] for e in events if e["type"] == "message_delta"
    ).strip() == ("Did you mean dosa dishes or restaurants with dosa in their name?")


def test_dish_restaurant_disambiguation_uses_catalog(api, token, monkeypatch):
    async def misclassified_plan(name, properties, payload, usage):
        text = payload["request"]
        if text == "Show me restaurants near me":
            return {"action": "search", "query": "dishes"}
        return {"action": "search", "query": "dosa"}

    monkeypatch.setenv("GEMINI_API_KEY", "fixture")
    monkeypatch.setattr(planner, "invoke", misclassified_plan)
    headers = {"Authorization": f"Bearer {token}"}

    def chat(text, context=""):
        response = api.post(
            "/api/eval/chat", headers=headers, json={"text": text, "context": context}
        ).raise_for_status()
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line]
        assert [e["data"] for e in events if e["type"] == "tool_start"] == [
            "search_restaurants"
        ]
        return {e["type"]: e["data"] for e in events}, "".join(
            e["data"] for e in events if e["type"] == "message_delta"
        )

    named, _ = chat("Show me restaurants near me")
    assert named["restaurants"] and "dishes" not in named
    ambiguous, reply = chat("Find dosa")
    assert ambiguous["restaurants"]
    assert "Would you like to see dishes or restaurants?" in reply
    context = ambiguous["done"]["context"]

    food, _ = chat("dishes", context)
    assert food["dishes"] and all("dosa" in d["name"].lower() for d in food["dishes"])
    assert "restaurants" not in food
    venues, _ = chat("restaurants", context)
    assert venues["restaurants"] and all(
        "dosa" in r["name"].lower() for r in venues["restaurants"]
    )
    assert "dishes" not in venues

    name = venues["restaurants"][0]["name"]
    match, _ = chat(f"Tell me about {name}")
    assert [restaurant["name"] for restaurant in match["restaurants"]] == [name]
    assert api.post("/api/view_cart", json={}, headers=headers).json()["items"] == []
    assert api.get("/api/orders", headers=headers).json() == []


@pytest.mark.parametrize("use_gemini", [False, True], ids=["local", "gemini"])
def test_searches_each_dish_in_an_or_request(api, monkeypatch, use_gemini):
    if use_gemini:

        async def draft(name, properties, payload, usage):
            assert name == "plan"
            message = payload["request"]
            query = "roti naan" if "naan" in message else "pav bhaji chilli paneer"
            return {"action": "search", "query": query}

        monkeypatch.setenv("GEMINI_API_KEY", "fixture")
        monkeypatch.setattr(planner, "invoke", draft)
    token = (
        api.post(
            "/api/eval/token",
            json={"city": "Delhi", "diet": "veg", "allergens": [], "budget": 500},
        )
        .raise_for_status()
        .json()["token"]
    )
    headers = {"Authorization": f"Bearer {token}"}

    def chat(text):
        response = api.post(
            "/api/eval/chat", headers=headers, json={"text": text}
        ).raise_for_status()
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line]
        assert [e["data"] for e in events if e["type"] == "tool_start"] == [
            "search_restaurants"
        ]
        return {e["type"]: e["data"] for e in events}, "".join(
            e["data"] for e in events if e["type"] == "message_delta"
        )

    missing, reply = chat(
        "can you check recent chat do we have any roti or naan options"
    )
    assert "dishes" not in missing and "“roti” or “naan”" in reply
    found, _ = chat("find pav bhaji or chilli paneer under ₹400")
    hits = found["dishes"]
    assert any("Pav Bhaji" in item["name"] for item in hits)
    assert any("Chilli Paneer" in item["name"] for item in hits)
    assert all(item["price"] <= 400 for item in hits)
    assert api.post("/api/view_cart", json={}, headers=headers).json()["items"] == []


def test_gemini_menu_reply_uses_structured_results_without_template(api, monkeypatch):
    async def render(body, usage, *, optional):
        facts = json.loads(body["contents"][0]["parts"][0]["text"])
        assert optional and "verified_reply" not in facts and "tools" not in body
        assert facts["request"] == "Show the menu for Dosa Cafe 21"
        assert facts["operation"] == "menu" and facts["city"] == "Delhi"
        assert facts["examples"][0]["dish"] == "Pav Bhaji (Regular)"
        return {
            "candidates": [
                {
                    "finishReason": "STOP",
                    "content": {
                        "parts": [
                            {"text": "Pav Bhaji (Regular) at Dosa Cafe 21 is ₹92."}
                        ]
                    },
                }
            ]
        }

    monkeypatch.setenv("GENIE_REPLY_MODE", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "fixture")
    monkeypatch.setattr(replies, "generate_content", render)
    token = (
        api.post(
            "/api/eval/token",
            json={"city": "Delhi", "diet": "veg", "allergens": [], "budget": 500},
        )
        .raise_for_status()
        .json()["token"]
    )
    response = api.post(
        "/api/eval/chat",
        headers={"Authorization": f"Bearer {token}"},
        json={"text": "Show the menu for Dosa Cafe 21"},
    ).raise_for_status()
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line]
    assert any(event["type"] == "dishes" for event in events)
    assert events[-1]["data"]["reply_source"] == "gemini"
    assert "".join(
        event["data"] for event in events if event["type"] == "message_delta"
    ).strip() == ("Pav Bhaji (Regular) at Dosa Cafe 21 is ₹92.")


@pytest.mark.parametrize(
    ("mode", "outcome", "source"),
    [
        ("template", "rewritten", "template"),
        ("gemini", "rewritten", "gemini"),
        ("gemini", "price_changed", None),
        ("gemini", "unavailable", None),
    ],
)
def test_optional_gemini_reply_preserves_checkout(
    api, token, monkeypatch, mode, outcome, source
):
    called = []

    async def render(body, usage, *, optional):
        assert optional and "tools" not in body
        verified = json.loads(body["contents"][0]["parts"][0]["text"])["verified_reply"]
        assert "Shall I place the order?" in verified
        called.append(verified)
        if outcome == "unavailable":
            raise planner.GeminiUnavailable("Unavailable")
        answer = "Here’s a quick recap. " + verified
        if outcome == "price_changed":
            answer = answer.replace("₹343", "₹999")
        usage.append({"totalTokenCount": 25})
        return {
            "candidates": [
                {"finishReason": "STOP", "content": {"parts": [{"text": answer}]}}
            ]
        }

    monkeypatch.setenv("GEMINI_API_KEY", "fixture")
    monkeypatch.setenv("GENIE_REPLY_MODE", mode)
    monkeypatch.setattr(replies, "generate_content", render)
    headers = {"Authorization": f"Bearer {token}"}
    response = api.post(
        "/api/eval/chat", json={"text": "Add D0001"}, headers=headers
    ).raise_for_status()
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line]
    reply = "".join(
        event["data"] for event in events if event["type"] == "message_delta"
    )
    assert bool(called) == (mode == "gemini")
    assert ("quick recap" in reply) == (source == "gemini")
    if source:
        assert "₹343" in reply and "₹999" not in reply
    else:
        assert not reply
        assert all(e["type"] != "error" for e in events)
    done = events[-1]["data"]
    assert done["reply_source"] == source and done["reply_ms"] >= 0
    assert done["provider_error"] == (source is None)
    assert (
        next(e["data"]["total"] for e in events if e["type"] == "confirmation_required")
        == 343
    )
    assert api.get("/api/orders", headers=headers).json() == []


def test_follow_up_adds_each_remaining_variant_and_recovers_menu_from_cart(
    api, monkeypatch
):
    async def unexpected_plan(*args):
        pytest.fail("These explicit requests should resolve without Gemini")

    monkeypatch.setenv("GEMINI_API_KEY", "fixture")
    monkeypatch.setattr(planner, "invoke", unexpected_plan)
    token = (
        api.post(
            "/api/eval/token",
            json={"city": "Delhi", "diet": "nonveg", "allergens": [], "budget": 1000},
        )
        .raise_for_status()
        .json()["token"]
    )
    headers = {"Authorization": f"Bearer {token}"}
    context = ""

    def chat(message):
        nonlocal context
        body = {"text": message} if isinstance(message, str) else {"action": message}
        response = api.post(
            "/api/eval/chat", json={**body, "context": context}, headers=headers
        ).raise_for_status()
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line]
        assert all(event["type"] != "error" for event in events)
        context = events[-1]["data"]["context"]
        return {event["type"]: event["data"] for event in events}

    chat("Show the menu for Dosa Cafe 21")
    chat("Add D0516")
    options = chat("add pani puri")["dishes"]
    plain = next(item for item in options if item["name"] == "Pani Puri")
    chat({"kind": "add_item", "dish_id": plain["id"]})
    preview = chat("add other two pani puri options as well")["confirmation_required"]
    assert {item["name"]: item["quantity"] for item in preview["items"]} == {
        "Chicken Kathi Roll (Special)": 1,
        "Pani Puri": 1,
        "Pani Puri (Regular)": 1,
        "Pani Puri (Combo)": 1,
    }
    assert preview["total"] == 368

    api.post(
        "/api/add_to_cart",
        headers=headers,
        json={"operation": "remove", "dish_id": plain["id"]},
    ).raise_for_status()
    context = ""  # The cart panel resets chat context after an edit.
    updated = chat("add one pani puri combo and one bhel puri special")["cart_update"]
    assert {item["name"]: item["quantity"] for item in updated["items"]} == {
        "Chicken Kathi Roll (Special)": 1,
        "Pani Puri (Regular)": 1,
        "Pani Puri (Combo)": 2,
        "Bhel Puri (Special)": 1,
    }
    updated = chat("add one pani puri combo")["cart_update"]
    assert (
        sum(
            item["quantity"]
            for item in updated["items"]
            if item["name"] == "Pani Puri (Combo)"
        )
        == 3
    )
    context = ""
    menu = chat("show menu")["dishes"]
    assert menu and {item["restaurant_id"] for item in menu} == {"R021"}
    assert api.get("/api/orders", headers=headers).json() == []


@pytest.mark.parametrize(
    "clear_in_chat", [True, False], ids=["chat-clear", "cart-controls"]
)
def test_repeated_add_to_cart_after_clearing(api, clear_in_chat):
    token = (
        api.post(
            "/api/eval/token",
            json={"city": "Delhi", "diet": "veg", "allergens": [], "budget": 2000},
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
        assert all(e["type"] != "error" for e in events)
        context = events[-1]["data"]["context"]
        return {e["type"]: e["data"] for e in events}

    def quantities():
        cart = (
            api.post("/api/view_cart", json={}, headers=headers)
            .raise_for_status()
            .json()
        )
        return {item["id"]: item["quantity"] for item in cart["items"]}

    initial = chat("add pav bhaji and dabeli (regular) to cart")
    assert initial["confirmation_required"]["items"]
    assert quantities() == {"D0522": 1, "D0517": 1}
    further = chat(
        "Could you add a pav bhaji and one regular dabeli to my cart, please?"
    )
    assert "cart_switch_required" not in further
    assert quantities() == {"D0522": 2, "D0517": 2}

    assert "cart_switch_required" in chat("Add D2773")
    if clear_in_chat:
        cleared = chat("Please remove all items from my cart")
        assert cleared["cart_update"]["items"] == []
    else:
        for dish_id in quantities():
            api.post(
                "/api/add_to_cart",
                headers=headers,
                json={"operation": "remove", "dish_id": dish_id},
            ).raise_for_status()
    assert quantities() == {}

    after_clear = chat("add pav bhaji and dabeli (regular) to cart")
    assert "cart_switch_required" not in after_clear
    assert after_clear["confirmation_required"]["total"] == 207
    assert quantities() == {"D0522": 1, "D0517": 1}
    assert api.get("/api/orders", headers=headers).json() == []


def test_peanut_chikki_large_prompts_before_switching_restaurants(api, monkeypatch):
    async def incorrect_plan(*args):
        pytest.fail("The named size choice should resolve without Gemini")

    monkeypatch.setenv("GEMINI_API_KEY", "fixture")
    monkeypatch.setattr(planner, "invoke", incorrect_plan)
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

    def chat(message, tools):
        nonlocal context
        body = {"text": message} if isinstance(message, str) else {"action": message}
        response = api.post(
            "/api/eval/chat", json={**body, "context": context}, headers=headers
        ).raise_for_status()
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line]
        assert all(e["type"] != "error" for e in events)
        assert [e["data"] for e in events if e["type"] == "tool_start"] == tools
        context = events[-1]["data"]["context"]
        return {e["type"]: e["data"] for e in events}, "".join(
            e["data"] for e in events if e["type"] == "message_delta"
        )

    def cart():
        return (
            api.post("/api/view_cart", json={}, headers=headers)
            .raise_for_status()
            .json()
        )

    original, _ = chat(
        "Add D0522", ["view_cart", "search_restaurants", "add_to_cart", "preview_order"]
    )
    original = original["cart_update"]
    for response in ("add large", "large"):
        choices, reply = chat(
            "Add Peanut Chikki",
            ["view_cart", "search_restaurants", "search_restaurants"],
        )
        assert "Which Peanut Chikki option" in reply
        by_name = {item["name"]: item for item in choices["dishes"]}
        assert {"Peanut Chikki (Large)", "Peanut Chikki (Special)"} <= by_name.keys()
        assert len(by_name) == len(choices["dishes"])
        assert cart() == original
        offer, reply = chat(response, ["view_cart"])
        assert offer["cart_switch_required"]["version"] == original["version"]
        assert "Peanut Chikki (Large)" in reply
        assert by_name["Peanut Chikki (Large)"]["restaurant"] in reply
        assert "Dosa Cafe 21" in reply and "keep your current cart" in reply
        assert cart() == original
        if response == "add large":
            chat("Keep current cart", [])
            assert cart() == original

    choice, _ = chat(
        {"kind": "replace_cart", "cart_version": original["version"]},
        ["view_cart", "add_to_cart", "preview_order"],
    )
    assert [item["name"] for item in choice["confirmation_required"]["items"]] == [
        "Peanut Chikki (Large)"
    ]
    assert api.get("/api/orders", headers=headers).json() == []


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("add bhel puri and DABELI", {"Bhel Puri", "Dabeli"}),
        (
            "Add Bhel puri (special) and Pav Bhaji (special)",
            {"Bhel Puri (Special)", "Pav Bhaji (Special)"},
        ),
    ],
)
def test_delhi_chat_adds_both_requested_dishes(api, monkeypatch, message, expected):
    async def incomplete_plan(name, properties, payload, usage):
        return {"action": "order", "query": "D0525"}

    monkeypatch.setenv("GEMINI_API_KEY", "fixture")
    monkeypatch.setattr(planner, "invoke", incomplete_plan)
    account = (
        api.post(
            "/api/register",
            json={
                "email": f"delhi-dishes-{'special' if '(' in message else 'plain'}@example.test",
                "password": "test-example-password",
                "profile": {
                    "city": "Delhi",
                    "diet": "veg",
                    "allergens": [],
                    "address": "Flat 4, 12 MG Road",
                },
            },
        )
        .raise_for_status()
        .json()
    )
    headers = {"Authorization": f"Bearer {account['token']}"}
    response = api.post(
        "/api/chat", json={"text": message}, headers=headers
    ).raise_for_status()
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line]
    assert [e["data"] for e in events if e["type"] == "tool_start"] == [
        "view_cart",
        "search_restaurants",
        "search_restaurants",
        "add_to_cart",
        "preview_order",
    ]
    preview = next(e["data"] for e in events if e["type"] == "confirmation_required")
    cart = (
        api.post("/api/view_cart", json={}, headers=headers).raise_for_status().json()
    )
    assert len(preview["items"]) == 2
    actual = {item["name"] for item in preview["items"]}
    if "(" not in message:
        actual = {name.partition(" (")[0] for name in actual}
    assert actual == expected
    assert {item["quantity"] for item in preview["items"]} == {1}
    assert preview["items"] == cart["items"]
    reply = "".join(e["data"] for e in events if e["type"] == "message_delta")
    assert all(f"1 × {item['name']}" in reply for item in cart["items"])
    if "(" in message:
        assert preview["total"] == 184
    assert api.get("/api/orders", headers=headers).json() == []


def test_named_restaurant_menus_resolve_without_gemini(api, monkeypatch):
    async def incorrect_menu_plan(*args):
        pytest.fail("Recognized menu requests should resolve without calling Gemini")

    monkeypatch.setenv("GEMINI_API_KEY", "fixture")
    monkeypatch.setattr(planner, "invoke", incorrect_menu_plan)
    token = (
        api.post(
            "/api/eval/token",
            json={"city": "Delhi", "diet": "veg", "allergens": [], "budget": 5000},
        )
        .raise_for_status()
        .json()["token"]
    )
    headers = {"Authorization": f"Bearer {token}"}
    context = ""

    def chat(text, tool=None):
        nonlocal context
        response = api.post(
            "/api/eval/chat", json={"text": text, "context": context}, headers=headers
        ).raise_for_status()
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line]
        assert [e["data"] for e in events if e["type"] == "tool_start"] == (
            [tool] if tool else []
        )
        assert all(e["type"] != "error" for e in events)
        context = events[-1]["data"]["context"]
        return {e["type"]: e["data"] for e in events}, "".join(
            e["data"] for e in events if e["type"] == "message_delta"
        )

    for text in (
        "Show me the menu for Royal Point 3",
        "What's on the menu at Royal Point 3 in Delhi?",
        "Can I see Royal Point 3’s menu?",
        "Royal Point 3 menu",
        "Menu R003",
        "Show me the menu",
    ):
        dishes = chat(text, "get_menu")[0]["dishes"]
        assert dishes and {dish["restaurant_id"] for dish in dishes} == {"R003"}

    unknown, reply = chat("Show me the menu for Imaginary Restaurant")
    assert "dishes" not in unknown and "imaginary restaurant" in reply
    choices, reply = chat("Could you show me the menu for Sweet Kitchen?")
    assert {restaurant["name"] for restaurant in choices["restaurants"]} == {
        "Sweet Kitchen 39",
        "Sweet Kitchen 81",
    }
    assert "Which menu" in reply
    dishes = chat("Sweet Kitchen 81", "get_menu")[0]["dishes"]
    assert dishes and {dish["restaurant_id"] for dish in dishes} == {"R081"}
    assert api.post("/api/view_cart", json={}, headers=headers).json()["items"] == []
    assert api.get("/api/orders", headers=headers).json() == []


@pytest.mark.parametrize("replace_with_button", [False, True], ids=["chat", "button"])
def test_typed_cart_switch_and_multi_dish_add(api, replace_with_button):
    token = (
        api.post(
            "/api/eval/token",
            json={"city": "Delhi", "diet": "veg", "allergens": [], "budget": 5000},
        )
        .raise_for_status()
        .json()["token"]
    )
    headers = {"Authorization": f"Bearer {token}"}
    context = ""

    def chat(message):
        nonlocal context
        body = {"text": message} if isinstance(message, str) else {"action": message}
        response = api.post(
            "/api/eval/chat", json={**body, "context": context}, headers=headers
        ).raise_for_status()
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line]
        context = events[-1]["data"]["context"]
        assert all(e["type"] != "error" for e in events)
        return {e["type"]: e["data"] for e in events}, "".join(
            e["data"] for e in events if e["type"] == "message_delta"
        )

    def cart():
        return (
            api.post("/api/view_cart", json={}, headers=headers)
            .raise_for_status()
            .json()
        )

    original = chat("Add D0522")[0]["cart_update"]
    offer, reply = chat("Add Veg Hakka Noodles (Large)")
    assert "cart_switch_required" in offer and "keep your current cart" in reply
    assert cart() == original
    chat(
        {"kind": "keep_cart", "cart_version": offer["cart_switch_required"]["version"]}
    )
    assert cart() == original

    mixed, reply = chat("Add Veg Hakka noodles (Large) and Kadai paneer (Regular)")
    assert "cart_update" not in mixed
    assert "Veg Hakka Noodles (Large)" in reply and "Kadai Paneer (Regular)" in reply
    assert "Which restaurant" in reply and cart() == original

    added, _ = chat("Add Dabeli (Combo) and 2 Pani Puri (Regular)")
    assert {i["name"]: i["quantity"] for i in added["cart_update"]["items"]} == {
        "Pav Bhaji (Regular)": 1,
        "Dabeli (Combo)": 1,
        "Pani Puri (Regular)": 2,
    }
    assert added["confirmation_required"]["version"] == original["version"] + 1
    before_switch = cart()
    offer, _ = chat("Add Veg Hakka Noodles (Large) and Egg Fried Rice (Special)")
    assert "cart_switch_required" not in offer  # Egg is restricted by this profile.
    assert cart() == before_switch
    offer, _ = chat("Add Veg Hakka Noodles (Large) and Veg Manchurian (Regular)")
    assert cart() == before_switch
    version = offer["cart_switch_required"]["version"]
    confirmation = (
        {"kind": "replace_cart", "cart_version": version}
        if replace_with_button
        else "Yes, replace my cart"
    )
    replaced, _ = chat(confirmation)
    assert {i["name"] for i in replaced["confirmation_required"]["items"]} == {
        "Veg Hakka Noodles (Large)",
        "Veg Manchurian (Regular)",
    }
    assert api.get("/api/orders", headers=headers).json() == []


@pytest.mark.parametrize("use_model", [False, True], ids=["local", "gemini"])
def test_add_same_item_one_more_quantity(api, monkeypatch, use_model):
    model_requests = []
    if use_model:

        async def draft(name, properties, payload, usage):
            model_requests.append(payload["request"])
            query = "D0525" if len(model_requests) == 1 else "same item"
            return {"action": "order", "query": query}

        monkeypatch.setenv("GEMINI_API_KEY", "fixture")
        monkeypatch.setattr(planner, "invoke", draft)
    token = (
        api.post(
            "/api/eval/token",
            json={"city": "Delhi", "diet": "veg", "allergens": [], "budget": 5000},
        )
        .raise_for_status()
        .json()["token"]
    )
    headers = {"Authorization": f"Bearer {token}"}

    def chat(text, context=""):
        response = api.post(
            "/api/eval/chat", json={"text": text, "context": context}, headers=headers
        ).raise_for_status()
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line]
        return {e["type"]: e["data"] for e in events}, events

    added, _ = chat("Add Bhel Puri (Special)")
    first = added["cart_update"]["items"][0]
    assert first["quantity"] == 1
    repeated, events = chat(
        "add the same item one more quantity", added["done"]["context"]
    )
    cart = (
        api.post("/api/view_cart", json={}, headers=headers).raise_for_status().json()
    )
    assert [(item["id"], item["quantity"]) for item in cart["items"]] == [
        (first["id"], 2)
    ]
    assert cart["total"] == 2 * added["cart_update"]["total"]
    assert repeated["confirmation_required"]["items"] == cart["items"]
    assert [e["data"] for e in events if e["type"] == "tool_start"] == [
        "view_cart",
        "add_to_cart",
        "preview_order",
    ]
    assert api.get("/api/orders", headers=headers).json() == []
    if use_model:
        assert model_requests == []

    other_id = "D0522"
    second, _ = chat(f"Add {other_id}", repeated["done"]["context"])
    assert len(second["cart_update"]["items"]) == 2
    repeated_second, _ = chat(
        "add the same item one more quantity", second["done"]["context"]
    )
    assert {
        item["id"]: item["quantity"] for item in repeated_second["cart_update"]["items"]
    } == {
        first["id"]: 2,
        other_id: 2,
    }
    ambiguous, ambiguous_events = chat("add the same item one more quantity")
    assert "cart_update" not in ambiguous
    reply = "".join(e["data"] for e in ambiguous_events if e["type"] == "message_delta")
    assert "Which dish would you like me to add more of?" in reply


@pytest.mark.parametrize("use_model", [False, True], ids=["local", "gemini"])
def test_chennai_delivery_eta_and_result_count(api, monkeypatch, use_model):
    if use_model:

        async def draft(name, properties, payload, usage):
            assert name == "plan"
            return {"action": "search", "query": "food", "max_eta_minutes": 30}

        monkeypatch.setenv("GEMINI_API_KEY", "fixture")
        monkeypatch.setattr(planner, "invoke", draft)
    token = (
        api.post(
            "/api/eval/token",
            json={"city": "Chennai", "diet": "nonveg", "allergens": [], "budget": 5000},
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
        assert [e["data"] for e in events if e["type"] == "tool_start"] == [
            "search_restaurants"
        ]
        context = events[-1]["data"]["context"]
        return {e["type"]: e["data"] for e in events}, "".join(
            e["data"] for e in events if e["type"] == "message_delta"
        )

    early = chat("Find food that delivers within 30 minutes")[0]["dishes"]
    assert len(early) == 8
    assert all(d["eta_minutes"] <= 30 for d in early)
    late = chat("Find food which deliver after 30 minutes")[0]["dishes"]
    assert len(late) == 8
    assert all(d["eta_minutes"] > 30 for d in late)
    more = chat("Get me 12 options with delivery after 30 minutes")[0]["dishes"]
    assert len(more) == 12
    assert all(d["eta_minutes"] > 30 for d in more)
    capped = chat("Show me 40 options with delivery after 30 minutes")[0]["dishes"]
    assert len(capped) == 25
    none, reply = chat("Find food that delivers after 300 minutes")
    assert "dishes" not in none
    assert "at least 301 minutes" in reply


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
