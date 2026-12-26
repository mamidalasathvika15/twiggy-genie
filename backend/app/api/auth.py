import secrets
from datetime import timedelta

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..errors import TwiggyError
from ..models import Profile
from ..services import accounts, geo
from .deps import COOKIE, RateLimit, current_profile, request_token

router = APIRouter(prefix="/api", tags=["accounts"])
SESSION_TTL = timedelta(days=7)


class ProfileIn(BaseModel):
    name: str = Field(default="", max_length=80)
    address: str = Field(default="", max_length=300)
    city: str = Field(max_length=40)
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)
    diet: str = Field(max_length=20)
    allergens: list[str] = Field(default=[], max_length=20)
    default_budget: int | None = Field(default=None, ge=1, le=100_000)

    def build(self) -> dict:
        return accounts.build_profile(
            city=self.city, diet=self.diet, allergens=self.allergens, address=self.address, name=self.name,
            budget=self.default_budget, lat=self.lat, lng=self.lng,
        )  # fmt: skip


class SignupIn(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(min_length=8, max_length=128)
    profile: ProfileIn


class LoginIn(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=128)


class ProfileOut(BaseModel):
    email: str
    name: str
    address: str
    city: str
    diet: str
    allergens: list[str]
    default_budget: int | None


class EvalProfileIn(BaseModel):
    diet: str = "nonveg"
    allergens: list[str] = Field(default=[], max_length=20)
    city: str = "Bengaluru"
    budget: int | None = Field(default=None, ge=1)


def profile_out(p: Profile) -> ProfileOut:
    return ProfileOut(
        email=p.user.email, name=p.name, address=p.address, city=p.city, diet=p.diet,
        allergens=p.allergens, default_budget=p.default_budget,
    )  # fmt: skip


def _start_session(db: Session, response: Response, user_id: int) -> None:
    token = accounts.issue_token(db, user_id, "session", SESSION_TTL)
    # httponly: page scripts cannot read it. samesite=lax: other sites cannot POST with it.
    response.set_cookie(
        COOKIE, token, max_age=int(SESSION_TTL.total_seconds()), httponly=True, samesite="lax",
        secure=settings.cookie_secure,
    )  # fmt: skip


@router.post("/auth/signup", status_code=201, dependencies=[Depends(RateLimit(10, 60))])
def signup(body: SignupIn, response: Response, db: Session = Depends(get_db, scope="function")) -> ProfileOut:
    user = accounts.create_user(db, body.email, body.password, body.profile.build())
    _start_session(db, response, user.id)
    return profile_out(user.profile)


@router.post("/auth/login", dependencies=[Depends(RateLimit(10, 60))])
def login(body: LoginIn, response: Response, db: Session = Depends(get_db, scope="function")) -> ProfileOut:
    user = accounts.login(db, body.email, body.password)
    _start_session(db, response, user.id)
    return profile_out(user.profile)


@router.post("/auth/logout", status_code=204)
def logout(request: Request, response: Response, db: Session = Depends(get_db, scope="function")) -> None:
    accounts.revoke_token(db, request_token(request))
    response.delete_cookie(COOKIE)


@router.get("/me")
def me(profile: Profile = Depends(current_profile)) -> ProfileOut:
    return profile_out(profile)


@router.put("/me")
def update_me(body: ProfileIn, profile: Profile = Depends(current_profile), db: Session = Depends(get_db, scope="function")) -> ProfileOut:
    for key, value in body.build().items():
        setattr(profile, key, value)
    db.flush()
    return profile_out(profile)


@router.get("/cities")
def cities() -> list[str]:
    return sorted(geo.CITY_CENTRES)


@router.post("/mcp-token", status_code=201)
def create_mcp_token(profile: Profile = Depends(current_profile), db: Session = Depends(get_db, scope="function")) -> dict:
    """A token for Claude Desktop, Cursor or MCP Inspector. Shown once; making a new one revokes the old one."""
    accounts.revoke_kind(db, profile.user_id, "mcp")
    return {"token": accounts.issue_token(db, profile.user_id, "mcp", timedelta(days=30))}


@router.post("/eval/token", dependencies=[Depends(RateLimit(120, 60))])
def eval_token(body: EvalProfileIn, db: Session = Depends(get_db, scope="function")) -> dict:
    """For automated tests: a fresh user with this profile, and a token that works on /mcp."""
    if not settings.eval_token_enabled:
        raise TwiggyError("DISABLED", "Eval tokens are turned off.", 404)
    accounts.purge_expired_tokens(db)
    profile = accounts.build_profile(city=body.city, diet=body.diet, allergens=body.allergens, budget=body.budget)
    user = accounts.create_user(db, f"eval-{secrets.token_hex(8)}@eval.example", None, profile)
    return {"token": accounts.issue_token(db, user.id, "eval", timedelta(hours=24))}
