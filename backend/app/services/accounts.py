"""Users, passwords, tokens and profiles."""

import hashlib
import hmac
import re
import secrets
from datetime import timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..db import utcnow
from ..errors import TwiggyError
from ..models import ApiToken, Profile, User
from . import geo, guardrails

_SCRYPT = {"n": 2**14, "r": 8, "p": 1}


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"scrypt${salt.hex()}${hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT).hex()}"


_DUMMY = hash_password("not-a-real-password")


def verify_password(password: str, stored: str | None) -> bool:
    """With no stored hash we still do the work, so timing does not reveal which emails exist."""
    _, salt, digest = (stored or _DUMMY).split("$")
    got = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), **_SCRYPT).hex()
    return hmac.compare_digest(got, digest) and stored is not None


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def issue_token(db: Session, user_id: int, kind: str, ttl: timedelta) -> str:
    token = f"twg_{kind}_{secrets.token_urlsafe(32)}"
    db.add(ApiToken(token_hash=_hash_token(token), user_id=user_id, kind=kind, expires_at=utcnow() + ttl))
    db.flush()
    return token


def user_id_for_token(db: Session, token: str, kinds: tuple[str, ...]) -> int | None:
    row = db.scalars(select(ApiToken).where(ApiToken.token_hash == _hash_token(token))).first()
    return row.user_id if row and row.kind in kinds and row.expires_at > utcnow() else None


def revoke_token(db: Session, token: str) -> None:
    db.execute(delete(ApiToken).where(ApiToken.token_hash == _hash_token(token)))


def revoke_kind(db: Session, user_id: int, kind: str) -> None:
    db.execute(delete(ApiToken).where(ApiToken.user_id == user_id, ApiToken.kind == kind))


def purge_expired_tokens(db: Session) -> None:
    db.execute(delete(ApiToken).where(ApiToken.expires_at < utcnow()))


def build_profile(
    *, city: str, diet: str, allergens: list[str], address: str = "", name: str = "",
    budget: int | None = None, lat: float | None = None, lng: float | None = None,
) -> dict:  # fmt: skip
    city = geo.normalize_city(city)
    centre = geo.CITY_CENTRES[city]
    if lat is None or lng is None:
        lat, lng = centre
    elif geo.distance_km(lat, lng, *centre) > 60:
        raise TwiggyError("LOCATION_OUTSIDE_CITY", f"That location is not in {city}.", 422)
    return {
        "name": name.strip(), "address": address.strip() or "City centre", "city": city, "lat": lat, "lng": lng,
        "diet": guardrails.normalize_diet(diet), "allergens": guardrails.normalize_allergens(allergens),
        "default_budget": budget,
    }  # fmt: skip


def create_user(db: Session, email: str, password: str | None, profile: dict) -> User:
    email = email.strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise TwiggyError("INVALID_EMAIL", "Enter a valid email address.", 422)
    if db.scalars(select(User).where(User.email == email)).first():
        raise TwiggyError("EMAIL_TAKEN", "An account with this email already exists. Log in instead.")
    user = User(email=email, password_hash=hash_password(password) if password else None)
    user.profile = Profile(**profile)
    db.add(user)
    db.flush()
    return user


def login(db: Session, email: str, password: str) -> User:
    user = db.scalars(select(User).where(User.email == email.strip().lower())).first()
    if not verify_password(password, user.password_hash if user else None):
        raise TwiggyError("LOGIN_FAILED", "Email or password is incorrect.", 401)
    return user


def get_profile(db: Session, user_id: int) -> Profile:
    profile = db.get(Profile, user_id)
    if not profile:
        raise TwiggyError("NO_PROFILE", "This account has no profile.", 404)
    return profile
