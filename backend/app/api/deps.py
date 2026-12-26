import time
from collections import defaultdict, deque

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..errors import TwiggyError
from ..models import Profile
from ..services import accounts

COOKIE = "twiggy_session"


def request_token(request: Request) -> str:
    header = request.headers.get("authorization", "")
    return header[7:].strip() if header.lower().startswith("bearer ") else request.cookies.get(COOKIE, "")


def current_profile(request: Request, db: Session = Depends(get_db, scope="function")) -> Profile:
    """The signed-in user. MCP tokens are refused here, so a leaked one cannot edit a profile."""
    user_id = accounts.user_id_for_token(db, request_token(request), kinds=("session",))
    if user_id is None:
        raise TwiggyError("NOT_SIGNED_IN", "Log in to continue.", 401)
    return accounts.get_profile(db, user_id)


class RateLimit:
    """Sliding window per client IP, in memory. Enough for one instance; use Redis for more."""

    def __init__(self, calls: int, seconds: float):
        self.calls, self.seconds = calls, seconds
        self.hits: dict[str, deque] = defaultdict(deque)

    def __call__(self, request: Request) -> None:
        if not settings.rate_limits_enabled:
            return
        now, key = time.monotonic(), request.client.host if request.client else "unknown"
        if len(self.hits) > 10_000:
            self.hits.clear()
        window = self.hits[key]
        while window and window[0] < now - self.seconds:
            window.popleft()
        if len(window) >= self.calls:
            raise TwiggyError("TOO_MANY_REQUESTS", "Too many attempts. Wait a minute and try again.", 429)
        window.append(now)
