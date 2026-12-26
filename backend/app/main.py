import asyncio
import contextlib
import logging

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.middleware.cors import CORSMiddleware

from .api import auth, chat, commerce
from .config import settings
from .db import session_scope
from .errors import TwiggyError
from .mcp_server import mcp, mcp_app
from .seed import seed
from .services import orders

log = logging.getLogger("twiggy")
logging.getLogger("httpx2").setLevel(logging.WARNING)  # one line per tool call is too much


async def _simulator() -> None:
    """Move orders along once a second."""

    def tick() -> None:
        with session_scope() as db:
            orders.advance(db)

    while True:
        try:
            await run_in_threadpool(tick)
        except Exception:
            log.exception("simulator tick failed")
        await asyncio.sleep(1)


@contextlib.asynccontextmanager
async def lifespan(_: FastAPI):
    await run_in_threadpool(seed)
    async with mcp.session_manager.run():
        task = asyncio.create_task(_simulator())
        try:
            yield
        finally:
            task.cancel()


app = FastAPI(title="Twiggy Commerce API", version="1.0.0", lifespan=lifespan)


@app.exception_handler(TwiggyError)
async def rule_error(_: Request, err: TwiggyError) -> JSONResponse:
    return JSONResponse(err.as_dict(), status_code=err.status)


app.include_router(auth.router)
app.include_router(commerce.router)
app.include_router(chat.router)


@app.get("/healthz")
def health() -> dict:
    return {"ok": True, "agent": settings.llm_model if settings.llm_enabled else "rules"}


if settings.frontend_dist.is_dir():
    app.mount("/assets", StaticFiles(directory=settings.frontend_dist / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str) -> FileResponse:
        if path.startswith("api/"):
            raise TwiggyError("NOT_FOUND", "No such endpoint.", 404)
        return FileResponse(settings.frontend_dist / "index.html", headers={"Cache-Control": "no-cache"})


# Browser tools such as MCP Inspector call /mcp from another origin. That is safe to allow because
# /mcp only accepts a bearer token and never reads cookies.
_mcp_with_cors = CORSMiddleware(
    mcp_app, allow_origins=["*"], allow_methods=["GET", "POST", "DELETE"], allow_headers=["*"],
    expose_headers=["Mcp-Session-Id"],
)  # fmt: skip


class McpRouter:
    """Send /mcp to the MCP app without the redirect a mounted sub-app would add."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].rstrip("/") == "/mcp":
            await _mcp_with_cors({**scope, "path": "/mcp", "raw_path": b"/mcp"}, receive, send)
        else:
            await self.app(scope, receive, send)


app.add_middleware(McpRouter)
