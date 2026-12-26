"""Opens pages the way a phone user in India sees them."""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import sys
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from importlib.resources import files
from pathlib import Path

from playwright.async_api import (
    Browser,
    BrowserContext,
    Error,
    Page,
    Route,
    async_playwright,
)

from bharatready.languages import Language
from bharatready.models import TextItem
from bharatready.urls import unsafe_url

PHONE = (360, 800)


def script(name: str) -> str:
    """A script to run in the page, with the shared selector code filled in."""
    folder = files("bharatready")
    shared = folder.joinpath("selectors.js").read_text("utf-8")
    return folder.joinpath(name).read_text("utf-8").replace("/*SELECTORS*/", shared)


COLLECT_JS = script("collect.js")
# Requests that page code or a click can start, unlike images and styles.
_PROGRAM_REQUESTS = frozenset({"document", "xhr", "fetch", "eventsource", "ping", "other"})
_SECRET = re.compile(r"KEY|SECRET|TOKEN|PASSW|DATABASE|CREDENTIAL", re.IGNORECASE)
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def download(headless: bool) -> None:
    """Get the browser. Everything goes to stderr, because stdout may carry the MCP protocol."""
    print("Getting the browser for the checks. This happens only once.", file=sys.stderr)
    command = [sys.executable, "-m", "playwright", "install", "chromium"]
    if headless:
        command.append("--only-shell")  # Half the size, and enough without a window.
    if subprocess.run(command, stdin=subprocess.DEVNULL, stdout=2, check=False).returncode:
        raise ValueError(
            "The browser could not be downloaded. Check the internet connection, or set "
            "BHARATREADY_CHANNEL to chrome or msedge to use one you have."
        )


@asynccontextmanager
async def launch(
    headless: bool = True,
    proxy: str | None = None,
    args: Sequence[str] = (),
    install: bool = False,
) -> AsyncIterator[Browser]:
    """Start Chromium. BHARATREADY_CHANNEL=msedge uses an installed browser instead.

    install downloads Playwright's Chromium if it is missing.
    """
    # Pages come from strangers, so the browser never gets this program's keys.
    env = {k: v for k, v in os.environ.items() if not _SECRET.search(k)}
    if sys.platform == "linux":
        env.setdefault("FONTCONFIG_FILE", str(files("bharatready").joinpath("fonts.conf")))
    async with async_playwright() as p:

        async def start() -> Browser:
            return await p.chromium.launch(
                channel=os.environ.get("BHARATREADY_CHANNEL") or None,
                env={**env},
                headless=headless,
                proxy={"server": proxy} if proxy else None,
                args=list(args),
            )

        try:
            browser = await start()
        except Error as error:
            if not install or "playwright install" not in error.message:
                raise
            await asyncio.to_thread(download, headless)
            browser = await start()
        try:
            yield browser
        finally:
            await browser.close()


@asynccontextmanager
async def open_context(
    browser: Browser,
    lang: Language,
    *,
    viewport: tuple[int, int] = PHONE,
    cookie: tuple[str, str] | None = None,
    allow_requests: Sequence[str] = (),
    blocked: list[str] | None = None,
    session: Path | None = None,
    clicking: bool = False,
    may_open: Callable[[str], bool] | None = None,
) -> AsyncIterator[BrowserContext]:
    """A clean profile for one language that cannot change data on the site.

    session is a signed-in session saved by "bharatready login". clicking adds stricter
    rules, because a click can start requests that following links never would.
    """
    context = await browser.new_context(
        locale=lang.locale,
        timezone_id="Asia/Kolkata",
        viewport={"width": viewport[0], "height": viewport[1]},
        reduced_motion="reduce",
        service_workers="block",
        storage_state=session,
        accept_downloads=False,
    )
    if cookie:
        name, url = cookie
        await context.add_cookies([{"name": name, "value": lang.code, "url": url}])
    allowed = [re.compile(pattern) for pattern in allow_requests]

    async def guard(route: Route) -> None:
        request = route.request
        # Redirects do not pass here, so the runner also looks at where a page ended up.
        if may_open and request.resource_type == "document" and not may_open(request.url):
            await route.abort("blockedbyclient")
            return
        safe = request.method in SAFE_METHODS and not (
            clicking and request.resource_type in _PROGRAM_REQUESTS and unsafe_url(request.url)
        )
        if safe or any(p.search(request.url) for p in allowed):
            await route.fallback()
            return
        if blocked is not None:
            blocked.append(f"{request.method} {request.url}")
        await route.abort("blockedbyclient")

    await context.route("**/*", guard)
    if clicking:
        # Answered here and never connected, so no message reaches the server.
        await context.route_web_socket("**/*", lambda _: None)
    try:
        yield context
    finally:
        await context.close()


async def settle(page: Page) -> None:
    """Wait for web fonts, because fallback fonts have different sizes."""
    await page.evaluate("() => document.fonts.ready.then(() => true)")


async def collect(page: Page) -> list[TextItem]:
    return [TextItem.model_validate(item) for item in await page.evaluate(COLLECT_JS)]
