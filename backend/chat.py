import json
import os
import re
import time

import jwt
from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPBearer
from pydantic import Field

from .auth import (
    evaluation_user,
    profile,
    registered_account,
    save_first_address,
    secret,
)
from .catalog import centers
from .client import connect
from .commerce import Rules, Search, Strict, tighten
from .planner import (
    MODEL,
    GeminiUnavailable,
    Plan,
    explicit_quantity_change,
    invoke,
    order_by_dish_id,
    plan,
    quantified_dish_order,
)

router = APIRouter()


class Turn(Strict):
    text: str = Field(min_length=1, max_length=1200)
    context: str = ""


def event(kind, data):
    return "data: " + json.dumps({"type": kind, "data": data}) + "\n\n"


class Failure(Exception):
    pass


def search_explanation(action, city, results, hits):
    if action == "restaurants":
        restaurants = results["restaurants"]
        names = " and ".join(r["name"] for r in restaurants[:2])
        return f"I found {len(restaurants)} matching restaurants in {city}, including {names}. Open a menu below to see available dishes."
    first = hits[0]
    count = f"{len(hits)} matching {'dish' if len(hits) == 1 else 'dishes'}"
    if action == "menu":
        opening = f"{first['restaurant']} has {count} for your preferences."
    else:
        opening = f"I found {count} in {city}."
    return f"{opening} One option is {first['name']} for ₹{first['price']} each, with an estimated delivery time of {first['eta_minutes']} minutes."


def no_match_explanation(plan, rules, city):
    target = plan.restaurant_name or plan.query or plan.cuisine
    subject = f"a match for “{target}”" if target else "an eligible dish"
    filters = []
    if rules.max_total:
        filters.append(f"a ₹{rules.max_total} cart limit")
    if rules.max_eta_minutes:
        filters.append(f"a {rules.max_eta_minutes}-minute delivery limit")
    if rules.exclude_allergens:
        filters.append("your allergen exclusions")
    details = (
        f" with {' and '.join(filters)}"
        if filters
        else " with your current preferences"
    )
    return f"I couldn't find {subject} in {city}{details}. Would you like me to check another dish?"


def delivery_address_answer(text):
    answer = text.strip()
    prefix = re.match(
        r"^(?:deliver to\s+|(?:my )?(?:delivery )?address(?: is\s+|:\s*))",
        answer,
        re.IGNORECASE,
    )
    if prefix:
        return answer[prefix.end() :].strip()
    if re.match(
        r"^(?:find|show|browse|suggest|order|add|remove|make|track|cancel|preview)\b",
        answer,
        re.IGNORECASE,
    ):
        return None
    if re.search(r"[A-Za-z]", answer) and (
        re.search(r"\d", answer)
        or re.search(
            r"\b(?:road|rd|street|st|lane|avenue|flat|plot|block|sector)\b",
            answer,
            re.IGNORECASE,
        )
    ):
        return answer
    return None


def ask_for_address(city):
    return f"Where should I deliver your order in {city}? Reply with your full address, for example “Deliver to Flat 4, 12 MG Road”."


