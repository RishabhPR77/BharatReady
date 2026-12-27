"""Runs every check on every page in every language."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from playwright.async_api import Browser, BrowserContext, Page
from playwright.async_api import Error as PlaywrightError
from pydantic import BaseModel

from bharatready.advice import MeaningReview, shorter
from bharatready.browser import PHONE, collect, launch, open_context, settle
from bharatready.checks.pairs import MeaningModel, compare
from bharatready.checks.run import check_items
from bharatready.checks.text import DEFAULT_KEEP
from bharatready.explore import StepFailed, View, click, explore
from bharatready.fix import LAYOUT_KINDS, Fixer, apply_css
from bharatready.glossary import Glossary
from bharatready.languages import Language, get_language, script_counts
from bharatready.llm import AiError, Llm
from bharatready.models import Issue, PageError, Report, TextItem
from bharatready.shorten import Shortener
from bharatready.source import SourceTree
from bharatready.urls import SiteUrls, normalise


class SavedControl(BaseModel):
    problems: list[tuple[str, str]] = []
    texts: list[tuple[str, str, str]] = []


class Progress(BaseModel):
    """Everything needed to go on after a crash, without opening finished pages again."""

    views: list[View] = []
    control: dict[int, SavedControl] = {}
    # Finished views, as "language:number".
    done: list[str] = []
    found: list[Issue] = []
    texts: dict[str, list[str]] = {}
    errors: list[PageError] = []
    skipped: list[PageError] = []
    blocked: list[str] = []
    notes: list[str] = []
    checked: int = 0
    # Page views needed in total. Zero until the pages are known.
    total: int = 0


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
    glossary: Glossary | None = None
    model: MeaningModel | None = None
    # Views to open by clicking, at most. Zero means follow links only.
    explore: int = 0
    session: Path | None = None
    fix: bool = False
    source_tree: SourceTree | None = None
    # Used only to suggest shorter wording. Its opinions are added after the run.
    llm: Llm | None = None
    # Our own small model for the same job, on this computer. Tried before the AI company.
    shortener: Shortener | None = None
    # Let the AI model read every translation, not only the unclear ones.
    ai_meaning: bool = False
    # Which addresses a page may lead to. None means any. Without it, a page could send whoever
    # chose the address, such as an AI assistant, to a site the user never allowed.
    may_open: Callable[[str], bool] | None = None
    # Settings for the browser itself, used by the hosted version.
    proxy: str | None = None
    browser_args: Sequence[str] = ()
    # Download the browser if it is missing.
    install: bool = False
    # Where to go on from, and what to call whenever a page is finished.
    resume: Progress | None = None
    save: Callable[[Progress], Awaitable[None]] | None = None


class LoadError(Exception):
    pass


class LeftSite(LoadError):
    pass


def _stay(page: Page, options: Options) -> None:
    """Stop if the page has moved to an address that is not allowed."""
    if options.may_open and not options.may_open(page.url):
        raise LeftSite("The page led to another site, which is not allowed.")


async def _load(page: Page, url: str, options: Options) -> None:
    """Open a page, trying once more if it fails."""
    for attempt in (1, 2):
        try:
            response = await page.goto(url, wait_until="load", timeout=options.timeout_ms)
            _stay(page, options)
            if response and response.status >= 400:
                raise LoadError(f"HTTP {response.status}")
            await settle(page)
            return
        except LeftSite:
            raise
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
            await _load(page, url, options)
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


async def check_page(
    page: Page, lang: Language, url: str, options: Options, english: Texts | None = None
) -> tuple[list[Issue], Texts]:
    keep = DEFAULT_KEEP | options.keep
    items = await collect(page)
    issues = check_items(items, lang, url, keep)
    if issues:
        # Measure again, so a layout that was still moving is not reported.
        await asyncio.sleep(0.25)
        again = check_items(await collect(page), lang, url, keep)
        stable = {i.fingerprint for i in again}
        issues = [i for i in issues if i.fingerprint in stable]
    if english:
        # The model takes a while, so it must not hold up the other pages.
        issues += await asyncio.to_thread(compare_page, items, english, lang, url, options)
    return list({i.fingerprint: i for i in issues}.values()), texts_of(items)


# Whether a text can be seen: it is there, not faded out, and nothing lies on top of it.
_SHOWS = """(element, text) => {
    if (!element.checkVisibility({ opacityProperty: true, visibilityProperty: true })) return false;
    const names = element.getAttributeNames();
    const said = [element.textContent, ...names.map((name) => element.getAttribute(name))];
    if (!said.some((part) => part.replace(/\\s+/g, " ").includes(text))) return false;
    element.scrollIntoView({ block: "center", behavior: "instant" });
    const box = element.getBoundingClientRect();
    const top = document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2);
    return !!top && (element.contains(top) || top.contains(element));
}"""


async def _screenshot(page: Page, issue: Issue, folder: Path, suffix: str = "") -> str | None:
    x, y, w, h = issue.rect
    # The surroundings of a text say what it is for. A layout problem is about the text alone.
    beside, above = (16, 24) if suffix or w or h else (90, 70)
    if suffix or not (w or h):
        # The repaired text usually takes more room than the broken one did. And a problem
        # that the AI model found comes without a place.
        element = page.locator(issue.selector).first
        if not suffix and not (
            await element.count() and await element.evaluate(_SHOWS, " ".join(issue.text.split()))
        ):
            return None  # The page has moved on. Better no picture than one of something else.
        box = await element.bounding_box()
        if not box and not suffix:
            return None
        scroll = await page.evaluate("() => [scrollX, scrollY]")
        if box:
            x, y = box["x"] + scroll[0], box["y"] + scroll[1]
            w, h = box["width"], box["height"]
    size = await page.evaluate(
        "() => [document.documentElement.scrollWidth, document.documentElement.scrollHeight]"
    )
    left, top = max(0, x - beside), max(0, y - above)
    right, bottom = min(size[0], x + max(w, 40) + beside), min(size[1], y + max(h, 20) + above)
    if right - left < 1 or bottom - top < 1:
        return None
    name = f"{issue.fingerprint}{suffix}.png"
    await page.screenshot(
        path=folder / name,
        full_page=True,
        clip={"x": left, "y": top, "width": right - left, "height": min(bottom - top, 1200)},
    )
    return f"screenshots/{name}"


# English text by element, from the same page in the source language.
Texts = dict[tuple[str, str], str]


def texts_of(items: list[TextItem]) -> Texts:
    return {(i.selector, i.source): i.text for i in items if i.translatable and not i.code}


def compare_page(
    items: list[TextItem], english: Texts, lang: Language, url: str, options: Options
) -> list[Issue]:
    """Compare each text with the English in the same place on the page."""
    issues = []
    # Without any text in the target script there is no translation to judge.
    pairs = [
        (item, original)
        for item in items
        if (original := english.get((item.selector, item.source)))
        and script_counts(item.text).get(lang.script)
    ]
    if options.model:
        options.model.warm([item.text for item, _ in pairs], lang.code)
    for item, original in pairs:
        for kind, severity, detail in compare(
            original, item.text, lang, glossary=options.glossary, model=options.model
        ):
            issues.append(
                Issue(kind=kind, severity=severity, detail=detail, lang=lang.code, page=url,
                      selector=item.selector, text=item.text, rect=item.rect, english=original)
            )  # fmt: skip
    return issues


def _problem_key(issue: Issue) -> tuple[str, str]:
    return issue.kind, issue.selector


@dataclass
class Control:
    """What the source language shows on one page."""

    problems: set[tuple[str, str]] = field(default_factory=set)
    texts: Texts = field(default_factory=dict)


def _stopping() -> bool:
    task = asyncio.current_task()
    return bool(task and task.cancelling())


def once(issues: list[Issue]) -> list[Issue]:
    """A translation is one text in the site's files, so its meaning is one problem, however
    many places show it."""
    kept: dict[object, Issue] = {}
    for issue in issues:
        text = " ".join(issue.text.split())
        key = (issue.lang, text, issue.english) if issue.kind == "meaning" else issue.fingerprint
        first = kept.setdefault(key, issue)
        if first is not issue:
            first.pages = sorted({*first.pages, first.page, *issue.pages, issue.page})
            first.opinion = first.opinion or issue.opinion
    return list(kept.values())


async def run(options: Options) -> Report:
    return await _Run(options).report()


class _Run:
    def __init__(self, options: Options) -> None:
        self.options = options
        self.source = get_language(options.source)
        self.targets = [get_language(code) for code in options.languages]
        self.urls = SiteUrls(options.url, self.source.code)
        self.limit = asyncio.Semaphore(options.concurrency)
        self.found: dict[str, Issue] = {}
        self.errors: list[PageError] = []
        self.skipped: list[PageError] = []
        self.blocked: list[str] = []
        self.notes: list[str] = []
        self.texts: dict[str, set[str]] = {}
        self.checked = 0
        self.done: list[str] = []
        self.views: list[View] = []
        self.control: dict[View, Control] = {}
        self.reader = MeaningReview(options.llm) if options.llm and options.ai_meaning else None
        if old := options.resume:
            self.found = {i.fingerprint: i for i in old.found}
            self.errors, self.skipped = list(old.errors), list(old.skipped)
            self.blocked, self.notes = list(old.blocked), list(old.notes)
            self.texts = {lang: set(texts) for lang, texts in old.texts.items()}
            self.checked = old.checked
            self.done, self.views = list(old.done), list(old.views)
            self.control = {
                old.views[n]: Control(set(c.problems), {(a, b): t for a, b, t in c.texts})
                for n, c in old.control.items()
            }
        self._saving = asyncio.Lock()
        self.shots = options.out / "screenshots" if options.out else None
        if self.shots:
            self.shots.mkdir(parents=True, exist_ok=True)

    def context(
        self, browser: Browser, lang: Language
    ) -> AbstractAsyncContextManager[BrowserContext]:
        o = self.options
        start = self.urls.start(self.source.code)
        return open_context(
            browser, lang, viewport=o.viewport, cookie=(o.cookie, start) if o.cookie else None,
            allow_requests=o.allow_requests, blocked=self.blocked, session=o.session,
            clicking=o.explore > 0, may_open=o.may_open,
        )  # fmt: skip

    async def finished(self, lang: Language, view: View) -> None:
        self.done.append(f"{lang.code}:{self.views.index(view)}")
        await self.save()

    async def save(self) -> None:
        if not self.options.save:
            return
        async with self._saving:
            await self.options.save(
                Progress(
                    views=self.views, done=self.done, found=list(self.found.values()),
                    control={
                        self.views.index(v): SavedControl(
                            problems=sorted(c.problems),
                            texts=[(a, b, t) for (a, b), t in c.texts.items()],
                        )
                        for v, c in self.control.items()
                    },
                    texts={lang: sorted(texts) for lang, texts in self.texts.items()},
                    errors=self.errors, skipped=self.skipped, blocked=self.blocked,
                    notes=self.notes, checked=self.checked,
                    total=len(self.views) * (len(self.targets) + 1),
                )
            )  # fmt: skip

    async def load(self, page: Page, url: str) -> None:
        await _load(page, url, self.options)

    async def open(self, page: Page, view: View, lang: Language) -> str:
        url = self.urls.translate(view.url, lang.code)
        await self.load(page, url)
        for selector in view.clicks:
            await click(page, selector)
        return url

    async def check(
        self, context: BrowserContext, lang: Language, view: View, control: Control
    ) -> Control:
        url = self.urls.translate(view.url, lang.code)
        if f"{lang.code}:{self.views.index(view)}" in self.done:
            return self.control.get(view, Control())
        async with self.limit:
            page = await context.new_page()
            try:
                await self.open(page, view, lang)
                issues, texts = await check_page(page, lang, url, self.options, control.texts)
                # A script can also move the page after it has loaded.
                _stay(page, self.options)
                self.checked += 1
                if lang == self.source:
                    self.control[view] = Control({_problem_key(i) for i in issues}, texts)
                    return self.control[view]
                if self.reader:
                    issues = await self.read(issues, texts, control.texts, lang, url)
                self.texts.setdefault(lang.code, set()).update(
                    f"{selector}|{text}" for (selector, _), text in texts.items()
                )
                new = []
                for issue in issues:
                    if first := self.found.get(issue.fingerprint):
                        if url not in first.pages:
                            first.pages.append(url)
                        continue
                    issue.pages, issue.steps = [url], list(view.labels)
                    issue.also_in_source = _problem_key(issue) in control.problems
                    self.found[issue.fingerprint] = issue
                    new.append(issue)
                    if self.shots:
                        issue.screenshot = await _screenshot(page, issue, self.shots)
                if self.options.fix:
                    bugs = [i for i in new if not i.also_in_source]
                    await self.repair(page, lang, bugs, control.texts)
            except StepFailed as error:
                self.skipped.append(PageError(lang=lang.code, page=url, error=str(error)))
            except (LoadError, PlaywrightError) as error:
                message = str(error).splitlines()[0]
                self.errors.append(PageError(lang=lang.code, page=url, error=message))
            finally:
                await page.close()
                # Also after a failure, which is written down. Not when the run is stopped.
                if not _stopping():
                    await self.finished(lang, view)
        return Control()

    async def read(
        self, issues: list[Issue], texts: Texts, english: Texts, lang: Language, url: str
    ) -> list[Issue]:
        """Add what the AI model thinks is translated wrongly."""
        assert self.reader
        pairs = [
            (TextItem(selector=key[0], text=text, rect=(0, 0, 0, 0)), english[key])
            for key, text in texts.items()
            if key in english and script_counts(text).get(lang.script)
        ]
        found = await asyncio.to_thread(self.reader.check, pairs, lang.code, url)
        if self.reader.stopped:
            self.notes.append(f"The AI did not read every text: {self.reader.stopped}")
        known = {i.fingerprint: i for i in issues}
        for issue in found:
            if same := known.get(issue.fingerprint):
                same.opinion = issue.opinion
            else:
                known[issue.fingerprint] = issue
        return list(known.values())

    async def repair(self, page: Page, lang: Language, issues: list[Issue], english: Texts) -> None:
        fixer = Fixer(page, lang, DEFAULT_KEEP | self.options.keep)
        for issue in issues:
            issue.fix = await fixer.attempt(issue)
            if issue.fix and self.shots:
                issue.fix.screenshot = await _screenshot(page, issue, self.shots, "-fixed")
        # New wording is the last resort: only for text that no style change could fit.
        for issue in issues:
            original = english.get((issue.selector, "text"))
            llm, own = self.options.llm, self.options.shortener
            if not original or issue.kind != "cut_off" or issue.fix:
                continue
            if own:
                options = await asyncio.to_thread(
                    own.shorter, original, issue.text, lang.code, self.options.glossary
                )
                issue.wording = await fixer.fitting(issue, options)
            if llm and not issue.wording:
                try:
                    options = await asyncio.to_thread(
                        shorter, llm, original, issue.text, lang.code, self.options.glossary
                    )
                except AiError as error:
                    self.notes.append(f"No shorter wording for some texts: {error}")
                    return
                issue.wording = await fixer.fitting(issue, options)

    async def check_language(
        self, browser: Browser, lang: Language, views: list[View], control: dict[View, Control]
    ) -> dict[View, Control]:
        async with self.context(browser, lang) as context:
            results = await asyncio.gather(
                *(self.check(context, lang, v, control.get(v, Control())) for v in views)
            )
        return dict(zip(views, results, strict=True))

    async def confirm(self, browser: Browser, lang: Language, views: list[View]) -> None:
        """Open every view again with all repairs in place. Only repairs that hold count."""
        fixes = [i.fix for i in self.found.values() if i.lang == lang.code and i.fix]
        if not fixes:
            return
        css = "\n".join(dict.fromkeys(f.css for f in fixes))
        before = {i.fingerprint for i in self.found.values()}
        repaired = {i.fingerprint for i in self.found.values() if i.lang == lang.code and i.fix}
        bad: set[str] = set()
        broke_something = False

        async def look(context: BrowserContext, view: View) -> None:
            nonlocal broke_something
            async with self.limit:
                page = await context.new_page()
                try:
                    url = await self.open(page, view, lang)
                    await apply_css(page, css)
                    now, _ = await check_page(page, lang, url, self.options)
                    layout = {i.fingerprint for i in now if i.kind in LAYOUT_KINDS}
                    bad.update(layout & repaired)
                    broke_something |= bool(layout - before)
                except StepFailed:
                    pass  # The first visit skipped this view too.
                except (LoadError, PlaywrightError):
                    broke_something = True  # Not seen, so not proven.
                finally:
                    await page.close()

        async with self.context(browser, lang) as context:
            await asyncio.gather(*(look(context, v) for v in views))
        for issue in self.found.values():
            if issue.fix and issue.lang == lang.code:
                issue.fix.verified = not broke_something and issue.fingerprint not in bad

    async def find_views(self, browser: Browser) -> None:
        options = self.options
        async with self.context(browser, self.source) as context:
            await _wait_for_site(context, self.urls.start(self.source.code), options.wait_seconds)
            pages, self.errors = await crawl(context, self.urls, options)
            views: list[View] = []
            if options.explore:
                page = await context.new_page()
                views, more = await explore(page, pages, self.urls, self.load, options.explore)
                pages += more[: max(0, options.max_pages - len(pages))]
                await page.close()
            self.views = list(dict.fromkeys([*map(View, pages), *views]))
        await self.save()

    async def report(self) -> Report:
        options, source = self.options, self.source
        started, clock = datetime.now(UTC), time.monotonic()
        async with launch(
            proxy=options.proxy, args=options.browser_args, install=options.install
        ) as browser:
            if not self.views:
                await self.find_views(browser)
            views = self.views
            # The source language is the control: its problems are not translation bugs.
            control = await self.check_language(browser, source, views, {})
            await asyncio.gather(
                *(self.check_language(browser, t, views, control) for t in self.targets)
            )
            if options.fix:
                await asyncio.gather(*(self.confirm(browser, t, views) for t in self.targets))

        order = {"breaks": 0, "warning": 1, "needs_review": 2}
        issues = sorted(
            once(list(self.found.values())),
            key=lambda i: (i.also_in_source, i.lang, order[i.severity], i.page),
        )
        for issue in issues:
            issue.pages.sort()
            if options.source_tree:
                issue.source = options.source_tree.locate(issue)
        return Report(
            url=options.url,
            source_lang=source.code,
            languages=[t.code for t in self.targets],
            started_at=started.isoformat(timespec="seconds"),
            seconds=round(time.monotonic() - clock, 1),
            pages_checked=self.checked,
            texts={lang: len(texts) for lang, texts in self.texts.items()},
            issues=issues,
            errors=self.errors,
            skipped=self.skipped,
            notes=list(dict.fromkeys(self.notes)),
            blocked_requests=sorted(set(self.blocked)),
        )
