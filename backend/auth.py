import os
import secrets
import time
from typing import Annotated

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import Field, StrictInt, StringConstraints, model_validator

from .catalog import Allergy, City, Diet, Strict, centers, distance
from .database import INTEGRITY_ERRORS, db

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


Email = Annotated[str, Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=254)]
Password = Annotated[str, Field(min_length=8, max_length=128)]


class Login(Strict):
    email: Email
    password: Password


class Registration(Login):
    profile: Profile


class AccountSession(Strict):
    email: str
    profile: Profile


def session_version(connection, uid):
    row = connection.execute(
        "select session_version from password_resets where uid=?", (uid,)
    ).fetchone()
    return row["session_version"] if row else 0


def issue(uid, version=0):
    return {
        "token": jwt.encode(
            {"sub": uid, "exp": int(time.time()) + 86400, "session_version": version},
            secret,
            algorithm="HS256",
        )
    }


def identify(token):
    try:
        claims = jwt.decode(
            token, secret, algorithms=["HS256"], options={"require": ["sub", "exp"]}
        )
        uid = claims["sub"]
        with db() as c:
            if c.execute(
                "select 1 from users where id=?", (uid,)
            ).fetchone() and claims.get("session_version", 0) == session_version(
                c, uid
            ):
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
    except INTEGRITY_ERRORS:
        raise HTTPException(409, "Email already registered")
    return issue(uid)


@router.post("/register")
def register(data: Registration):
    return create(data.profile, data.email.lower(), hasher.hash(data.password))


def authenticate(data: Login):
    with db() as c:
        r = c.execute(
            """select users.id, users.password, coalesce(password_resets.session_version, 0) as session_version
               from users left join password_resets on password_resets.uid=users.id
               where users.email=?""",
            (data.email.lower(),),
        ).fetchone()
    try:
        if r and hasher.verify(r["password"], data.password):
            return r["id"], r["session_version"]
    except VerifyMismatchError:
        pass
    raise HTTPException(401, "Incorrect email or password")


@router.post("/login")
def login(data: Login):
    return issue(*authenticate(data))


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
            c.execute("select profile from users where id=?", (uid,)).fetchone()[
                "profile"
            ]
        )


def save_first_address(uid: str, city: City, address: str) -> Profile:
    with db(lock_user=uid) as c:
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
