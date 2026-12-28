import hashlib
import hmac
import json
import os
import re
import secrets
import time
from html import escape

from fastapi import HTTPException
from mcp.server.auth.handlers.metadata import MetadataHandler
from mcp.server.auth.handlers.token import TokenHandler
from mcp.server.auth.middleware.client_auth import (
    AuthenticationError,
    ClientAuthenticator,
)
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.server.auth.routes import (
    build_metadata,
    cors_middleware,
    create_auth_routes,
    create_protected_resource_routes,
)
from mcp.server.auth.settings import ClientRegistrationOptions, RevocationOptions
from mcp.server.transport_security import RequestBodyLimitMiddleware
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyHttpUrl, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route, request_response

from .auth import Login, authenticate, session_version
from .database import db

SCOPE = "twiggy:mcp"
SCOPES = [SCOPE, "offline_access"]
ACCESS_PREFIX = "twiggy_access_"
ACCESS_SECONDS = 3600
REFRESH_SECONDS = 30 * 24 * 3600
CONSENT_SECONDS = 600
COOKIE = "twiggy_oauth_csrf"
SAFE_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; "
        "form-action 'self' https://chatgpt.com; frame-ancestors 'none'; base-uri 'none'"
    ),
}
CHATGPT_CALLBACK = re.compile(
    r"https://chatgpt\.com/(?:connector_platform_oauth_redirect|connector/oauth/[A-Za-z0-9_-]+)"
)
FLOW_ID = re.compile(r"[A-Za-z0-9_-]{43}")
PKCE_VERIFIER = re.compile(r"[A-Za-z0-9._~-]{43,128}")


def issuer():
    value = os.getenv("MCP_OAUTH_ISSUER")
    hostname = os.getenv("VERCEL_PROJECT_PRODUCTION_URL")
    default = f"https://{hostname}" if hostname else "http://localhost:8000"
    url = AnyHttpUrl(value or default)
    if (
        url.path not in (None, "/")
        or url.query
        or url.fragment
        or url.username is not None
    ):
        raise ValueError("MCP_OAUTH_ISSUER must be a backend origin")
    return str(url).rstrip("/")


def resource():
    return issuer() + "/mcp"


def challenge(invalid_token=False):
    metadata = issuer() + "/.well-known/oauth-protected-resource/mcp"
    header = f'Bearer resource_metadata="{metadata}", scope="{SCOPE}"'
    return header + ', error="invalid_token"' if invalid_token else header


def fingerprint(value):
    return hashlib.sha256(value.encode()).hexdigest()


def save(connection, kind, key, payload, expires=None, family=None):
    connection.execute(
        "INSERT INTO oauth_records(kind,key,payload,expires,family) VALUES (?,?,?,?,?)",
        (kind, fingerprint(key), json.dumps(payload), expires, family),
    )


def load(connection, kind, key, *, consume=False):
    condition = "WHERE kind=? AND key=? AND (expires IS NULL OR expires>?)"
    query = (
        "DELETE FROM oauth_records " + condition + " RETURNING payload"
        if consume
        else "SELECT payload FROM oauth_records " + condition
    )
    row = connection.execute(
        query, (kind, fingerprint(key), int(time.time()))
    ).fetchone()
    return json.loads(row["payload"]) if row else None


def load_current_grant(connection, kind, key, *, consume=False):
    data = load(connection, kind, key, consume=consume)
    if data and data.pop("session_version", 0) == session_version(
        connection, data["subject"]
    ):
        return data
    return None


class GrantRefresh(RefreshToken):
    family: str


class GrantAccess(AccessToken):
    family: str


