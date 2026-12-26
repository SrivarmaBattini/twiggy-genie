import asyncio
import base64
import hashlib
import re
import secrets
from urllib.parse import parse_qs, urlsplit

from backend.client import connect

CALLBACK = "https://chatgpt.com/connector/oauth/twiggy-test"
SCOPE = "twiggy:mcp offline_access"


def test_chatgpt_oauth(api):
    denied = api.post("/mcp")
    assert denied.status_code == 401
    assert 'resource_metadata="' in denied.headers["www-authenticate"]
    protected = (
        api.get("/.well-known/oauth-protected-resource/mcp").raise_for_status().json()
    )
    discovery = (
        api.get("/.well-known/oauth-authorization-server").raise_for_status().json()
    )
    assert protected["authorization_servers"] == [discovery["issuer"]]
    assert discovery["code_challenge_methods_supported"] == ["S256"]
    assert "none" in discovery["token_endpoint_auth_methods_supported"]
    registration = {
        "client_name": "ChatGPT",
        "redirect_uris": [CALLBACK],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }
    register_path = urlsplit(discovery["registration_endpoint"]).path
    unrelated = {
        **registration,
        "redirect_uris": [
            "https://chatgpt.com.example.org/connector/oauth/twiggy-test"
        ],
    }
    assert (
        api.post(register_path, json=unrelated).json()["error"]
        == "invalid_redirect_uri"
    )
    client = api.post(register_path, json=registration).raise_for_status().json()
    creds = {
        "email": f"oauth-{secrets.token_hex(8)}@example.com",
        "password": secrets.token_urlsafe(24),
    }
    profile = {"city": "Bengaluru", "diet": "veg", "allergens": []}
    legacy = (
        api.post("/api/register", json={**creds, "profile": profile})
        .raise_for_status()
        .json()["token"]
    )
    legacy_headers = {"Authorization": f"Bearer {legacy}"}
    assert api.get("/api/session", headers=legacy_headers).status_code == 200
    cart = (
        api.post(
            "/api/add_to_cart",
            json={"dish_id": "D0001", "quantity": 1},
            headers=legacy_headers,
        )
        .raise_for_status()
        .json()
    )
    verifier = secrets.token_urlsafe(48)
    code_challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .decode()
        .rstrip("=")
    )
    resource = protected["resource"]
    transaction = {
        "client_id": client["client_id"],
        "redirect_uri": CALLBACK,
        "response_type": "code",
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "resource": resource,
        "scope": SCOPE,
        "state": "chatgpt-request-state",
    }
    authorization_path = urlsplit(discovery["authorization_endpoint"]).path
    bad_redirect = api.get(
        authorization_path,
        params={**transaction, "redirect_uri": "https://example.org/"},
    )
    assert bad_redirect.status_code == 400
    authorization = api.get(authorization_path, params=transaction)
    assert authorization.status_code == 302
    path = urlsplit(authorization.headers["location"]).path
    html = api.get(path).raise_for_status().text
    csrf = re.search(r'name="csrf" value="([^"]+)"', html)[1]
    assert (
        api.post(path, data={**creds, "csrf": secrets.token_urlsafe(32)}).status_code
        == 400
    )
    consent = api.post(path, data={**creds, "csrf": csrf})
    assert consent.status_code == 303
    clicked = urlsplit(consent.headers["location"])
    assert clicked.hostname == "chatgpt.com"
    data = parse_qs(clicked.query)
    assert data["state"] == [transaction["state"]]
    token_path = urlsplit(discovery["token_endpoint"]).path
    exchange = {
        "grant_type": "authorization_code",
        "code": data["code"][0],
        "client_id": client["client_id"],
        "redirect_uri": CALLBACK,
        "resource": resource,
        "code_verifier": verifier,
    }
    assert (
        api.post(
            token_path, data={**exchange, "resource": "https://example.org/mcp"}
        ).json()["error"]
        == "invalid_target"
    )
    assert (
        api.post(
            token_path, data={**exchange, "code_verifier": secrets.token_urlsafe(48)}
        ).json()["error"]
        == "invalid_grant"
    )
    grant = api.post(token_path, data=exchange).raise_for_status().json()
    assert api.post(token_path, data=exchange).json()["error"] == "invalid_grant"
    assert (
        api.get(
            "/api/session", headers={"Authorization": "Bearer " + grant["access_token"]}
        ).status_code
        == 401
    )

    async def verify_tools():
        async with connect(
            grant["access_token"], url=str(api.base_url).rstrip("/") + "/mcp"
        ) as session:
            tools = (await session.list_tools()).tools
            assert len(tools) == 8
            result = await session.call_tool("search_restaurants", {"query": "D0001"})
            assert not result.isError and result.structuredContent["dishes"]
            linked_cart = await session.call_tool("view_cart", {})
            assert (
                not linked_cart.isError
                and linked_cart.structuredContent["items"] == cart["items"]
            )

    asyncio.run(verify_tools())
    refresh = {
        "grant_type": "refresh_token",
        "client_id": client["client_id"],
        "refresh_token": grant["refresh_token"],
        "resource": resource,
    }
    rotated = api.post(token_path, data=refresh).raise_for_status().json()
    assert rotated["refresh_token"] != grant["refresh_token"]
    assert api.post(token_path, data=refresh).json()["error"] == "invalid_grant"
    assert (
        api.post(
            "/mcp", headers={"Authorization": "Bearer " + grant["access_token"]}
        ).status_code
        == 401
    )
    revoke_path = urlsplit(discovery["revocation_endpoint"]).path
    assert (
        api.post(
            revoke_path,
            data={
                "client_id": client["client_id"],
                "token": rotated["refresh_token"],
                "token_type_hint": "refresh_token",
            },
        ).status_code
        == 200
    )
    assert (
        api.post(
            "/mcp", headers={"Authorization": "Bearer " + rotated["access_token"]}
        ).status_code
        == 401
    )
