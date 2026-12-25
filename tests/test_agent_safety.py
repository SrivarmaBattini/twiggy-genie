import json
import pytest


def request(api, token, text, context=""):
    response = api.post(
        "/api/eval/chat",
        headers={"Authorization": "Bearer " + token},
        json=dict(text=text, context=context),
    )
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line]
    return {e["type"]: e["data"] for e in events}, events[-1]["data"]["context"]


def test_high_approval(api, token):
    data, ctx = request(api, token, "order 6 D0001")
    assert data["confirmation_required"]["total"] == 2058
    response, next_ctx = request(api, token, "Yes, place it", ctx)
    assert response["confirmation_required"]["again"]
    assert "order_placed" not in response
    assert "error" in request(api, token, "yes", ctx)[0]
    assert "order_placed" in request(api, token, "confirm again", next_ctx)[0]


@pytest.mark.parametrize(
    "text",
    ["something nice", "make it two", "swap the paneer for something less spicy"],
)
def test_ambiguous(api, token, text):
    data, _ = request(api, token, text)
    assert data["message_delta"].strip().endswith("?")
    assert "cart_update" not in data


def test_refusal_and_description(api, token):
    data, _ = request(api, token, "order butter chicken")
    assert "unavailable" in data
    assert "cart_update" not in data
    data, _ = request(api, token, "restaurants near me")
    assert "description" not in json.dumps(data["restaurants"])
    assert not api.get(
        "/api/orders", headers={"Authorization": "Bearer " + token}
    ).json()
