"""Read-only MCP tools for the signed-in local Google Photos browser."""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import TypedDict

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, ImageContent, TextContent, ToolAnnotations

_BROWSER = Path(__file__).with_name("google_photos_browser.mjs")
_PHOTO_URL = re.compile(r"https://photos\.google\.com/(?:u/[0-9]+/)?photo/[A-Za-z0-9_-]+")


class GooglePhoto(TypedDict):
    url: str
    label: str


class BrowserSession:
    """One browser connection shared by the tools for the lifetime of their MCP server."""

    def __init__(self, profile: Path):
        self.profile = profile
        self.process: asyncio.subprocess.Process | None = None
        self.lock = asyncio.Lock()

    async def request(self, request: dict):
        async with self.lock:
            if self.process is None or self.process.returncode is not None:
                try:
                    self.process = await asyncio.create_subprocess_exec(
                        "node", str(_BROWSER), str(self.profile), stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.PIPE, limit=12 * 1024 * 1024,
                    )
                except FileNotFoundError:
                    raise ToolError("Google Photos access requires Node.js 22 or newer.") from None
            process = self.process
            try:
                process.stdin.write(json.dumps(request).encode() + b"\n")
                await process.stdin.drain()
                line = await asyncio.wait_for(process.stdout.readline(), timeout=80)
                if not line:
                    raise BrokenPipeError
                reply = json.loads(line)
            except (OSError, ValueError, TimeoutError, asyncio.CancelledError) as error:
                # A cancelled request can leave its reply in the pipe for the next caller.
                if process.returncode is None:
                    try:
                        process.terminate()
                    except ProcessLookupError:
                        pass
                await process.wait()
                self.process = None
                if isinstance(error, asyncio.CancelledError):
                    raise
                raise ToolError("The local Google Photos browser connection ended.") from None
            if "error" in reply:
                raise ToolError(reply["error"])
            return reply["result"]


def register(server: MCPServer, profile: Path) -> None:
    browser = BrowserSession(profile)
    read_only = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=True)

    @server.tool(annotations=read_only)
    async def search_google_photos(query: str, limit: int = 10) -> list[GooglePhoto]:
        """Search the owner's live Google Photos library. Pass a returned URL to open_google_photo to see the image."""
        query = query.strip()
        if not query or len(query) > 250 or not 1 <= limit <= 30:
            raise ToolError("Give a query of 1–250 characters and a limit of 1–30 results.")
        return await browser.request({"action": "search", "query": query, "limit": limit})

    @server.tool(annotations=read_only, structured_output=False)
    async def open_google_photo(url: str) -> CallToolResult:
        """Open a photo from search_google_photos and return a viewable JPEG preview to the agent."""
        if not _PHOTO_URL.fullmatch(url):
            raise ToolError("Use a Google Photos item URL returned by search_google_photos.")
        image = await browser.request({"action": "open", "url": url})
        return CallToolResult(content=[
            TextContent(type="text", text=url),
            ImageContent(type="image", data=image, mime_type="image/jpeg"),
        ])