async def workflow(session, text, state, usage, uid):
    outputs = {}
    tools = {tool.name: tool for tool in (await session.list_tools()).tools}

    async def call(name, **args):
        if name not in tools:
            raise Failure("Required ordering tool unavailable.")
        yield event("tool_start", name)
        r = await session.call_tool(name, args)
        if r.isError:
            yield event("tool_result", dict(name=name, ok=False))
            raise Failure(r.content[0].text[:300])
        data = r.structuredContent
        yield event(
            "tool_result",
            dict(
                name=name,
                ok=True,
                total=data.get("total"),
                matches=len(data["dishes"]) if "dishes" in data else None,
            ),
        )
        outputs[name] = data

    t = text.lower().strip(" !.").replace(",", "")
    pending = state.pop("pending", None)
    state.pop("budget_request", None)
    waiting_for_address = state.pop("address_request", None)
    if re.fullmatch(
        r"(yes( please)?( (place|confirm)( it| the order| my order)?)?|confirm( order| again)?|place it|place the order|approve( again)?)",
        t,
    ):
        if not pending:
            if waiting_for_address:
                state["address_request"] = waiting_for_address
                yield event("reply", ask_for_address(waiting_for_address))
                return
            raise Failure("Please preview your cart first.")
        async for e in call("place_order", **pending):
            yield e
        result = outputs["place_order"]
        if challenge := result["challenge"]:
            state["pending"] = {**pending, "approval_id": challenge["approval_id"]}
            yield event(
                "confirmation_required",
                {
                    "total": challenge["total"],
                    "again": True,
                    "version": state.get("preview_version"),
                },
            )
            yield event(
                "reply",
                f"Your total is ₹{challenge['total']}, above ₹2,000. Confirm again to place this order?",
            )
        else:
            order = result["order"]
            state.clear()
            state["order_id"] = order["order_id"]
            yield event("order_placed", order)
            yield event(
                "reply",
                f"Your ₹{order['total']} order from {order['items'][0]['restaurant']} was placed. Follow order #{order['order_id']} in the cart panel.",
            )
        return
    if t in ["no", "never mind", "nevermind", "cancel preview"]:
        yield event("reply", "Nothing placed. Your cart is unchanged.")
        return
    account_profile = profile(uid)
    city = account_profile.city
    for other_city in centers:
        if other_city != city and re.search(
            r"\b(?:in|to|near)\s+" + re.escape(other_city.lower()) + r"\b", t
        ):
            yield event(
                "reply",
                f"Your delivery city is {city}. To order in {other_city}, change your delivery city in Profile first.",
            )
            return
    entered_address = (
        delivery_address_answer(text) if waiting_for_address == city else None
    )
    if entered_address is not None:
        if not 2 <= len(entered_address) <= 300 or not any(
            char.isalpha() for char in entered_address
        ):
            state["address_request"] = city
            yield event("reply", ask_for_address(city))
            return
        account_profile = save_first_address(uid, city, entered_address)
        yield event("delivery_address", account_profile.address)
        q = Plan(action="preview")
        text = "Preview cart"
    elif waiting_for_address == city and not re.match(
        r"^(?:find|show|browse|suggest|order|add|remove|make|track|cancel|preview)\b", t
    ):
        state["address_request"] = city
        yield event("reply", ask_for_address(city))
        return
    elif t == "preview cart":
        q = Plan(action="preview")
    elif re.fullmatch(r"cancel [a-f0-9]{16}", t):
        q = Plan(action="cancel", order_id=t.split()[1])
    elif re.fullmatch(r"menu r\d{3}", t):
        q = Plan(action="menu", restaurant_id=t.split()[1].upper())
    elif re.fullmatch(r"add d\d{4}", t):
        q = Plan(
            action="order",
            query=t.split()[1].upper(),
            quantity=state.get("quantity", 1),
        )
    elif quantity_change := explicit_quantity_change(text):
        q = quantity_change
    elif id_order := order_by_dish_id(text):
        q = id_order
    elif direct_order := quantified_dish_order(text):
        q = direct_order
    else:
        model_context = dict(state, awaiting_confirmation=bool(pending))
        if os.getenv("GEMINI_API_KEY"):
            async for e in call("view_cart"):
                yield e
            model_context.update(
                profile=account_profile.model_dump(
                    exclude={"address", "lat", "lng", "budget"}
                ),
                cart=outputs["view_cart"],
                tools={
                    name: {"description": tool.description, "schema": tool.inputSchema}
                    for name, tool in tools.items()
                    if name != "place_order"
                },
            )
        q = await plan(text, model_context, usage)
    a = q.action
    if a == "scope":
        yield event(
            "reply",
            "I can help with food, restaurants and orders. What would you like to eat?",
        )
        return
    if a == "clarify":
        yield event(
            "reply",
            q.question or "Would you prefer something spicy, light or a full meal?",
        )
        return
    if a == "cancel" and not re.search(r"\bcancel\b", t):
        raise Failure("Which order would you like to cancel?")
    if a in ["cancel", "track"]:
        oid = q.order_id or state.get("order_id")
        if not oid:
            raise Failure("Which order ID do you mean?")
        name = a + "_order"
        async for e in call(name, order_id=oid):
            yield e
        order = outputs[name]
        yield event("order", order)
        status = order["status"].replace("_", " ").lower()
        yield event(
            "reply",
            f"Order #{order['order_id']} from {order['items'][0]['restaurant']} is {status}.",
        )
        return

    limits = tighten(Rules(**state.get("rules", {})), q)
    if a in ["cart", "update", "remove", "replace", "order"]:
        if "view_cart" not in outputs:
            async for e in call("view_cart"):
                yield e
        cart = outputs["view_cart"]
        if a == "cart":
            yield event("cart_update", cart)
            if cart["items"]:
                count = sum(item["quantity"] for item in cart["items"])
                yield event(
                    "reply",
                    f"Your cart has {count} {'item' if count == 1 else 'items'} from {cart['items'][0]['restaurant']}, totaling ₹{cart['total']}. Preview the cart when you're ready to order.",
                )
            else:
                yield event(
                    "reply",
                    f"Your cart is empty. I can help you find a dish in {city}.",
                )
            return
        if cart["items"]:
            q.restaurant_id = q.restaurant_id or cart["items"][0]["restaurant_id"]
    state["rules"] = limits.model_dump()
    state["last"] = text
    if a in ["update", "remove", "replace"]:
        matches = [
            i
            for i in cart["items"]
            if not q.target
            or q.target.lower() in i["name"].lower()
            or q.target.upper() == i["id"]
        ]
        if len(matches) != 1:
            reason = (
                "Your cart is empty."
                if not cart["items"]
                else "I couldn't identify the item to change."
            )
            yield event("reply", f"{reason} Which dish did you mean?")
            return
        old = matches[0]
        dish_id = old["id"]
        if a == "replace":
            q.replace_id = dish_id
            q.quantity = old["quantity"]
            if "less spicy" in t:
                q.max_spice_level = old["spice_level"] - 1
            limits = tighten(limits, Rules(**cart["rules"]))
    if a in ["search", "menu", "restaurants", "order", "replace"]:
        q.city = city
        name = "get_menu" if a == "menu" else "search_restaurants"
        if a == "menu" and not q.restaurant_id:
            q.restaurant_id = state.get("restaurant_id", "")
            if not q.restaurant_id:
                raise Failure("Which restaurant menu would you like?")
        args = q.model_dump(include=set(Search.model_fields), exclude_defaults=True)
        args.update(limits.model_dump())
        async for e in call(name, **args):
            yield e
        results = outputs[name]
        hits = [i for i in results["dishes"] if i["id"] != q.replace_id]
        if not hits:
            yield event("unavailable", "No eligible match for those constraints.")
            yield event("reply", no_match_explanation(q, limits, city))
            return
        if a == "restaurants" and len(results["restaurants"]) > 1:
            state.pop("restaurant_id", None)
        else:
            state["restaurant_id"] = hits[0]["restaurant_id"]
        state["quantity"] = q.quantity
        state["options"] = [(i["id"], i["name"], i["restaurant_id"]) for i in hits]
        if a in ["restaurants", "search", "menu"]:
            yield event(
                "restaurants" if a == "restaurants" else "dishes",
                results["restaurants"] if a == "restaurants" else hits,
            )
            yield event("reply", search_explanation(a, city, results, hits))
            return
        dish_id = hits[0]["id"]
        if os.getenv("GEMINI_API_KEY") and len(hits) > 1:
            eligible_ids = [item["id"] for item in hits]
            try:
                choice = await invoke(
                    "choose",
                    {"dish_id": {"type": "STRING", "enum": eligible_ids}},
                    {"request": text, "results": hits},
                    usage,
                )
            except GeminiUnavailable:
                # MCP already filtered and ranked the eligible options.
                pass
            else:
                if choice.get("dish_id") in eligible_ids:
                    dish_id = choice["dish_id"]
    if a in ["order", "replace", "update", "remove"]:
        async for e in call(
            "add_to_cart",
            dish_id=dish_id,
            quantity=q.quantity,
            operation="add" if a == "order" else a,
            replace_id=q.replace_id,
            **limits.model_dump(),
        ):
            yield e
        cart = outputs["add_to_cart"]
        yield event("cart_update", cart)
        if not cart["items"]:
            state.clear()
            yield event("reply", "Your cart is empty.")
            return
    if not account_profile.address:
        cart = outputs.get("add_to_cart") or outputs.get("view_cart")
        if cart is None:
            async for e in call("view_cart"):
                yield e
            cart = outputs["view_cart"]
        if not cart["items"]:
            yield event(
                "reply", "Your cart is empty. Add a dish before previewing an order."
            )
            return
        state["address_request"] = city
        yield event("reply", ask_for_address(city))
        return
    async for e in call("preview_order"):
        yield e
    preview = outputs["preview_order"]
    state["pending"] = {"confirmation_id": preview.pop("confirmation_id")}
    state["preview_version"] = preview["version"]
    yield event("confirmation_required", preview)
    items = preview["items"]
    description = ", ".join(
        f"{item['quantity']} × {item['name']}" for item in items[:2]
    )
    if len(items) > 2:
        description += f" and {len(items) - 2} more"
    budget = preview["rules"]["max_total"]
    budget_note = (
        f" That’s within the ₹{budget} spending limit." if budget is not None else ""
    )
    yield event(
        "reply",
        f"Your preview includes {description} from {items[0]['restaurant']}. The total is ₹{preview['total']} and estimated delivery is {preview['eta_minutes']} minutes.{budget_note} Shall I place the order?",
    )


