"""Tests run against a real server on a real port, because /mcp and Genie talk over HTTP."""

import json
import os
import secrets
import socket
import tempfile
import threading
import time

with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    PORT = s.getsockname()[1]
_tmp = tempfile.mkdtemp()
os.environ.update(
    DATABASE_URL=os.getenv("TEST_DATABASE_URL") or f"sqlite:///{_tmp}/test.db",
    PORT=str(PORT), MCP_URL="", LLM_API_KEY="", RATE_LIMITS_ENABLED="false", SIM_PLACED_SECONDS="600", FRONTEND_DIST="/nonexistent",
)  # fmt: skip

import httpx2  # noqa: E402
import pytest  # noqa: E402
import uvicorn  # noqa: E402
from mcp.client import Client  # noqa: E402
from mcp.client.streamable_http import streamable_http_client  # noqa: E402

from app.main import app  # noqa: E402

BASE = f"http://127.0.0.1:{PORT}"


@pytest.fixture(scope="session", autouse=True)
def server():
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    while not srv.started:
        time.sleep(0.05)
    yield
    srv.should_exit = True
    thread.join(5)




def eval_token(**profile) -> str:
    body = {"diet": "nonveg", "allergens": [], "city": "Bengaluru", **profile}
    r = httpx2.post(f"{BASE}/api/eval/token", json=body)
    assert r.status_code == 200, r.text
    return r.json()["token"]


class Mcp:
    """A real MCP client session. `ok` returns the data; `fail` returns the error object."""

    def __init__(self, token: str):
        self.token = token

    async def __aenter__(self):
        self.http = httpx2.AsyncClient(headers={"Authorization": f"Bearer {self.token}"}, timeout=30)
        self.client = Client(streamable_http_client(f"{BASE}/mcp", http_client=self.http))
        await self.client.__aenter__()
        return self

    async def __aexit__(self, *exc):
        await self.client.__aexit__(*exc)
        await self.http.aclose()

    async def ok(self, tool: str, **args) -> dict:
        r = await self.client.call_tool(tool, args)
        assert not r.is_error, r.content
        return r.structured_content

    async def fail(self, tool: str, **args) -> dict:
        r = await self.client.call_tool(tool, args)
        assert r.is_error, r.structured_content
        text = r.content[0].text
        return json.loads(text[text.index("{") :])["error"]


@pytest.fixture
def mcp():
    return lambda **profile: Mcp(eval_token(**profile))


@pytest.fixture
def web():
    """A signed-up browser user."""
    made = []

    def make(**profile):
        c = httpx2.Client(base_url=BASE, timeout=60)
        body = {"city": "Bengaluru", "diet": "nonveg", "allergens": [], **profile}
        r = c.post("/api/auth/signup", json={"email": f"{secrets.token_hex(6)}@test.example", "password": "correct horse", "profile": body})
        assert r.status_code == 201, r.text
        made.append(c)
        return c

    yield make
    for c in made:
        c.close()


def chat(client, message: str) -> dict:
    """Send a message to Genie and return the final event."""
    events = []
    with client.stream("POST", "/api/chat", json={"message": message}) as r:
        assert r.status_code == 200, r.read()
        for line in r.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    assert events[-1]["type"] == "done", events[-1]
    return events[-1]
