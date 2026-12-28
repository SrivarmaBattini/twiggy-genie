import os
from contextvars import ContextVar
from inspect import Parameter, Signature

from fastapi import Depends, HTTPException
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.responses import JSONResponse

from . import oauth
from .auth import current, identify
from .commerce import (
    Cart,
    Edit,
    Lookup,
    Menu,
    Order,
    Place,
    Placement,
    Preview,
    Results,
    Search,
    Strict,
    execute,
    history,
)

mcp = FastMCP(
    "Twiggy Genie",
    stateless_http=True,
    json_response=True,
    streamable_http_path="/mcp",
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[
            "localhost:*",
            "127.0.0.1:*",
            "[::1]:*",
            *(
                host.strip()
                for host in os.getenv("MCP_HOSTS", "").split(",")
                if host.strip()
            ),
            *(
                os.environ[key]
                for key in ("VERCEL_URL", "VERCEL_PROJECT_PRODUCTION_URL")
                if os.getenv(key)
            ),
        ],
        allowed_origins=os.getenv(
            "FRONTEND_ORIGIN", "http://localhost:5173,http://127.0.0.1:5173"
        ).split(","),
    ),
)
identity = ContextVar("authenticated_user")
actions = {
    "search_restaurants": (
        Search,
        Results,
        "Find open restaurants and eligible dishes. Query matches a name, cuisine or ID. Set max_total for the entire cart.",
    ),
    "get_menu": (
        Menu,
        Results,
        "Eligible menu by original restaurant ID, filtered by profile and remaining budget.",
    ),
    "add_to_cart": (
        Edit,
        Cart,
        "Add, update absolute quantity, remove, or replace replace_id with dish_id. "
        "To add multiple dishes atomically, send additional_items and expected_version from view_cart. "
        "Use clear_cart with expected_version from view_cart when the user explicitly asks to empty the cart. "
        "Use replace_cart only after the user agrees to replace the whole cart, and send expected_version from view_cart.",
    ),
    "view_cart": (Strict, Cart, "Read current cart, constraints, total and ETA."),
    "preview_order": (
        Strict,
        Preview,
        "Validate and preview cart. Show details and obtain explicit consent before placing.",
    ),
    "place_order": (
        Place,
        Placement,
        "Only after approval, use latest confirmation_id. If challenged ask again, then resubmit with approval_id.",
    ),
    "track_order": (Lookup, Order, "Retrieve your simulated order and status."),
    "cancel_order": (Lookup, Order, "Cancel your order before dispatch."),
}


class Authenticate:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"].rstrip("/") != "/mcp":
            return await self.app(scope, receive, send)
        scheme, _, token = (
            dict(scope["headers"])
            .get(b"authorization", b"")
            .decode("latin1")
            .partition(" ")
        )
        try:
            if scheme.lower() != "bearer":
                raise HTTPException(401)
            if token.startswith(oauth.ACCESS_PREFIX):
                uid = await oauth.identify_access(token)
            else:
                uid = identify(token)
            key = identity.set(uid)
        except HTTPException:
            return await JSONResponse(
                {"detail": "Bearer token required"},
                401,
                headers={
                    "WWW-Authenticate": oauth.challenge(invalid_token=bool(token))
                },
            )(scope, receive, send)
        try:
            await self.app(scope, receive, send)
        finally:
            identity.reset(key)


def register(app, name, model, result, description):
    # Flatten Pydantic fields so MCP clients send dish_id directly.
    def tool(**kw):
        return execute(identity.get(), name, model(**kw))

    tool.__signature__ = Signature(
        [
            Parameter(
                k,
                Parameter.KEYWORD_ONLY,
                annotation=f.rebuild_annotation(),
                default=Parameter.empty if f.is_required() else f.default,
            )
            for k, f in model.model_fields.items()
        ],
        return_annotation=result,
    )
    tool.__annotations__ = {
        **{k: f.rebuild_annotation() for k, f in model.model_fields.items()},
        "return": result,
    }
    mcp.add_tool(
        tool,
        name=name,
        description=description,
        structured_output=True,
        annotations=ToolAnnotations(
            readOnlyHint=name
            in {"search_restaurants", "get_menu", "view_cart", "track_order"},
        ),
        meta={"securitySchemes": [{"type": "oauth2", "scopes": [oauth.SCOPE]}]},
    )

    def endpoint(body: model, uid=Depends(current)):
        return execute(uid, name, body)

    app.post("/api/" + name, name=name, response_model=result)(endpoint)


def bind(app):
    for name, args in actions.items():
        register(app, name, *args)

    @app.get("/api/orders")
    def orders(uid=Depends(current)):
        return history(uid)

    app.router.routes.extend(mcp.streamable_http_app().routes)
