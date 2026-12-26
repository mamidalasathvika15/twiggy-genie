"""Genie's hands: the same MCP server everyone else uses, called over HTTP with the user's own token."""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import httpx2
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client

from ..config import settings

# Hidden from the model. preview_order runs whenever the cart changes, and place_order runs only
# after a yes that code recognised. See genie.py.
MODEL_NEVER_SEES = {"place_order"}


@dataclass
class ToolResult:
    ok: bool
    data: dict
    text: str

    @property
    def error(self) -> dict:
        return self.data.get("error", {}) if not self.ok else {}


@dataclass
class Limits:
    """What the user said in this chat. Added to tool calls in code, and only ever makes them stricter."""

    allergens: list[str] = field(default_factory=list)
    diet: str | None = None
    max_total: int | None = None

    def tighten(self, tool: str, args: dict) -> dict:
        args = {k: v for k, v in args.items() if v is not None and v != ""}
        if tool in ("search_restaurants", "get_menu", "add_to_cart"):
            merged = sorted(set(args.get("exclude_allergens") or []) | set(self.allergens))
            if merged:
                args["exclude_allergens"] = merged
            if self.diet:
                args["diet"] = self.diet
        if tool == "get_menu":
            args["only_allowed"] = True
        if self.max_total and tool == "search_restaurants":
            args.setdefault("max_price", self.max_total)
        if self.max_total and tool == "preview_order":
            args["max_total"] = self.max_total
        return args


class Toolbox:
    def __init__(self, client: Client, limits: Limits):
        self.client, self.limits = client, limits
        self.calls = 0

    async def call(self, tool: str, args: dict) -> ToolResult:
        self.calls += 1
        result = await self.client.call_tool(tool, args)
        text = "".join(getattr(c, "text", "") for c in result.content)
        if not result.is_error:
            return ToolResult(True, result.structured_content or {}, text)
        start = text.find("{")
        try:
            return ToolResult(False, json.loads(text[start:]), text)
        except (ValueError, IndexError):
            return ToolResult(False, {"error": {"code": "TOOL_ERROR", "message": text}}, text)

    async def model_tools(self, allow_cancel: bool) -> list[dict]:
        """MCP schemas in the format chat models expect."""
        tools = []
        for t in (await self.client.list_tools()).tools:
            if t.name in MODEL_NEVER_SEES or (t.name == "cancel_order" and not allow_cancel):
                continue
            tools.append({"type": "function", "function": {
                "name": t.name, "description": t.description, "parameters": _slim(t.input_schema),
            }})  # fmt: skip
        return tools


def _slim(schema: dict) -> dict:
    """Drop titles, defaults and null unions. Smaller, and accepted by more model providers."""
    if isinstance(schema, list):
        return [_slim(x) for x in schema]
    if not isinstance(schema, dict):
        return schema
    if "anyOf" in schema:
        options = [o for o in schema["anyOf"] if o.get("type") != "null"]
        rest = {k: v for k, v in schema.items() if k != "anyOf"}
        return _slim({**options[0], **rest}) if len(options) == 1 else _slim({**rest, "type": "string"})
    out = {}
    for key, value in schema.items():
        if key == "properties":
            out[key] = {name: _slim(sub) for name, sub in value.items()}
        elif key not in ("title", "default"):
            out[key] = _slim(value) if isinstance(value, dict | list) and key != "enum" else value
    return out


@asynccontextmanager
async def open_toolbox(token: str, limits: Limits) -> AsyncIterator[Toolbox]:
    url = settings.mcp_url or f"http://127.0.0.1:{settings.port}/mcp"
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=30) as http:
        async with Client(streamable_http_client(url, http_client=http)) as client:
            yield Toolbox(client, limits)
