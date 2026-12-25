import json


def test_chat(api, token):
    ctx = ""

    def send(text):
        nonlocal ctx
        r = api.post(
            "/api/eval/chat",
            json=dict(text=text, context=ctx),
            headers={"Authorization": "Bearer " + token},
        )
        events = [json.loads(x[6:]) for x in r.text.splitlines() if x]
        data = {e["type"]: e["data"] for e in events}
        ctx = data.pop("done")["context"]
        return data

    assert "error" in send("yes")
    assert "restaurants" in send("restaurants near me")
    assert "dishes" in send("menu R001")
    assert send("add D0001")["confirmation_required"]["total"] == 343
    assert send("make it two")["confirmation_required"]["total"] == 686
    assert (
        send("swap the dosa for something less spicy")["confirmation_required"][
            "items"
        ][0]["spice_level"]
        < 4
    )
    assert "order_placed" in send("yes, place it")
