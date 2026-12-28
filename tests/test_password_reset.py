from backend import password_reset
from backend.database import db
from backend.oauth import REFRESH_SECONDS, SCOPE, issue_tokens


def test_password_reset_revokes_sessions_and_preserves_cart(api, monkeypatch):
    sent = []
    monkeypatch.setenv("SMTP_HOST", "smtp.example.test")
    monkeypatch.setenv("SMTP_FROM", "twiggy@example.test")
    monkeypatch.setenv("PASSWORD_RESET_URL", "https://twiggy.example.test/")
    monkeypatch.setattr(
        password_reset,
        "send_reset_email",
        lambda email, link: sent.append((email, link)),
    )
    email = "password-reset@example.test"
    old_password = "first-test-password"
    account = (
        api.post(
            "/api/register",
            json={
                "email": email,
                "password": old_password,
                "profile": {
                    "city": "Bengaluru",
                    "diet": "veg",
                    "allergens": [],
                    "address": "Test address",
                },
            },
        )
        .raise_for_status()
        .json()
    )
    old_headers = {"Authorization": f"Bearer {account['token']}"}
    api.post(
        "/api/add_to_cart", headers=old_headers, json={"dish_id": "D0001"}
    ).raise_for_status()
    original_cart = (
        api.post("/api/view_cart", headers=old_headers, json={})
        .raise_for_status()
        .json()
    )
    with db() as conn:
        uid = conn.execute("select id from users where email=?", (email,)).fetchone()[
            "id"
        ]
        connector = issue_tokens(
            conn,
            "example-connector",
            uid,
            [SCOPE],
            "reset-test-family",
            int(password_reset.time.time()) + REFRESH_SECONDS,
        )

    known = api.post("/api/forgot-password", json={"email": email})
    unknown = api.post("/api/forgot-password", json={"email": "unknown@example.test"})
    repeated = api.post("/api/forgot-password", json={"email": email})
    assert known.status_code == unknown.status_code == repeated.status_code == 202
    assert known.json() == unknown.json() == repeated.json()
    assert len(sent) == 1 and sent[0][0] == email
    prefix, raw_token = sent[0][1].split("#reset-password=")
    assert prefix == "https://twiggy.example.test/"
    with db() as conn:
        row = conn.execute(
            "select token_hash from password_resets where uid=?", (uid,)
        ).fetchone()
        assert row["token_hash"] == password_reset.fingerprint(raw_token)
        assert row["token_hash"] != raw_token

    password = "replacement-test-password"
    reset = {"token": raw_token, "password": password}
    with db() as conn:
        conn.execute("update password_resets set expires=0 where uid=?", (uid,))
    assert api.post("/api/reset-password", json=reset).status_code == 400
    with db() as conn:
        conn.execute(
            "update password_resets set expires=? where uid=?",
            (int(password_reset.time.time()) + 60, uid),
        )
    api.post("/api/reset-password", json=reset).raise_for_status()
    assert api.post("/api/reset-password", json=reset).status_code == 400
    assert (
        api.post(
            "/api/login", json={"email": email, "password": old_password}
        ).status_code
        == 401
    )
    assert api.get("/api/session", headers=old_headers).status_code == 401
    assert (
        api.post(
            "/mcp", headers={"Authorization": f"Bearer {connector.access_token}"}
        ).status_code
        == 401
    )
    new_account = (
        api.post("/api/login", json={"email": email, "password": password})
        .raise_for_status()
        .json()
    )
    headers = {"Authorization": f"Bearer {new_account['token']}"}
    assert (
        api.post("/api/view_cart", headers=headers, json={}).raise_for_status().json()
        == original_cart
    )


def test_password_reset_requires_mail_configuration(api, monkeypatch):
    monkeypatch.delenv("SMTP_HOST", raising=False)
    response = api.post("/api/forgot-password", json={"email": "user@example.test"})
    assert response.status_code == 503