@router.post("/api/chat")
async def chat(
    turn: Turn,
    request: Request,
    account=Depends(registered_account),
    credentials=Depends(HTTPBearer()),
):
    return stream_chat(turn, account["id"], credentials.credentials, app=request.app)


@router.post("/api/eval/chat")
async def eval_chat(
    turn: Turn,
    request: Request,
    uid=Depends(evaluation_user),
    credentials=Depends(HTTPBearer()),
):
    return stream_chat(turn, uid, credentials.credentials, app=request.app)


def stream_chat(turn: Turn, uid: str, token: str, *, app):
    async def stream():
        usage = []
        state = {}
        provider_error = False
        try:
            if turn.context:
                claim = jwt.decode(turn.context, secret + "-chat", algorithms=["HS256"])
                if claim["sub"] != uid:
                    raise Failure("Invalid conversation")
                state = claim["state"]
            async with connect(token, app=app) as session:
                try:
                    async for line in workflow(session, turn.text, state, usage, uid):
                        obj = json.loads(line[6:])
                        if obj["type"] == "reply":
                            for word in obj["data"].split(" "):
                                yield event("message_delta", word + " ")
                        else:
                            yield line
                except GeminiUnavailable as exc:
                    provider_error = True
                    yield event("error", str(exc))
                except Failure as exc:
                    yield event("error", str(exc))
        except Exception:
            state.pop("pending", None)
            yield event(
                "error",
                "Could not finish this request. Check your cart and order history before retrying.",
            )
        yield event(
            "done",
            dict(
                context=jwt.encode(
                    {"sub": uid, "state": state, "exp": int(time.time()) + 86400},
                    secret + "-chat",
                    algorithm="HS256",
                ),
                usage=usage,
                provider_error=provider_error,
                model=MODEL if os.getenv("GEMINI_API_KEY") else "local",
            ),
        )

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
