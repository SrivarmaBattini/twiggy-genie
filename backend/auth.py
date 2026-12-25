import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from typing import Annotated

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import Field, StrictInt, StringConstraints, model_validator

from .catalog import Allergy, City, Diet, Strict, centers, distance

router = APIRouter(prefix="/api")
secret = os.getenv("JWT_SECRET") or secrets.token_hex(48)
if len(secret) < 32:
    raise ValueError("JWT_SECRET needs at least 32 characters")
hasher = PasswordHasher()


class Evaluation(Strict):
    city: City
    diet: Diet
    allergens: list[Allergy]
    budget: StrictInt = Field(gt=0, le=1000000)


DeliveryAddress = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=2, max_length=300)
]


class Profile(Evaluation):
    budget: StrictInt | None = Field(default=None, gt=0, le=1000000)
    address: DeliveryAddress | None = None
    lat: float | None = None
    lng: float | None = None

    @model_validator(mode="after")
    def local(self):
        if (
            (self.lat is None) != (self.lng is None)
            or self.lat is not None
            and (
                abs(self.lat) > 90
                or abs(self.lng) > 180
                or distance((self.lat, self.lng), centers[self.city]) > 70
            )
        ):
            raise ValueError("Provide both coordinates within 70 km of your city")
        return self


class Login(Strict):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=254)
    password: str = Field(min_length=8, max_length=128)


class Registration(Login):
    profile: Profile


class AccountSession(Strict):
    email: str
    profile: Profile


@contextmanager
def db():
    c = sqlite3.connect(os.getenv("DB_PATH", "twiggy.db"), timeout=10)
    c.row_factory = sqlite3.Row
    try:
        c.execute("pragma foreign_keys=on")
        with c:
            c.execute("begin immediate")
            yield c
    finally:
        c.close()


def setup():
    with db() as c:
        c.executescript("""
 CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY,email TEXT UNIQUE,password TEXT,profile TEXT NOT NULL,cart TEXT DEFAULT '{}',rules TEXT DEFAULT '{}',version INTEGER DEFAULT 0);
 CREATE TABLE IF NOT EXISTS previews(id TEXT PRIMARY KEY,uid TEXT REFERENCES users(id),snapshot TEXT,created REAL,expires REAL,stage INTEGER DEFAULT 0,challenge TEXT);
 CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY,uid TEXT REFERENCES users(id),snapshot TEXT,created REAL,cancelled INTEGER DEFAULT 0);
 """)


def issue(uid):
    return {
        "token": jwt.encode(
            {"sub": uid, "exp": int(time.time()) + 86400}, secret, algorithm="HS256"
        )
    }


def identify(token):
    try:
        uid = jwt.decode(
            token, secret, algorithms=["HS256"], options={"require": ["sub", "exp"]}
        )["sub"]
        with db() as c:
            if c.execute("select 1 from users where id=?", (uid,)).fetchone():
                return uid
    except jwt.InvalidTokenError:
        pass
    raise HTTPException(401, "Invalid or expired session")


def current(credentials: HTTPAuthorizationCredentials = Depends(HTTPBearer())):
    return identify(credentials.credentials)


def create(profile, email=None, password=None):
    uid = secrets.token_urlsafe()
    try:
        with db() as c:
            c.execute(
                "insert into users(id,email,password,profile) values(?,?,?,?)",
                (uid, email, password, profile.model_dump_json()),
            )
    except sqlite3.IntegrityError:
        raise HTTPException(409, "Email already registered")
    return issue(uid)


@router.post("/register")
def register(data: Registration):
    return create(data.profile, data.email.lower(), hasher.hash(data.password))


@router.post("/login")
def login(data: Login):
    with db() as c:
        r = c.execute(
            "select * from users where email=?", (data.email.lower(),)
        ).fetchone()
    try:
        if r and hasher.verify(r["password"], data.password):
            return issue(r["id"])
    except VerifyMismatchError:
        pass
    raise HTTPException(401, "Incorrect email or password")


@router.post("/eval/token")
def evaluation(data: Evaluation):
    return create(Profile(**data.model_dump(), address=data.city + " centre"))


def registered_account(uid=Depends(current)):
    with db() as c:
        account = c.execute(
            "select id, email, profile from users where id=? and email is not null and password is not null",
            (uid,),
        ).fetchone()
    if account is None:
        raise HTTPException(401, "Sign in with a registered account to use Genie")
    return account


def evaluation_user(uid=Depends(current)):
    with db() as c:
        is_evaluation = c.execute(
            "select 1 from users where id=? and email is null and password is null",
            (uid,),
        ).fetchone()
    if not is_evaluation:
        raise HTTPException(403, "An evaluation token is required")
    return uid


@router.get("/session", response_model=AccountSession)
def account_session(account=Depends(registered_account)):
    return AccountSession(
        email=account["email"],
        profile=Profile.model_validate_json(account["profile"]),
    )


@router.get("/profile")
def profile(uid=Depends(current)):
    with db() as c:
        return Profile.model_validate_json(
            c.execute("select profile from users where id=?", (uid,)).fetchone()[0]
        )


def save_first_address(uid: str, city: City, address: str) -> Profile:
    with db() as c:
        row = c.execute("select profile from users where id=?", (uid,)).fetchone()
        saved = Profile.model_validate_json(row["profile"])
        if saved.city != city:
            raise ValueError("Your delivery city changed. Preview your cart again.")
        if saved.address:
            return saved
        updated = Profile.model_validate({**saved.model_dump(), "address": address})
        c.execute(
            "update users set profile=?,version=version+1 where id=?",
            (updated.model_dump_json(), uid),
        )
        c.execute("delete from previews where uid=?", (uid,))
        return updated


@router.put("/profile")
def update(data: Profile, uid=Depends(current)):
    with db() as c:
        c.execute(
            """update users set profile=?,cart='{}',rules='{}',version=version+1 where id=?""",
            (data.model_dump_json(), uid),
        )
    return data
