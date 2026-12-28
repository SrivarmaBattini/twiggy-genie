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
    add_list,
    clear_cart_requested,
    clears_chat_allergens,
    explicit_quantity_change,
    extract,
    invoke,
    is_browse_request,
    local,
    menu_reference,
    named_dish_order,
    normalize_dish_variant,
    order_by_dish_id,
    order_reference,
    plan,
    quantified_dish_order,
    removal_request,
    repeat_add_quantity,
    requested_action,
)
from .replies import gemini_reply, reply_facts, template_reply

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
    if plan.any_queries:
        subject = "a match for " + " or ".join(f"“{name}”" for name in plan.any_queries)
    filters = []
    if rules.max_total:
        filters.append(f"a ₹{rules.max_total} cart limit")
    if rules.max_eta_minutes:
        filters.append(f"a {rules.max_eta_minutes}-minute delivery limit")
    if plan.min_eta_minutes:
        filters.append(
            f"an estimated delivery time of at least {plan.min_eta_minutes} minutes"
        )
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


def restaurant_matches(reference, city):
    name = " ".join(reference.casefold().split())
    name = name.removesuffix(" in " + city.casefold())
    if not name:
        return []
    local_restaurants = [
        restaurant for restaurant in places.values() if restaurant.city == city
    ]
    exact = [
        restaurant
        for restaurant in local_restaurants
        if name in {restaurant.id.casefold(), restaurant.name.casefold()}
    ]
    return exact or [
        restaurant
        for restaurant in local_restaurants
        if re.search(r"\b" + re.escape(name) + r"\b", restaurant.name.casefold())
    ]


def dish_variant(name):
    base, _, suffix = name.casefold().partition(" (")
    return base, suffix.removesuffix(")")


def offer_cart_switch(state, cart, additions, limits):
    first, *extra = additions
    restaurant = places[dishes[first["dish_id"]].restaurant_id].name
    state["cart_switch"] = {
        **first,
        "additional_items": extra,
        "rules": limits.model_dump(),
        "version": cart["version"],
    }
    first_name = dishes[first["dish_id"]].name
    source = (
        f"{first_name} is from {restaurant}."
        if not extra
        else f"All the requested dishes are available from {restaurant}."
    )
    description = ", ".join(
        f"{line['quantity']} × {dishes[line['dish_id']].name}" for line in additions
    )
    yield event("cart_update", cart)
    yield event("cart_switch_required", {"version": cart["version"]})
    yield event(
        "reply",
        f"{source} Your cart has items from {cart['items'][0]['restaurant']}, "
        f"and each cart can contain items from one restaurant. "
        f"Would you like to replace the whole cart with {description} or keep your current cart?",
    )


