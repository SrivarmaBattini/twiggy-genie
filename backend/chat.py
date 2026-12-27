import json
import os
import re
import time
from typing import Annotated, Literal

import jwt
from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPBearer
from pydantic import Field, model_validator

from .auth import (
    evaluation_user,
    profile,
    registered_account,
    save_first_address,
    secret,
)
from .catalog import centers, dishes, places
from .client import connect
from .commerce import Rules, Search, Strict, tighten
from .planner import (
    CART_ACTIONS,
    QUANTITY_WORDS,
    MODEL,
    GeminiUnavailable,
    Plan,
    clears_chat_allergens,
    explicit_quantity_change,
    extract,
    invoke,
    is_browse_request,
    local,
    order_by_dish_id,
    order_reference,
    plan,
    quantified_dish_order,
    requested_action,
)

router = APIRouter()


class SearchAction(Strict):
    kind: Literal["search"]
    query: str = Field(min_length=1, max_length=1200)
    mode: Literal["search", "restaurants"] = "search"


class AddItemAction(Strict):
    kind: Literal["add_item"]
    dish_id: str = Field(pattern=r"^D\d{4}$")


class PreviewAction(Strict):
    kind: Literal["preview_cart"]


class ConfirmAction(Strict):
    kind: Literal["replace_cart", "keep_cart", "place_order"]
    cart_version: int = Field(ge=0)


ChatAction = Annotated[
    SearchAction | AddItemAction | PreviewAction | ConfirmAction,
    Field(discriminator="kind"),
]


class Turn(Strict):
    text: str | None = Field(default=None, min_length=1, max_length=1200)
    action: ChatAction | None = None
    context: str = ""

    @model_validator(mode="after")
    def one_input(self):
        if (self.text is None) == (self.action is None):
            raise ValueError("Send either a chat message or a button action.")
        return self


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
    if re.fullmatch(r"(?:D\d{4}|R\d{3})", target, re.IGNORECASE):
        entry = dishes.get(target.upper()) or places.get(target.upper())
        target = entry.name if entry else ""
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


def use_catalog_names(reply):
    def replace(match):
        identifier = match[0].upper()
        entry = dishes.get(identifier) or places.get(identifier)
        return entry.name if entry else match[0]

    return re.sub(r"\b(?:D\d{4}|R\d{3})\b", replace, reply, flags=re.IGNORECASE)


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
        r"^(?:what|if|can|could|would|should|find|show|browse|suggest|order|add|remove|make|track|cancel|preview)\b",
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


