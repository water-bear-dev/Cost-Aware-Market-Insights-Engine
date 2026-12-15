"""Client for the Deep Research MCP server with in-process fallback."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import structlog
from mcp import ClientSession
from mcp.client.sse import sse_client

from src.config import settings
from src.mcp.deep_research import server as local_server

logger = structlog.get_logger(__name__)


class ResearchMcpClient:
    """Async MCP client for DuckDuckGo, SEC EDGAR, ASX, and financial research tools."""

    def __init__(self, url: str | None = None, allow_inprocess_fallback: bool = True):
        self.url = url or settings.deep_research_mcp_url
        self.allow_inprocess_fallback = allow_inprocess_fallback

    async def call_tool(self, tool_name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """Call a tool over SSE MCP, falling back to in-process execution if SSE is unavailable."""
        args = arguments or {}
        logger.info("Calling deep-research-mcp tool", tool=tool_name, args=args)

        try:
            async def _invoke_sse() -> dict[str, Any]:
                async with sse_client(self.url) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        res = await session.call_tool(tool_name, args)
                        text_parts: list[str] = []
                        if res and hasattr(res, "content"):
                            for item in res.content:
                                if hasattr(item, "text") and item.text is not None:
                                    text_parts.append(item.text)
                        raw_text = "\n".join(text_parts).strip()
                        parsed: Any = raw_text
                        if raw_text:
                            try:
                                parsed = json.loads(raw_text)
                            except json.JSONDecodeError:
                                parsed = raw_text
                        return {"status": "success", "transport": "sse", "data": parsed}

            return await asyncio.wait_for(_invoke_sse(), timeout=15.0)
        except Exception as sse_exc:
            logger.warning(
                "SSE deep-research-mcp call failed; checking in-process fallback",
                tool=tool_name,
                error=str(sse_exc),
            )
            if not self.allow_inprocess_fallback:
                return {"status": "error", "error": str(sse_exc), "data": None}

        fn = local_server.TOOL_REGISTRY.get(tool_name)
        if fn is None:
            return {"status": "error", "error": f"Unknown research tool: {tool_name}", "data": None}

        try:
            result = await asyncio.to_thread(fn, **args)
            return {"status": "success", "transport": "inprocess", "data": result}
        except Exception as exc:
            logger.error("In-process research tool execution failed", tool=tool_name, error=str(exc))
            return {"status": "error", "error": str(exc), "data": None}

    async def list_tools(self) -> list[dict[str, Any]]:
        """List available tools from SSE MCP or fall back to local registry metadata."""
        try:
            async def _fetch_tools() -> list[dict[str, Any]]:
                async with sse_client(self.url) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        res = await session.list_tools()
                        tools_list = []
                        if res and hasattr(res, "tools"):
                            for t in res.tools:
                                tools_list.append({
                                    "name": t.name,
                                    "description": t.description or "",
                                    "inputSchema": t.inputSchema,
                                })
                        return tools_list

            return await asyncio.wait_for(_fetch_tools(), timeout=10.0)
        except Exception as exc:
            logger.warning("Failed to list SSE research tools; using local registry", error=str(exc))
            return [
                {"name": name, "description": (fn.__doc__ or "").strip(), "inputSchema": {}}
                for name, fn in local_server.TOOL_REGISTRY.items()
            ]


research_mcp_client = ResearchMcpClient()