def match_restaurant_menus(options, current_restaurant, cart, budget):
    menus = []
    for hits, quantity in options:
        by_restaurant = {}
        for dish in sorted(hits, key=lambda item: (item["price"], -item["rating"])):
            by_restaurant.setdefault(dish["restaurant_id"], (dish, quantity))
        menus.append(by_restaurant)
    common = set.intersection(*(set(menu) for menu in menus))
    for restaurant_id in sorted(
        common, key=lambda rid: (rid != current_restaurant, rid)
    ):
        selection = [menu[restaurant_id] for menu in menus]
        total = sum(dish["price"] * quantity for dish, quantity in selection)
        if restaurant_id == current_restaurant:
            total += cart["total"]
        if budget is None or total <= budget:
            return restaurant_id, [
                {"dish_id": dish["id"], "quantity": quantity}
                for dish, quantity in selection
            ]
    return None, []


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
    variant_choices = state.pop("variant_choices", [])
    variant_reply = (
        re.fullmatch(r"(add\s+)?(?:the\s+)?(regular|large|special|combo)(?:\s+one)?", t)
        if action is None
        else None
    )
    repeat_count = (
        repeat_add_quantity(t) if action is None and requested == "order" else None
    )
    requested_items = add_list(text) if action is None and requested == "order" else []
    remaining_options = (
        re.fullmatch(
            r"add\s+(?:the\s+)?(?:other|remaining)\s+"
            r"(?:(\d+|one|two|three|four|five)\s+)?(?:(.+?)\s+)?"
            r"options?(?:\s+(?:as well|too|please))?",
            t,
        )
        if action is None and requested == "order"
        else None
    )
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
        accepts_switch = bool(
            switch_command
            or (
                not offer.get("additional_items")
                and t == f"replace with {selected_name}"
            )
        )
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
        action is None
        and (
            t in ["no", "never mind", "nevermind", "cancel preview"]
            or (
                offer
                and t in {"keep my cart", "keep the current cart", "keep current cart"}
            )
        )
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
    if action is None and clear_cart_requested(text):
        allowed_writes.add("add_to_cart")
        async for e in call("view_cart"):
            yield e
        cart = outputs["view_cart"]
        if cart["items"]:
            async for e in call(
                "add_to_cart", operation="clear_cart", expected_version=cart["version"]
            ):
                yield e
            cart = outputs["add_to_cart"]
        state.clear()
        yield event("cart_update", cart)
        yield event("reply", "Your cart is empty.")
        return
    account_profile = profile(uid)
    city = account_profile.city
    entity_choice = state.pop("entity_choice", None)
    entity_answer = (
        re.fullmatch(r"(?:show me\s+)?(?:the\s+)?(dishes|restaurants)(?:\s+please)?", t)
        if action is None
        else None
    )
    if entity_choice and entity_choice["city"] != city:
        entity_choice = None
    named_restaurant = None
    if action is None and requested in {None, "restaurants"}:
        subject = re.sub(
            r"^(?:(?:can|could|would) you\s+)?(?:please\s+)?"
            r"(?:(?:show|find)(?: me)?|tell me about|look up)\s+",
            "",
            t,
        )
        named_restaurant = next(
            (
                r
                for r in restaurant_matches(subject, city)
                if subject == r.name.casefold()
            ),
            None,
        )
    selected_variant = None
    if variant_reply and (variant_reply[1] or variant_choices):
        candidates = variant_choices or [
            option[0] for option in state.get("options", [])
        ]
        matches = [
            dishes[dish_id]
            for dish_id in candidates
            if dish_id in dishes
            and places[dishes[dish_id].restaurant_id].city == city
            and dish_variant(dishes[dish_id].name)[1] == variant_reply[2]
        ]
        if len(matches) != 1:
            state["variant_choices"] = variant_choices
            yield event(
                "reply",
                f"Which dish would you like in {variant_reply[2].title()}? "
                "Use its full name or select Add on the dish card.",
            )
            return
        selected_variant = matches[0].id
        requested = "order"
        allowed_writes.update(("add_to_cart", "preview_order"))
    named_order = (
        named_dish_order(text)
        if action is None and requested == "order" and not selected_variant
        else None
    )
    menu_choices = state.pop("menu_choices", [])
    menu_reference_text = menu_reference(text) if requested == "menu" else ""
    if action is None and requested is None and menu_choices:
        matches = restaurant_matches(t, city)
        if any(restaurant.id in menu_choices for restaurant in matches):
            requested, menu_reference_text = "menu", t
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
        and not named_restaurant
        and not (entity_choice and entity_answer)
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
        and not named_restaurant
        and not (entity_choice and entity_answer)
    ):
        state["address_request"] = city
        yield event("reply", ask_for_address(city))
        return
    elif requested in {"preview", "cart", "track", "cancel", "remove"}:
        q = Plan(action=requested)
    elif requested == "menu":
        q = Plan(action="menu", restaurant_name=menu_reference_text, **extract(text))
    elif entity_choice and entity_answer:
        restaurants = entity_answer[1] == "restaurants"
        q = Plan(
            **{
                **entity_choice,
                "action": "restaurants" if restaurants else "search",
                "query_scope": "restaurant" if restaurants else "dish",
            }
        )
    elif named_restaurant:
        q = Plan(action="restaurants", restaurant_id=named_restaurant.id)
    elif remaining_options:
        q = Plan(action="order")
    elif requested_items:
        if len(requested_items) > 10:
            raise Failure("Please add up to 10 dishes per message.")
        if any(not name or not 1 <= count <= 1000 for name, count in requested_items):
            raise Failure(
                "Please include a dish name and a quantity from 1 to 1,000 for each dish."
            )
        q = Plan(action="order", **extract(text))
    elif repeat_count is not None:
        if not 1 <= repeat_count <= 1000:
            raise Failure("Choose a quantity from 1 to 1,000.")
        q = Plan(action="order", quantity=repeat_count)
    elif (
        selected_variant
        or isinstance(action, AddItemAction)
        or (requested == "order" and re.fullmatch(r"add d\d{4}", t))
    ):
        q = Plan(
            action="order",
            query=selected_variant
            or (
                action.dish_id
                if isinstance(action, AddItemAction)
                else t.split()[1].upper()
            ),
            quantity=state.get("quantity", 1)
            if (selected_variant or isinstance(action, AddItemAction))
            else 1,
        )
    elif named_order:
        q, _ = named_order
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
    if q.min_eta_minutes is not None:
        state.get("rules", {}).pop("max_eta_minutes", None)
    limits = tighten(Rules(**state.get("rules", {})), q)
    current_restaurant = ""
    requested_restaurant = q.restaurant_id
    additional_items = []
    remove_quantity = None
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
            current_restaurant = current_item["restaurant_id"]
            selected = dishes.get(q.query.upper()) if a == "order" else None
            if (
                selected
                and selected.restaurant_id != current_item["restaurant_id"]
                and places[selected.restaurant_id].city == city
            ):
                for e in offer_cart_switch(
                    state,
                    cart,
                    [{"dish_id": selected.id, "quantity": q.quantity}],
                    limits,
                ):
                    yield e
                return
            if not q.restaurant_name:
                q.restaurant_id = q.restaurant_id or current_restaurant
    state["rules"] = limits.model_dump()
    state["last"] = text
    if remaining_options:
        in_cart = {dish_variant(item["name"]) for item in cart["items"]}
        name = remaining_options[2]
        requested_items = [
            (dish_id, 1)
            for dish_id in variant_choices
            if dish_id in dishes
            and places[dishes[dish_id].restaurant_id].city == city
            and (not name or dish_variant(dishes[dish_id].name)[0] == name)
            and dish_variant(dishes[dish_id].name) not in in_cart
        ]
        raw_count = remaining_options[1]
        count = (
            int(raw_count)
            if raw_count and raw_count.isdecimal()
            else QUANTITY_WORDS.get(raw_count)
        )
        if not requested_items or (count is not None and count != len(requested_items)):
            state["variant_choices"] = variant_choices
            yield event(
                "reply",
                "Which options would you like to add? Tell me their names and sizes, or ask me to show the available options again.",
            )
            return
    if a in ["update", "remove", "replace"]:
        source = (
            re.split(r"\b(?:for|with)\b", t, maxsplit=1)[0] if a == "replace" else t
        )
        target = local(source).target
        remove_name, remove_quantity = (
            removal_request(text) if a == "remove" else ("", None)
        )
        plain_only = remove_name.startswith(("plain ", "original "))
        if plain_only:
            remove_name = remove_name.split(" ", 1)[1]
        key = remove_name or target
        exact = [
            i
            for i in cart["items"]
            if re.search(r"\b" + re.escape(i["id"].lower()) + r"\b", source)
            or key == i["name"].casefold()
        ]
        matches = exact
        if not matches and not plain_only and " (" not in key:
            matches = [
                i
                for i in cart["items"]
                if re.search(r"\b" + re.escape(i["name"].casefold()) + r"\b", source)
                or (key and set(key.split()) <= set(dish_variant(i["name"])[0].split()))
            ]
        if not matches and explicit_quantity_change(text) and len(cart["items"]) == 1:
            matches = cart["items"]
        if len(matches) != 1:
            if len(matches) > 1:
                options = ", ".join(dict.fromkeys(item["name"] for item in matches))
                yield event(
                    "reply",
                    f"Which cart item did you mean? Your matching options are {options}.",
                )
                return
            reason = (
                "Your cart is empty."
                if not cart["items"]
                else "I couldn't identify the item to change."
            )
            yield event("reply", f"{reason} Which dish did you mean?")
            return
        old = matches[0]
        dish_id = old["id"]
        if a == "remove" and remove_quantity is not None:
            if not 1 <= remove_quantity <= old["quantity"]:
                yield event(
                    "reply",
                    f"Your cart has {old['quantity']} × {old['name']}. How many would you like to remove?",
                )
                return
            if remove_quantity < old["quantity"]:
                a = "update"
                q.quantity = old["quantity"] - remove_quantity
        if a == "update" and remove_quantity is None:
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
        additional_items = switch.get("additional_items", [])
    elif requested_items:
        options = []
        for name, quantity in requested_items:
            target = re.split(r"\s+from\s+", name, maxsplit=1, flags=re.IGNORECASE)
            dish_name = normalize_dish_variant(target[0])
            restaurant_name = target[1] if len(target) == 2 else ""
            async for e in call(
                "search_restaurants",
                city=city,
                query=dish_name,
                restaurant_name=restaurant_name,
                veg_type=q.veg_type,
                min_spice_level=q.min_spice_level,
                max_spice_level=q.max_spice_level,
                min_eta_minutes=q.min_eta_minutes,
                quantity=quantity,
                for_new_cart=True,
                limit=25,
                **limits.model_dump(),
            ):
                yield e
            dish_key = dish_name.casefold()
            hits = [
                item
                for item in outputs["search_restaurants"]["dishes"]
                if dish_key
                in {
                    item["id"].casefold(),
                    item["name"].casefold(),
                    item["name"].casefold().partition(" (")[0],
                }
            ]
            if not hits:
                yield event(
                    "reply",
                    f"I couldn't find an eligible match for {dish_name} in {city}. Please check the dish name or choose another item.",
                )
                return
            options.append((hits, quantity))
        budget = tighten(limits, Rules(**cart["rules"])).max_total
        restaurant_id, additions = match_restaurant_menus(
            options, current_restaurant, cart, budget
        )
        if not additions:
            available = "; ".join(
                f"{hits[0]['name']} from {hits[0]['restaurant']}" for hits, _ in options
            )
            budget_note = f" within your ₹{budget} limit" if budget is not None else ""
            yield event(
                "reply",
                f"I couldn't find one restaurant that can fill this request{budget_note}. "
                f"Available options include {available}. Which restaurant would you like to order from? "
                "Tell me which dish to add from it.",
            )
            return
        if current_restaurant and current_restaurant != restaurant_id:
            for e in offer_cart_switch(state, cart, additions, limits):
                yield e
            return
        first, *additional_items = additions
        dish_id = first["dish_id"]
        q.quantity = first["quantity"]
    elif repeat_count is not None:
        last_added = state.get("last_added_dish_id")
        matches = [item for item in cart["items"] if item["id"] == last_added]
        if last_added is None and len(cart["items"]) == 1:
            matches = cart["items"]
        if not matches:
            reply = (
                "Which dish would you like me to add more of?"
                if cart["items"]
                else "Your cart is empty. Which dish would you like to add?"
            )
            yield event("reply", reply)
            return
        dish_id = matches[0]["id"]
    elif a in ["search", "menu", "restaurants", "order", "replace"]:
        q.city = city
        name = "get_menu" if a == "menu" else "search_restaurants"
        if requested == "search":
            q.query_scope = "dish"
        if a == "menu":
            reference = q.restaurant_name or q.restaurant_id or q.query
            if reference:
                matches = restaurant_matches(reference, city)
                if not matches:
                    yield event(
                        "reply",
                        f"I couldn't find a restaurant called “{reference}” in {city}. Try the restaurant's full name or ask to see restaurants in {city}.",
                    )
                    return
                if len(matches) > 1:
                    matches = matches[:8]
                    state["menu_choices"] = [restaurant.id for restaurant in matches]
                    yield event(
                        "restaurants",
                        [restaurant.model_dump() for restaurant in matches],
                    )
                    names = ", ".join(restaurant.name for restaurant in matches)
                    yield event(
                        "reply",
                        f"I found several restaurants matching “{reference}” in {city}. Which menu would you like to see? {names}.",
                    )
                    return
                q.restaurant_id = matches[0].id
                q.restaurant_name = ""
                if q.query == reference:
                    q.query = ""
            else:
                previous = places.get(state.get("restaurant_id", ""))
                if previous is None or previous.city != city:
                    async for e in call("view_cart"):
                        yield e
                    cart_items = outputs["view_cart"]["items"]
                    if not cart_items:
                        yield event(
                            "reply",
                            f"Which restaurant in {city} would you like to see the menu for?",
                        )
                        return
                    previous = places[cart_items[0]["restaurant_id"]]
                q.restaurant_id = previous.id
        args = q.model_dump(include=set(Search.model_fields), exclude_defaults=True)
        args.update(limits.model_dump())
        if (
            a == "order"
            and current_restaurant
            and (
                (requested_restaurant and requested_restaurant != current_restaurant)
                or (
                    q.restaurant_name
                    and q.restaurant_name.casefold()
                    not in places[current_restaurant].name.casefold()
                )
            )
        ):
            args["for_new_cart"] = True
        async for e in call(name, **args):
            yield e
        results = outputs[name]
        hits = [i for i in results["dishes"] if i["id"] != q.replace_id]
        if (
            a in {"search", "restaurants"}
            and requested is None
            and q.query
            and q.query_scope == "any"
            and not (q.restaurant_id or q.restaurant_name)
            and results["restaurant_name_matches"]
        ):
            if results["dish_name_match"]:
                state["entity_choice"] = q.model_dump()
                state.pop("restaurant_id", None)
                query = q.query.casefold()
                dish_hits = [item for item in hits if query in item["name"].casefold()]
                if dish_hits:
                    yield event("dishes", dish_hits)
                yield event("restaurants", results["restaurant_name_matches"])
                yield event(
                    "reply",
                    {
                        "template": f"“{q.query}” matches both dish names and restaurant names in {city}. Would you like to see dishes or restaurants?",
                    },
                )
                return
            a = "restaurants"
            results["restaurants"] = results["restaurant_name_matches"]
        if (
            not hits
            and a == "order"
            and current_restaurant
            and not requested_restaurant
            and not q.restaurant_name
            and q.query
        ):
            args.update(restaurant_id="", for_new_cart=True)
            async for e in call(name, **args):
                yield e
            hits = [
                item
                for item in outputs[name]["dishes"]
                if item["restaurant_id"] != current_restaurant
            ]
        if not hits:
            yield event("unavailable", "No eligible match for those constraints.")
            explanation = no_match_explanation(q, limits, city)
            if clear_allergens:
                explanation += " To change saved allergen exclusions, open Profile."
            yield event("reply", explanation)
            return
        if named_order:
            wanted_name = q.query.casefold()
            _, exact_name_requested = named_order
            variants = {}
            for item in hits:
                base, variant = dish_variant(item["name"])
                if item["name"].casefold() == wanted_name or (
                    not exact_name_requested and base == wanted_name
                ):
                    variants.setdefault(variant, item)
            hits = list(variants.values())
            if not hits:
                yield event("reply", no_match_explanation(q, limits, city))
                return
            if len(hits) > 1 or hits[0]["name"].casefold() != wanted_name:
                state["quantity"] = q.quantity
                state["variant_choices"] = [item["id"] for item in hits]
                state["options"] = [
                    (i["id"], i["name"], i["restaurant_id"]) for i in hits
                ]
                yield event("dishes", hits)
                name = hits[0]["name"].partition(" (")[0]
                yield event(
                    "reply",
                    f"Which {name} option would you like? Choose an option below or tell me the size.",
                )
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
            diet = tighten(Rules(diet=account_profile.diet), limits).diet
            diet_labels = {
                "veg": "vegetarian",
                "egg": "egg",
                "eggetarian": "vegetarian or egg",
                "jain": "Jain",
            }
            dish_type = (
                "non-vegetarian"
                if q.veg_type == "nonveg"
                else diet_labels.get(q.veg_type)
            )
            examples = (
                [
                    {
                        "restaurant": r["name"],
                        "cuisine": r["cuisine"],
                        "rating": r["rating"],
                    }
                    for r in results["restaurants"][:3]
                ]
                if a == "restaurants"
                else [
                    {
                        "dish": item["name"],
                        "restaurant": item["restaurant"],
                        "dish_type": "non-vegetarian"
                        if item["veg_type"] == "nonveg"
                        else diet_labels[item["veg_type"]],
                        "price": f"₹{item['price']}",
                        **(
                            {"estimated_minutes": item["eta_minutes"]}
                            if a == "search"
                            else {}
                        ),
                        "spice_level": item["spice_level"],
                        "rating": item["rating"],
                    }
                    for item in hits[:3]
                ]
            )
            yield event(
                "reply",
                {
                    "template": explanation,
                    "browse": {
                        "request": text,
                        "operation": a,
                        "city": city,
                        "match_count": len(results["restaurants"])
                        if a == "restaurants"
                        else len(hits),
                        "filters": {
                            "dietary_restriction": diet_labels.get(diet),
                            "dish_type": dish_type,
                            "max_total": f"₹{limits.max_total}"
                            if limits.max_total
                            else None,
                            "dish_rating_cutoff": f"{q.min_rating:.12g}"
                            if q.min_rating
                            else None,
                            "min_spice_level": q.min_spice_level or None,
                            "used_saved_allergen_exclusions": bool(
                                clear_allergens and account_profile.allergens
                            ),
                        },
                        "examples": examples,
                    },
                },
            )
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
        if (
            a == "order"
            and current_restaurant
            and dishes[dish_id].restaurant_id != current_restaurant
        ):
            for e in offer_cart_switch(
                state, cart, [{"dish_id": dish_id, "quantity": q.quantity}], limits
            ):
                yield e
            return
    if a in ["order", "replace", "update", "remove"]:
        edit = {"operation": "add" if a == "order" else a}
        if switch:
            edit = {"operation": "replace_cart", "expected_version": switch["version"]}
        else:
            edit["expected_version"] = cart["version"]
        if additional_items:
            edit["additional_items"] = additional_items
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
        if a == "order" and dish_id in variant_choices:
            state["variant_choices"] = variant_choices
        if additional_items:
            state.pop("last_added_dish_id", None)
        elif a == "order":
            state["last_added_dish_id"] = dish_id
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
        use_gemini = (
            os.getenv("GENIE_REPLY_MODE", "gemini").strip().lower() != "template"
        )
        reply_source = None
        reply_ms = None
        outcome = {}

        async def render(payload):
            nonlocal provider_error, reply_source, reply_ms
            started = time.perf_counter()
            facts = payload.get("browse") if isinstance(payload, dict) else None
            verified = template_reply(
                payload["template"] if isinstance(payload, dict) else payload
            )
            if use_gemini:
                try:
                    reply = await gemini_reply(
                        verified, usage, browse=facts, outcome=outcome
                    )
                except (GeminiUnavailable, ValueError):
                    reply = None
                source = "gemini" if reply else None
            else:
                reply, source = verified, "template"
            reply_source = source
            reply_ms = round((time.perf_counter() - started) * 1000, 1)
            if not reply:
                provider_error = True
                return
            for word in reply.split(" "):
                yield event("message_delta", word + " ")

        try:
            if use_gemini and not os.getenv("GEMINI_API_KEY"):
                raise GeminiUnavailable("Add a Gemini API key to enable chat replies.")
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
                            async for chunk in render(obj["data"]):
                                yield chunk
                        else:
                            kind, data = obj["type"], obj["data"]
                            if use_gemini and kind in {
                                "dishes",
                                "restaurants",
                                "cart_update",
                                "confirmation_required",
                                "order_placed",
                                "order",
                                "cart_switch_required",
                                "unavailable",
                            }:
                                outcome[kind] = reply_facts(kind, data)
                            yield line
                except GeminiUnavailable:
                    provider_error = True
                except Failure as exc:
                    if use_gemini:
                        async for chunk in render(str(exc)):
                            yield chunk
                    else:
                        yield event("error", str(exc))
        except GeminiUnavailable as exc:
            provider_error = True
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
                reply_source=reply_source,
                reply_ms=reply_ms,
                model=MODEL if os.getenv("GEMINI_API_KEY") else "local",
            ),
        )

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
