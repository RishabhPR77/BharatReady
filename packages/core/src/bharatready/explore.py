"""Opens menus, tabs and dialogs that following links does not reach.

The site is explored once, in its original language. Each find is saved as a list of
clicks, which is then repeated in every language.

Three layers keep this safe. The network guard in browser.py is the one that counts: it
stops every request that could change data. The word list here only avoids pointless
clicks, because words are easy to miss. Confirmation boxes are always declined.
"""

from __future__ import annotations

import re
import unicodedata
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page
from pydantic import BaseModel

from bharatready.browser import collect, script, settle
from bharatready.urls import SiteUrls, normalise

CONTROLS_JS = script("controls.js")
MAX_DEPTH = 2
CLICK_MS = 3_000

_RISKY_ENGLISH = re.compile(
    r"(?<![a-z])(?:delete|remove|trash|erase|log-?\s?out|sign-?\s?out|pay|buy|purchase|"
    r"place-?\s?order|confirm|submit|send|unsubscribe|deactivate|cancel)(?![a-z])",
    re.IGNORECASE,
)
# Hindi and Marathi, Tamil, Bengali. Compared after fold(), so one spelling is enough.
_RISKY_INDIAN = (
    "हटा", "मिटा", "डिलीट", "लॉग आउट", "साइन आउट", "भुगतान करें", "रद्द", "खरीदें", "ऑर्डर करें",
    "நீக்கு", "அழி", "வெளியேறு", "ரத்து", "செலுத்து", "வாங்கு",
    "মুছ", "ডিলিট", "লগ আউট", "সাইন আউট", "বাতিল", "সরান", "পেমেন্ট করুন", "কিনুন",
)  # fmt: skip


def fold(text: str) -> str:
    """Make spelling variants equal: हटाएँ and हटाएं, लॉग आउट and लॉगआउट."""
    text = unicodedata.normalize("NFD", text).replace("ँ", "ं")
    return "".join(c for c in text if c not in "\u093c\u09bc\u200c\u200d" and not c.isspace())


_RISKY_FOLDED = tuple(map(fold, _RISKY_INDIAN))


def risky(label: str, names: str = "") -> bool:
    # deleteItem and delete_item should both read as separate words.
    names = re.sub(r"([a-z])([A-Z])", r"\1 \2", names).replace("_", " ")
    folded = fold(label)
    return bool(
        _RISKY_ENGLISH.search(label)
        or _RISKY_ENGLISH.search(names)
        or any(word in folded for word in _RISKY_FOLDED)
    )


class Control(BaseModel):
    selector: str
    label: str
    names: str
    shared: bool


@dataclass(frozen=True)
class View:
    """A page, or what a page shows after some clicks."""

    url: str
    clicks: tuple[str, ...] = ()
    labels: tuple[str, ...] = ()


class StepFailed(Exception):
    pass


async def controls(page: Page) -> list[Control]:
    return [Control.model_validate(c) for c in await page.evaluate(CONTROLS_JS)]


async def click(page: Page, selector: str) -> None:
    """Click a control, after checking its label again in the language being shown."""
    found = next((c for c in await controls(page) if c.selector == selector), None)
    if found is None:
        raise StepFailed(f"Nothing to click at {selector}.")
    if risky(found.label, found.names):
        raise StepFailed(f"“{found.label}” may change something, so it was not clicked.")
    try:
        await page.locator(selector).click(timeout=CLICK_MS, no_wait_after=True)
    except PlaywrightError as error:
        raise StepFailed(f"Could not click {selector}: {str(error).splitlines()[0]}") from error
    # Time for a menu to open or a small request to finish.
    await page.wait_for_timeout(300)
    await settle(page)


async def _shown(page: Page) -> set[tuple[str, str]]:
    return {(i.selector, i.text) for i in await collect(page)}


async def explore(
    page: Page,
    pages: list[str],
    urls: SiteUrls,
    load: Callable[[Page, str], Awaitable[None]],
    max_views: int,
) -> tuple[list[View], list[str]]:
    """Return the views that clicking opened, and pages that no link pointed to."""
    views: list[View] = []
    more: list[str] = []
    tried: set[tuple[str, str]] = set()
    known, queue = set(pages), deque(View(url) for url in pages)
    clicks_left = max_views * 5
    while queue:
        start = queue.popleft()
        try:
            await load(page, start.url)
            for selector in start.clicks:
                await click(page, selector)
            before = await _shown(page)
            choices = [c for c in await controls(page) if not risky(c.label, c.names)]
        except (StepFailed, PlaywrightError, OSError):
            continue
        for choice in choices:
            # The header is the same everywhere, so its menus are opened once.
            key = (choice.selector, "" if choice.shared else start.url)
            if key in tried or len(views) >= max_views or clicks_left <= 0:
                continue
            tried.add(key)
            clicks_left -= 1
            try:
                # Start fresh, so earlier clicks cannot affect this one.
                await load(page, start.url)
                for selector in (*start.clicks, choice.selector):
                    await click(page, selector)
                here = normalise(page.url)
                if here != normalise(start.url):
                    if here not in known and urls.crawlable(here):
                        known.add(here)
                        more.append(here)
                        queue.append(View(here))
                    continue
                if not await _shown(page) - before:
                    continue
            except (StepFailed, PlaywrightError, OSError):
                continue
            label = choice.label or choice.selector
            view = View(start.url, (*start.clicks, choice.selector), (*start.labels, label[:60]))
            views.append(view)
            if len(view.clicks) < MAX_DEPTH:
                queue.append(view)
    return views, more
