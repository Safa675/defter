import asyncio
import base64
import io
import shutil
import sys

import pytest
from mcp import Client, StdioServerParameters

from defter.store import ROOT, refresh


def test_search_and_open_share_one_connection(tmp_path):
    playwright = pytest.importorskip("playwright.async_api")
    image_reader = pytest.importorskip("PIL.Image")
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    if not chrome or not shutil.which("node"):
        pytest.skip("requires local Chrome or Chromium and Node.js 22+")
    asyncio.run(check_search_and_open(tmp_path, playwright, image_reader, chrome))


async def check_search_and_open(tmp, playwright, image_reader, executable):
    origin = "https://photos.google.com"
    item = origin + "/photo/Example"
    content = "https://photos.fife.usercontent.google.com/example.svg"
    profile = tmp / "chrome-profile"
    db = tmp / "test.sqlite"
    refresh(db, tmp / "vault")
    chrome = await asyncio.create_subprocess_exec(
        executable, "--headless", "--no-first-run", "--no-default-browser-check",
        "--remote-debugging-address=127.0.0.1", "--remote-debugging-port=0",
        f"--user-data-dir={profile}", "about:blank",
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        endpoint = profile / "DevToolsActivePort"
        async with asyncio.timeout(10):
            while not endpoint.exists():
                await asyncio.sleep(0.05)
        port, path = endpoint.read_text().splitlines()
        async with playwright.async_playwright() as automation:
            browser = await automation.chromium.connect_over_cdp(f"ws://127.0.0.1:{port}{path}")
            context = browser.contexts[0]
            await context.route("**/*", lambda route: route.abort())
            await context.route(origin + "/search/example", lambda route: route.fulfill(
                content_type="text/html",
                body='<a href="/search/example/photo/Example">First</a><a href="/photo/Example">Duplicate</a>',
            ))
            await context.route(item, lambda route: route.fulfill(
                content_type="text/html", body=f'<img src="{content}" width="300" height="200">',
            ))
            await context.route(content, lambda route: route.fulfill(
                content_type="image/svg+xml",
                body='<svg xmlns="http://www.w3.org/2000/svg" width="300" height="200">'
                     '<rect width="300" height="200" fill="red"/></svg>',
            ))
            baseline_tabs = len(context.pages)
            params = StdioServerParameters(command=sys.executable, cwd=ROOT, args=[
                "-m", "defter", "serve", "--db", str(db), "--google-photos-profile", str(profile),
            ])
            async with Client(params) as client:
                found = await client.call_tool("search_google_photos", {"query": "example"})
                assert not found.is_error
                assert [result["url"] for result in found.structured_content["result"]] == [item]
                # A fresh connection would need to read this file again.
                endpoint.rename(profile / "hidden-endpoint")
                opened = await client.call_tool("open_google_photo", {"url": item})
                assert not opened.is_error
                preview, = [block for block in opened.content if block.type == "image"]
                assert preview.mime_type == "image/jpeg"
                with image_reader.open(io.BytesIO(base64.b64decode(preview.data))) as image:
                    assert image.format == "JPEG" and image.size == (300, 200)
                    red, green, blue = image.getpixel((150, 100))
                    assert red > 245 and max(green, blue) < 10
            assert len(context.pages) == baseline_tabs
    finally:
        if chrome.returncode is None:
            chrome.terminate()
        await chrome.wait()