def issue_tokens(connection, client_id, uid, scopes, family, deadline):
    now = int(time.time())
    access = ACCESS_PREFIX + secrets.token_urlsafe(32)
    refresh = secrets.token_urlsafe(32)
    payload = {
        "client_id": client_id,
        "subject": uid,
        "scopes": scopes,
        "resource": resource(),
        "family": family,
        "session_version": session_version(connection, uid),
    }
    save(
        connection,
        "access",
        access,
        {**payload, "expires_at": now + ACCESS_SECONDS},
        now + ACCESS_SECONDS,
        family,
    )
    save(
        connection,
        "refresh",
        refresh,
        {**payload, "expires_at": deadline},
        deadline,
        family,
    )
    return OAuthToken(
        access_token=access,
        refresh_token=refresh,
        expires_in=ACCESS_SECONDS,
        scope=" ".join(scopes),
    )


class Provider:
    async def get_client(self, client_id):
        with db() as conn:
            client = load(conn, "client", client_id)
        return OAuthClientInformationFull.model_validate(client) if client else None

    async def register_client(self, client):
        redirects = client.redirect_uris or []
        if not redirects or any(
            not CHATGPT_CALLBACK.fullmatch(str(uri)) for uri in redirects
        ):
            raise RegistrationError(
                "invalid_redirect_uri", "Use a ChatGPT OAuth callback URL."
            )
        with db() as conn:
            save(conn, "client", client.client_id, client.model_dump(mode="json"))

    async def authorize(self, client, params):
        if params.resource not in (None, resource()) or not re.fullmatch(
            r"[A-Za-z0-9_-]{43}", params.code_challenge
        ):
            raise AuthorizeError(
                "invalid_request", "Use PKCE S256 and the Twiggy Genie MCP resource."
            )
        scopes = (
            params.scopes
            if params.scopes is not None
            else (client.scope or SCOPE).split()
        )
        if SCOPE not in scopes:
            raise AuthorizeError("invalid_scope", "The twiggy:mcp scope is required.")
        flow = secrets.token_urlsafe(32)
        with db() as conn:
            conn.execute(
                "DELETE FROM oauth_records WHERE expires <= ?", (int(time.time()),)
            )
            save(
                conn,
                "consent",
                flow,
                {
                    "client_id": client.client_id,
                    **params.model_dump(mode="json"),
                    "scopes": scopes,
                },
                int(time.time()) + CONSENT_SECONDS,
            )
        return f"{issuer()}/oauth/connect/{flow}"

    async def load_authorization_code(self, client, authorization_code):
        with db() as conn:
            data = load_current_grant(conn, "code", authorization_code)
        return AuthorizationCode(code=authorization_code, **data) if data else None

    async def exchange_authorization_code(self, client, authorization_code):
        with db(lock_user=authorization_code.subject) as conn:
            if not load_current_grant(
                conn, "code", authorization_code.code, consume=True
            ):
                raise TokenError(
                    "invalid_grant",
                    "This authorization code was already used or expired.",
                )
            return issue_tokens(
                conn,
                client.client_id,
                authorization_code.subject,
                authorization_code.scopes,
                secrets.token_urlsafe(32),
                int(time.time()) + REFRESH_SECONDS,
            )

    async def load_refresh_token(self, client, refresh_token):
        with db() as conn:
            data = load_current_grant(conn, "refresh", refresh_token)
        return (
            GrantRefresh(token=refresh_token, **data)
            if data and data["client_id"] == client.client_id
            else None
        )

    async def exchange_refresh_token(self, client, refresh_token, scopes):
        if SCOPE not in scopes or refresh_token.resource != resource():
            raise TokenError("invalid_scope", "The twiggy:mcp scope is required.")
        with db(lock_user=refresh_token.subject) as conn:
            if not load_current_grant(
                conn, "refresh", refresh_token.token, consume=True
            ):
                raise TokenError(
                    "invalid_grant", "This refresh token was already used or expired."
                )
            conn.execute(
                "DELETE FROM oauth_records WHERE family=?", (refresh_token.family,)
            )
            return issue_tokens(
                conn,
                client.client_id,
                refresh_token.subject,
                scopes,
                refresh_token.family,
                refresh_token.expires_at,
            )

    async def load_access_token(self, token):
        with db() as conn:
            data = load_current_grant(conn, "access", token)
        return GrantAccess(token=token, **data) if data else None

    async def revoke_token(self, token):
        with db(lock_user=token.subject) as conn:
            conn.execute("DELETE FROM oauth_records WHERE family=?", (token.family,))


