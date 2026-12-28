import hashlib
import logging
import os
import secrets
import smtplib
import ssl
import time
from email.message import EmailMessage
from urllib.parse import urlsplit

from fastapi import APIRouter, BackgroundTasks, HTTPException
from pydantic import Field

from .auth import Email, Password, hasher
from .catalog import Strict
from .database import db

router = APIRouter(prefix="/api")
logger = logging.getLogger(__name__)
RESET_LIFETIME = 30 * 60
RESET_COOLDOWN = 60
RESET_MESSAGE = "If an account exists for that email, we’ll send a password reset link."
INVALID_LINK = "This reset link is invalid or has expired. Request a new link."


class ResetRequest(Strict):
    email: Email


class NewPassword(Strict):
    token: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")
    password: Password


def fingerprint(token):
    return hashlib.sha256(token.encode()).hexdigest()


def reset_origin():
    url = os.getenv("PASSWORD_RESET_URL", "")
    if not url and os.getenv("VERCEL") != "1":
        url = "http://127.0.0.1:5173/"
    try:
        parts = urlsplit(url)
        secure = parts.scheme == "https" or (
            parts.scheme == "http"
            and parts.hostname in {"localhost", "127.0.0.1", "::1"}
        )
        if (
            secure
            and parts.hostname
            and parts.username is None
            and parts.password is None
            and not (parts.query or parts.fragment)
        ):
            return url
    except ValueError:
        pass
    return ""


def send_reset_email(recipient, link):
    message = EmailMessage()
    message["Subject"] = "Reset your Twiggy Genie password"
    message["From"] = os.environ["SMTP_FROM"]
    message["To"] = recipient
    message.set_content(
        f"Open this link to choose a new password for Twiggy Genie:\n\n{link}\n\n"
        "The link expires in 30 minutes and can be used once. "
        "If you did not request it, you can ignore this email."
    )
    try:
        host = os.environ["SMTP_HOST"]
        port = int(os.getenv("SMTP_PORT", "465"))
        user = os.getenv("SMTP_USERNAME")
        context = ssl.create_default_context()
        connection = (
            smtplib.SMTP_SSL(host, port, context=context, timeout=10)
            if port == 465
            else smtplib.SMTP(host, port, timeout=10)
        )
        with connection as smtp:
            if port != 465:
                smtp.starttls(context=context)
            if user:
                smtp.login(user, os.getenv("SMTP_PASSWORD", ""))
            smtp.send_message(message)
    except (OSError, ValueError):
        logger.warning("Password reset email delivery failed")


@router.post("/forgot-password", status_code=202)
def forgot_password(data: ResetRequest, background: BackgroundTasks):
    origin = reset_origin()
    if not (origin and os.getenv("SMTP_HOST") and os.getenv("SMTP_FROM")):
        raise HTTPException(503, "Password reset email is not configured yet.")
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    with db() as connection:
        account = connection.execute(
            "select id, email from users where email=? and password is not null",
            (data.email.lower(),),
        ).fetchone()
        if account:
            issued = connection.execute(
                """insert into password_resets(uid, token_hash, requested_at, expires)
                   values (?, ?, ?, ?)
                   on conflict(uid) do update set token_hash=excluded.token_hash,
                       requested_at=excluded.requested_at, expires=excluded.expires
                   where password_resets.requested_at <= ?
                   returning uid""",
                (
                    account["id"],
                    fingerprint(token),
                    now,
                    now + RESET_LIFETIME,
                    now - RESET_COOLDOWN,
                ),
            ).fetchone()
            if issued:
                background.add_task(
                    send_reset_email,
                    account["email"],
                    f"{origin}#reset-password={token}",
                )
    return {"message": RESET_MESSAGE}


@router.post("/reset-password")
def reset_password(data: NewPassword):
    key = fingerprint(data.token)
    with db() as connection:
        record = connection.execute(
            "select uid from password_resets where token_hash=? and expires>?",
            (key, int(time.time())),
        ).fetchone()
    if not record:
        raise HTTPException(400, INVALID_LINK)
    uid = record["uid"]
    password = hasher.hash(data.password)
    with db(lock_user=uid) as connection:
        consumed = connection.execute(
            """update password_resets set token_hash=null, expires=null, session_version=session_version+1
               where uid=? and token_hash=? and expires>? returning uid""",
            (uid, key, int(time.time())),
        ).fetchone()
        if not consumed:
            raise HTTPException(400, INVALID_LINK)
        connection.execute("update users set password=? where id=?", (password, uid))
        connection.execute("delete from previews where uid=?", (uid,))
    return {"message": "Password updated. Sign in with your new password."}
