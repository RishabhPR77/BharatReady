"""Opens pages the way a phone user in India sees them."""

from __future__ import annotations

import os
import re
import sys
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from importlib.resources import files

from playwright.async_api import Browser, BrowserContext, Page, Route, async_playwright

from bharatready.languages import Language
from bharatready.models import TextItem

PHONE = (360, 800)
COLLECT_JS = files("bharatready").joinpath("collect.js").read_text("utf-8")
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


@asynccontextmanager
async def launch() -> AsyncIterator[Browser]:
    """Start Chromium. BHARATREADY_CHANNEL=msedge uses an installed browser instead."""
    env = dict(os.environ)
    if sys.platform == "linux":
        env.setdefault("FONTCONFIG_FILE", str(files("bharatready").joinpath("fonts.conf")))
    async with async_playwright() as p:
        browser = await p.chromium.launch(
            channel=os.environ.get("BHARATREADY_CHANNEL") or None,
            env={**env},
        )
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
) -> AsyncIterator[BrowserContext]:
    """A clean profile for one language that cannot change data on the site."""
    context = await browser.new_context(
        locale=lang.locale,
        timezone_id="Asia/Kolkata",
        viewport={"width": viewport[0], "height": viewport[1]},
        reduced_motion="reduce",
        service_workers="block",
    )
    if cookie:
        name, url = cookie
        await context.add_cookies([{"name": name, "value": lang.code, "url": url}])
    allowed = [re.compile(pattern) for pattern in allow_requests]

    async def guard(route: Route) -> None:
        request = route.request
        if request.method in SAFE_METHODS or any(p.search(request.url) for p in allowed):
            await route.fallback()
            return
        if blocked is not None:
            blocked.append(f"{request.method} {request.url}")
        await route.abort("blockedbyclient")

    await context.route("**/*", guard)
    try:
        yield context
    finally:
        await context.close()


async def settle(page: Page) -> None:
    """Wait for web fonts, because fallback fonts have different sizes."""
    await page.evaluate("() => document.fonts.ready.then(() => true)")


async def collect(page: Page) -> list[TextItem]:
    return [TextItem.model_validate(item) for item in await page.evaluate(COLLECT_JS)]
