import asyncio

from backend.client import connect
from backend.server import actions


def test_transport(api, token):
    url = str(api.base_url).rstrip("/") + "/mcp"
    for auth in ["", "Bearer invalid"]:
        assert api.post("/mcp", headers={"Authorization": auth}).status_code == 401

    async def run():
        other = api.post(
            "/api/eval/token",
            json=dict(city="Bengaluru", diet="veg", allergens=[], budget=5000),
        ).json()["token"]
        async with connect(token, url=url) as s:
            tools = (await s.list_tools()).tools
            assert {t.name for t in tools} == set(actions) and len(tools) == 8
            assert all(t.inputSchema and t.outputSchema for t in tools)

            async def call(name, **kw):
                r = await s.call_tool(name, kw)
                assert not r.isError, r.content
                return r.structuredContent

            assert (await call("search_restaurants", query="D0001"))["dishes"]
            assert (await call("get_menu", restaurant_id="R001"))["dishes"]
            await call("add_to_cart", dish_id="D0001", quantity=1)
            assert (await call("view_cart"))["total"] == 343
            key = (await call("preview_order"))["confirmation_id"]
            assert (await s.call_tool("place_order", {})).isError
            async with connect(other, url=url) as stranger:
                assert (await stranger.call_tool("view_cart", {})).structuredContent[
                    "items"
                ] == []
                assert (
                    await stranger.call_tool("place_order", {"confirmation_id": key})
                ).isError
            order = (await call("place_order", confirmation_id=key))["order"]
            assert (await s.call_tool("place_order", {"confirmation_id": key})).isError
            assert (await call("track_order", order_id=order["order_id"]))[
                "total"
            ] == 343
            assert (await call("cancel_order", order_id=order["order_id"]))[
                "status"
            ] == "CANCELLED"

    asyncio.run(run())
