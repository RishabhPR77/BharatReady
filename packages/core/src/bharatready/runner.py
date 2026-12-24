"""Runs every check on every page in every language."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from playwright.async_api import Browser, BrowserContext, Page
from playwright.async_api import Error as PlaywrightError

from bharatready.browser import PHONE, collect, launch, open_context, settle
from bharatready.checks.run import check_items
from bharatready.checks.text import DEFAULT_KEEP
from bharatready.languages import Language, get_language
from bharatready.models import Issue, PageError, Report
from bharatready.urls import SiteUrls, normalise


@dataclass
class Options:
    url: str
    languages: list[str]
    source: str = "en"
    max_pages: int = 50
    concurrency: int = 4
    timeout_ms: int = 30_000
    viewport: tuple[int, int] = PHONE
    cookie: str | None = None
    keep: frozenset[str] = frozenset()
    allow_requests: list[str] = field(default_factory=list)
    out: Path | None = None
    wait_seconds: int = 0


class LoadError(Exception):
    pass


async def _load(page: Page, url: str, timeout_ms: int) -> None:
    """Open a page, trying once more if it fails."""
    for attempt in (1, 2):
        try:
            response = await page.goto(url, wait_until="load", timeout=timeout_ms)
            if response and response.status >= 400:
                raise LoadError(f"HTTP {response.status}")
            await settle(page)
            return
        except (PlaywrightError, LoadError) as error:
            if attempt == 2:
                raise LoadError(str(error).splitlines()[0]) from error


async def _wait_for_site(context: BrowserContext, url: str, seconds: int) -> None:
    """Give a site that was just started time to answer."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            response = await context.request.get(url, timeout=5_000, max_redirects=0)
            if response.status < 500:
                return
        except PlaywrightError:
            pass
        await asyncio.sleep(0.5)


async def crawl(context: BrowserContext, urls: SiteUrls, options: Options) -> tuple[
    list[str], list[PageError]
]:  # fmt: skip
    """Find pages by following links in the source language."""
    queue = deque([urls.start(options.source)])
    seen = set(queue)
    found: list[str] = []
    errors: list[PageError] = []
    page = await context.new_page()
    while queue and len(found) < options.max_pages:
        url = queue.popleft()
        try:
            await _load(page, url, options.timeout_ms)
        except LoadError as error:
            errors.append(PageError(lang=options.source, page=url, error=str(error)))
            continue
        found.append(url)
        links = await page.eval_on_selector_all("a[href]", "els => els.map(e => e.href)")
        for link in map(normalise, links):
            if link not in seen and urls.crawlable(link):
                seen.add(link)
                queue.append(link)
    await page.close()
    return found, errors


async def check_page(page: Page, lang: Language, url: str, options: Options) -> list[Issue]:
    keep = DEFAULT_KEEP | options.keep
    issues = check_items(await collect(page), lang, url, keep)
    if issues:
        # Measure again, so a layout that was still moving is not reported.
        await asyncio.sleep(0.25)
        again = check_items(await collect(page), lang, url, keep)
        stable = {i.fingerprint for i in again}
        issues = [i for i in issues if i.fingerprint in stable]
    return list({i.fingerprint: i for i in issues}.values())


async def _screenshot(page: Page, issue: Issue, folder: Path) -> str | None:
    x, y, w, h = issue.rect
    size = await page.evaluate(
        "() => [document.documentElement.scrollWidth, document.documentElement.scrollHeight]"
    )
    left, top = max(0, x - 16), max(0, y - 24)
    right, bottom = min(size[0], x + max(w, 40) + 16), min(size[1], y + max(h, 20) + 24)
    if right - left < 1 or bottom - top < 1:
        return None
    name = f"{issue.fingerprint}.png"
    await page.screenshot(
        path=folder / name,
        full_page=True,
        clip={"x": left, "y": top, "width": right - left, "height": min(bottom - top, 1200)},
    )
    return f"screenshots/{name}"


def _problem_key(issue: Issue) -> tuple[str, str]:
    return issue.kind, issue.selector


async def run(options: Options) -> Report:
    source = get_language(options.source)
    targets = [get_language(code) for code in options.languages]
    urls = SiteUrls(options.url, source.code)
    started, clock = datetime.now(UTC), time.monotonic()
    blocked: list[str] = []
    shots = options.out / "screenshots" if options.out else None
    if shots:
        shots.mkdir(parents=True, exist_ok=True)

    limit = asyncio.Semaphore(options.concurrency)
    found: dict[str, Issue] = {}
    errors: list[PageError] = []
    checked = 0

    async def check_one(
        context: BrowserContext, lang: Language, source_url: str, known: set[tuple[str, str]]
    ) -> list[Issue]:
        nonlocal checked
        url = urls.translate(source_url, lang.code)
        async with limit:
            page = await context.new_page()
            try:
                await _load(page, url, options.timeout_ms)
                issues = await check_page(page, lang, url, options)
                checked += 1
                if lang == source:
                    return issues
                for issue in issues:
                    if first := found.get(issue.fingerprint):
                        first.pages.append(url)
                        continue
                    issue.pages = [url]
                    issue.also_in_source = _problem_key(issue) in known
                    found[issue.fingerprint] = issue
                    if shots:
                        issue.screenshot = await _screenshot(page, issue, shots)
                return issues
            except (LoadError, PlaywrightError) as error:
                errors.append(PageError(lang=lang.code, page=url, error=str(error).splitlines()[0]))
                return []
            finally:
                await page.close()

    async def check_language(
        browser: Browser, lang: Language, pages: list[str], known: dict[str, set[tuple[str, str]]]
    ) -> dict[str, list[Issue]]:
        cookie = (options.cookie, urls.start(source.code)) if options.cookie else None
        async with open_context(
            browser, lang, viewport=options.viewport, cookie=cookie,
            allow_requests=options.allow_requests, blocked=blocked,
        ) as context:  # fmt: skip
            results = await asyncio.gather(
                *(check_one(context, lang, p, known.get(p, set())) for p in pages)
            )
        return dict(zip(pages, results, strict=True))

    async with launch() as browser:
        cookie = (options.cookie, urls.start(source.code)) if options.cookie else None
        async with open_context(
            browser, source, viewport=options.viewport, cookie=cookie,
            allow_requests=options.allow_requests, blocked=blocked,
        ) as context:  # fmt: skip
            await _wait_for_site(context, urls.start(source.code), options.wait_seconds)
            pages, crawl_errors = await crawl(context, urls, options)
        errors.extend(crawl_errors)
        # The source language is the control: its problems are not translation bugs.
        baseline = await check_language(browser, source, pages, {})
        known = {page: {_problem_key(i) for i in issues} for page, issues in baseline.items()}
        await asyncio.gather(*(check_language(browser, t, pages, known) for t in targets))

    order = {"breaks": 0, "warning": 1, "needs_review": 2}
    issues = sorted(
        found.values(), key=lambda i: (i.also_in_source, i.lang, order[i.severity], i.page)
    )
    for issue in issues:
        issue.pages.sort()
    return Report(
        url=options.url,
        source_lang=source.code,
        languages=[t.code for t in targets],
        started_at=started.isoformat(timespec="seconds"),
        seconds=round(time.monotonic() - clock, 1),
        pages_checked=checked,
        issues=issues,
        errors=errors,
        blocked_requests=sorted(set(blocked)),
    )