async def workflow(session, turn, state, usage, uid):
    outputs = {}
    action = turn.action
    text = action.query if isinstance(action, SearchAction) else turn.text or ""
    if isinstance(action, SearchAction):
        requested = action.mode
    elif isinstance(action, AddItemAction):
        requested = "order"
    elif isinstance(action, PreviewAction):
        requested = "preview"
    else:
        requested = requested_action(text)
    direct_order = (
        quantified_dish_order(text) if action is None and requested is None else None
    )
    tools = {tool.name: tool for tool in (await session.list_tools()).tools}
    allowed_writes = set()
    if requested in CART_ACTIONS or direct_order:
        allowed_writes.update(("add_to_cart", "preview_order"))
    elif requested == "preview":
        allowed_writes.add("preview_order")
    elif requested == "cancel":
        allowed_writes.add("cancel_order")

    async def call(name, **args):
        tool = tools.get(name)
        if tool is None:
            raise Failure("Required ordering tool unavailable.")
        if name not in allowed_writes and not (
            tool.annotations and tool.annotations.readOnlyHint
        ):
            raise Failure("Please ask explicitly before I change your cart or order.")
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
    offer = state.pop("cart_switch", None)
    if isinstance(action, ConfirmAction):
        expected_version = (
            state.get("preview_version")
            if action.kind == "place_order"
            else offer["version"]
            if offer
            else None
        )
        if action.cart_version != expected_version:
            raise Failure("That prompt has expired. Review your current cart first.")
    accepts_switch = isinstance(action, ConfirmAction) and action.kind == "replace_cart"
    if action is None and offer:
        switch_command = re.fullmatch(
            r"yes(?: please| replace (?:the |my )?cart)?|replace (?:the |my )?cart", t
        )
        selected_name = dishes[offer["dish_id"]].name.lower()
        accepts_switch = bool(switch_command or t == f"replace with {selected_name}")
    switch = offer if accepts_switch else None
    state.pop("budget_request", None)
    waiting_for_address = state.pop("address_request", None)
    confirms_order = isinstance(action, ConfirmAction) and action.kind == "place_order"
    if action is None:
        confirms_order = bool(
            re.fullmatch(
                r"(yes( please)?( (place|confirm)( it| the order| my order)?)?|confirm( order| again)?|place it|place the order|approve( again)?)",
                t,
            )
        )
    if not switch and confirms_order:
        if not pending:
            if waiting_for_address:
                state["address_request"] = waiting_for_address
                yield event("reply", ask_for_address(waiting_for_address))
                return
            raise Failure("Please preview your cart first.")
        allowed_writes.add("place_order")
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
    if (isinstance(action, ConfirmAction) and action.kind == "keep_cart") or (
        action is None and t in ["no", "never mind", "nevermind", "cancel preview"]
    ):
        yield event(
            "reply",
            "I kept your current cart."
            if offer
            else "Nothing placed. Your cart is unchanged.",
        )
        return
    if not switch and re.search(r"\bremove\b.+\band add\b", t):
        yield event(
            "reply",
            "Which dish should replace the cart? Click Add on that dish to see the replacement prompt.",
        )
        return
    account_profile = profile(uid)
    city = account_profile.city
    clear_allergens = clears_chat_allergens(text)
    if clear_allergens:
        state.get("rules", {}).pop("exclude_allergens", None)
    referenced_order = order_reference(text) if action is None else None
    for other_city in centers:
        if (
            referenced_order is None
            and other_city != city
            and re.search(
                r"\b(?:in|to|near)\s+" + re.escape(other_city.lower()) + r"\b", t
            )
        ):
            yield event(
                "reply",
                f"Your delivery city is {city}. To order in {other_city}, change your delivery city in Profile first.",
            )
            return
    entered_address = (
        delivery_address_answer(text)
        if waiting_for_address == city
        and requested is None
        and not is_browse_request(text)
        else None
    )
    if switch:
        allowed_writes.update(("add_to_cart", "preview_order"))
        q = Plan(
            action="order",
            query=switch["dish_id"],
            quantity=switch["quantity"],
            **switch["rules"],
        )
    elif referenced_order is not None:
        q = referenced_order
        if waiting_for_address:
            state["address_request"] = waiting_for_address
    elif entered_address is not None:
        if not 2 <= len(entered_address) <= 300 or not any(
            char.isalpha() for char in entered_address
        ):
            state["address_request"] = city
            yield event("reply", ask_for_address(city))
            return
        account_profile = save_first_address(uid, city, entered_address)
        yield event("delivery_address", account_profile.address)
        allowed_writes.add("preview_order")
        q = Plan(action="preview")
        text = "Preview cart"
    elif (
        waiting_for_address == city
        and requested is None
        and not is_browse_request(text)
        and not direct_order
    ):
        state["address_request"] = city
        yield event("reply", ask_for_address(city))
        return
    elif requested in {"preview", "cart", "track", "cancel"}:
        q = Plan(action=requested)
    elif requested == "menu" and (restaurant_id := re.search(r"\br\d{3}\b", t)):
        q = Plan(action="menu", restaurant_id=restaurant_id[0].upper(), **extract(text))
    elif isinstance(action, AddItemAction) or (
        requested == "order" and re.fullmatch(r"add d\d{4}", t)
    ):
        q = Plan(
            action="order",
            query=action.dish_id
            if isinstance(action, AddItemAction)
            else t.split()[1].upper(),
            quantity=state.get("quantity", 1),
        )
    elif requested == "update" and (quantity_change := explicit_quantity_change(text)):
        q = quantity_change
    elif requested == "order" and (id_order := order_by_dish_id(text)):
        q = id_order
    elif direct_order:
        q = direct_order
    else:
        model_context = dict(state, awaiting_confirmation=bool(pending))
        if os.getenv("GEMINI_API_KEY"):
            if requested in CART_ACTIONS:
                async for e in call("view_cart"):
                    yield e
                model_context["cart"] = outputs["view_cart"]
            model_context.update(
                profile=account_profile.model_dump(
                    exclude={"address", "lat", "lng", "budget"}
                ),
                tools={
                    name: {"description": tool.description, "schema": tool.inputSchema}
                    for name, tool in tools.items()
                    if name == "add_to_cart"
                    and name in allowed_writes
                    or (tool.annotations and tool.annotations.readOnlyHint)
                },
            )
        q = await plan(text, model_context, usage, requested)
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
    if a in ["cancel", "track"]:
        oid = (referenced_order.order_id if referenced_order else None) or state.get(
            "order_id"
        )
        if not oid:
            raise Failure("Which order ID do you mean?")
        name = a + "_order"
        async for e in call(name, order_id=oid):
            yield e
        order = outputs[name]
        state["order_id"] = order["order_id"]
        yield event("order", order)
        status = order["status"].replace("_", " ").lower()
        items = order["items"]
        description = ", ".join(
            f"{item['quantity']} × {item['name']}" for item in items[:2]
        )
        if len(items) > 2:
            description += f" and {len(items) - 2} more"
        yield event(
            "reply",
            f"Order #{order['order_id']} from {items[0]['restaurant']} is {status}. "
            f"It includes {description} and totals ₹{order['total']}.",
        )
        return

    if q.veg_type == "nonveg":
        if account_profile.diet != "nonveg":
            yield event(
                "reply",
                f"Your saved diet is {account_profile.diet}. Choose Non-veg in Profile to see non-vegetarian dishes.",
            )
            return
        state.get("rules", {}).pop("diet", None)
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
        if cart["items"] and not switch:
            current_item = cart["items"][0]
            selected = dishes.get(q.query.upper()) if a == "order" else None
            if (
                selected
                and selected.restaurant_id != current_item["restaurant_id"]
                and places[selected.restaurant_id].city == city
            ):
                restaurant = places[selected.restaurant_id].name
                state["cart_switch"] = {
                    "dish_id": selected.id,
                    "quantity": q.quantity,
                    "rules": limits.model_dump(),
                    "version": cart["version"],
                }
                yield event(
                    "unavailable",
                    "The cart already contains items from another restaurant.",
                )
                yield event("cart_switch_required", {"version": cart["version"]})
                yield event(
                    "reply",
                    f"{selected.name} is from {restaurant}. Your cart has items from "
                    f"{current_item['restaurant']}, and each cart can contain items from one restaurant. "
                    f"Would you like to replace the whole cart with {q.quantity} × {selected.name}?",
                )
                return
            q.restaurant_id = q.restaurant_id or current_item["restaurant_id"]
    state["rules"] = limits.model_dump()
    state["last"] = text
    if a in ["update", "remove", "replace"]:
        source = (
            re.split(r"\b(?:for|with)\b", t, maxsplit=1)[0] if a == "replace" else t
        )
        target = local(source).target
        matches = [
            i
            for i in cart["items"]
            if re.search(r"\b" + re.escape(i["id"].lower()) + r"\b", source)
            or i["name"].lower() in source
            or (target and target.lower() in i["name"].lower())
        ]
        if not matches and explicit_quantity_change(text) and len(cart["items"]) == 1:
            matches = cart["items"]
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
        if a == "update":
            qty = re.search(r"\b(?:to|it|that)\s+(\d+|one|two|three|four|five)\b", t)
            if not qty:
                raise Failure("What quantity should I set?")
            count = qty[1]
            q.quantity = int(count) if count.isdecimal() else QUANTITY_WORDS[count]
            if not 1 <= q.quantity <= 1000:
                raise Failure("Choose a quantity from 1 to 1,000.")
        if a == "replace":
            q.replace_id = dish_id
            q.quantity = old["quantity"]
            if "less spicy" in t:
                q.max_spice_level = old["spice_level"] - 1
            limits = tighten(limits, Rules(**cart["rules"]))
    if switch:
        dish_id = switch["dish_id"]
    elif a in ["search", "menu", "restaurants", "order", "replace"]:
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
            explanation = no_match_explanation(q, limits, city)
            if clear_allergens:
                explanation += " To change saved allergen exclusions, open Profile."
            yield event("reply", explanation)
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
            explanation = search_explanation(a, city, results, hits)
            if clear_allergens and account_profile.allergens:
                explanation += " I used the allergen exclusions saved in your Profile."
            yield event("reply", explanation)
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
        edit = {"operation": "add" if a == "order" else a}
        if switch:
            edit = {"operation": "replace_cart", "expected_version": switch["version"]}
        async for e in call(
            "add_to_cart",
            dish_id=dish_id,
            quantity=q.quantity,
            replace_id=q.replace_id,
            **edit,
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
                    async for line in workflow(session, turn, state, usage, uid):
                        obj = json.loads(line[6:])
                        if obj["type"] == "reply":
                            for word in use_catalog_names(obj["data"]).split(" "):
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