provider = Provider()
client_auth = ClientAuthenticator(provider)


async def identify_access(token):
    grant = await provider.load_access_token(token)
    if grant and grant.resource == resource() and SCOPE in grant.scopes:
        return grant.subject
    raise HTTPException(401, "Invalid OAuth access token")


def consent_page(message, flow=None, csrf=None, *, status=200):
    form = ""
    if flow:
        form = f"""
        <form method="post" action="/oauth/connect/{flow}">
          <input type="hidden" name="csrf" value="{csrf}">
          <label>Email <input name="email" type="email" autocomplete="username" maxlength="254" required></label>
          <label>Password <input name="password" type="password" autocomplete="current-password" maxlength="128" required></label>
          <button>Sign in and connect</button>
          <button name="deny" value="1" formnovalidate>Cancel</button>
        </form>"""
    return HTMLResponse(
        f"""<!doctype html><html lang="en"><meta charset="utf-8">
        <meta name="viewport" content="width=device-width,initial-scale=1">
        <title>Connect Twiggy Genie</title>
        <style>
        body{{font:1rem/1.5 system-ui;background:#fff7ed;color:#1c1917;margin:0;padding:24px}}
        main{{max-width:28rem;margin:8vh auto;padding:24px;background:#fff;border:1px solid #e7e5e4;border-radius:16px}}
        label{{display:block;margin:10px 0}}input:not([type=hidden]){{box-sizing:border-box;display:block;width:100%;padding:10px;font:inherit}}
        button{{padding:9px 14px;margin:6px 4px 0 0;font:inherit}}
        button:first-of-type{{background:#c2410c;color:#fff;border:1px solid #c2410c;border-radius:6px}}
        </style><main><h1>Connect Twiggy Genie to ChatGPT</h1><p>{escape(message)}</p>{form}</main></html>""",
        status_code=status,
        headers=SAFE_HEADERS,
    )


async def consent(request):
    flow = request.path_params["flow"]
    if not FLOW_ID.fullmatch(flow):
        return consent_page("Start a new connection in ChatGPT.", status=400)
    with db() as conn:
        pending = load(conn, "consent", flow)
    if not pending:
        return consent_page(
            "This request expired. Start a new connection in ChatGPT.", status=400
        )
    path = f"/oauth/connect/{flow}"
    if request.method == "GET":
        csrf = secrets.token_urlsafe(32)
        page = consent_page(
            "Allow ChatGPT to browse Twiggy menus, manage your cart, and manage simulated orders using your account.",
            flow,
            csrf,
        )
        page.set_cookie(
            COOKIE,
            csrf,
            max_age=CONSENT_SECONDS,
            path=path,
            httponly=True,
            secure=issuer().startswith("https://"),
            samesite="lax",
        )
        return page

    form = await request.form()
    csrf = request.cookies.get(COOKIE, "")
    supplied = form.get("csrf")
    if (
        not isinstance(supplied, str)
        or not FLOW_ID.fullmatch(csrf)
        or not FLOW_ID.fullmatch(supplied)
        or not hmac.compare_digest(csrf, supplied)
    ):
        return consent_page(
            "This request could not be verified. Start again in ChatGPT.", status=400
        )
    with db() as conn:
        pending = load(conn, "consent", flow, consume=True)
    if not pending:
        return consent_page(
            "This request has already been used. Start again in ChatGPT.", status=400
        )
    if form.get("deny") == "1":
        result = {"error": "access_denied"}
    else:
        try:
            credentials = Login(email=form.get("email"), password=form.get("password"))
            uid, version = await run_in_threadpool(authenticate, credentials)
        except (ValidationError, HTTPException):
            return consent_page(
                "Sign-in failed. Start the connection again and check your Twiggy email and password.",
                status=401,
            )
        code = secrets.token_urlsafe(32)
        expiry = int(time.time()) + 120
        code_data = {
            key: pending[key]
            for key in (
                "client_id",
                "scopes",
                "code_challenge",
                "redirect_uri",
                "redirect_uri_provided_explicitly",
            )
        }
        with db() as conn:
            save(
                conn,
                "code",
                code,
                {
                    **code_data,
                    "expires_at": expiry,
                    "resource": resource(),
                    "subject": uid,
                    "session_version": version,
                },
                expiry,
            )
        result = {"code": code}
    response = RedirectResponse(
        construct_redirect_uri(
            pending["redirect_uri"], state=pending["state"], **result
        ),
        status_code=303,
        headers=SAFE_HEADERS,
    )
    response.delete_cookie(COOKIE, path=path)
    return response


