"""Read-only MCP tools for the signed-in local Google Photos browser."""
from __future__ import annotations

import json
import re
import subprocess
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


def _run_browser(profile: Path, request: dict):
    try:
        result = subprocess.run(
            ["node", str(_BROWSER), str(profile)], input=json.dumps(request), text=True,
            capture_output=True, timeout=40,
        )
    except FileNotFoundError:
        raise ToolError("Google Photos access requires Node.js 22 or newer on this computer.") from None
    except subprocess.TimeoutExpired:
        raise ToolError("The local Google Photos browser timed out.") from None
    if result.returncode:
        raise ToolError(result.stderr.strip() or "The local Google Photos browser failed.")
    return json.loads(result.stdout)


def register(server: MCPServer, profile: Path) -> None:
    read_only = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=True)

    @server.tool(annotations=read_only)
    def search_google_photos(query: str, limit: int = 10) -> list[GooglePhoto]:
        """Search the owner's live Google Photos library. Pass a returned URL to open_google_photo to see the image."""
        query = query.strip()
        if not query or len(query) > 250 or not 1 <= limit <= 30:
            raise ToolError("Give a query of 1–250 characters and a limit of 1–30 results.")
        return _run_browser(profile, {"action": "search", "query": query, "limit": limit})

    @server.tool(annotations=read_only, structured_output=False)
    def open_google_photo(url: str) -> CallToolResult:
        """Open a photo from search_google_photos and return a viewable JPEG preview to the agent."""
        if not _PHOTO_URL.fullmatch(url):
            raise ToolError("Use a Google Photos item URL returned by search_google_photos.")
        image = _run_browser(profile, {"action": "open", "url": url})
        return CallToolResult(content=[
            TextContent(type="text", text=url),
            ImageContent(type="image", data=image, mime_type="image/jpeg"),
        ])