class ResourceTokenHandler(TokenHandler):
    async def handle(self, request):
        form = await request.form()
        resources = form.getlist("resource")
        if resources and resources != [resource()]:
            return JSONResponse(
                {"error": "invalid_target"},
                status_code=400,
                headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
            )
        if form.get("grant_type") == "authorization_code":
            verifier = form.get("code_verifier")
            if not isinstance(verifier, str) or not PKCE_VERIFIER.fullmatch(verifier):
                return JSONResponse(
                    {"error": "invalid_grant"},
                    status_code=400,
                    headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
                )
        return await super().handle(request)


async def revoke(request):
    try:
        client = await client_auth.authenticate_request(request)
    except AuthenticationError:
        return JSONResponse(
            {"error": "invalid_client"}, status_code=401, headers=SAFE_HEADERS
        )
    tokens = (await request.form()).getlist("token")
    if len(tokens) != 1 or not isinstance(tokens[0], str) or not tokens[0]:
        return JSONResponse(
            {"error": "invalid_request"}, status_code=400, headers=SAFE_HEADERS
        )
    token = tokens[0]
    if token.startswith(ACCESS_PREFIX):
        grant = await provider.load_access_token(token)
    else:
        grant = await provider.load_refresh_token(client, token)
    if grant and grant.client_id == client.client_id:
        await provider.revoke_token(grant)
    return Response(headers=SAFE_HEADERS)


def bind(app):
    issuer_url = AnyHttpUrl(issuer())
    options = ClientRegistrationOptions(
        enabled=True, valid_scopes=SCOPES, default_scopes=SCOPES
    )
    revocation = RevocationOptions(enabled=True)
    routes = create_auth_routes(
        provider,
        issuer_url,
        client_registration_options=options,
        revocation_options=revocation,
    )
    metadata = build_metadata(issuer_url, None, options, revocation)
    metadata.token_endpoint_auth_methods_supported.append("none")
    metadata.revocation_endpoint_auth_methods_supported.append("none")
    token_handler = ResourceTokenHandler(provider, client_auth)
    routes = [
        route
        for route in routes
        if route.path
        not in ("/.well-known/oauth-authorization-server", "/token", "/revoke")
    ]
    routes.extend(
        create_protected_resource_routes(
            AnyHttpUrl(resource()),
            [issuer_url],
            scopes_supported=SCOPES,
            resource_name="Twiggy Genie",
        )
    )
    routes.extend(
        (
            Route(
                "/.well-known/oauth-authorization-server",
                cors_middleware(MetadataHandler(metadata).handle, ["GET", "OPTIONS"]),
                methods=["GET", "OPTIONS"],
            ),
            Route(
                "/token",
                RequestBodyLimitMiddleware(
                    cors_middleware(token_handler.handle, ["POST", "OPTIONS"]), 16_384
                ),
                methods=["POST", "OPTIONS"],
            ),
            Route(
                "/revoke",
                RequestBodyLimitMiddleware(
                    cors_middleware(revoke, ["POST", "OPTIONS"]), 16_384
                ),
                methods=["POST", "OPTIONS"],
            ),
            Route(
                "/oauth/connect/{flow}",
                RequestBodyLimitMiddleware(request_response(consent), 16_384),
                methods=["GET", "POST"],
            ),
        )
    )
    app.router.routes.extend(routes)
