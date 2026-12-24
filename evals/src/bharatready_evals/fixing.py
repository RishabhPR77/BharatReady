"""Plants layout bugs in the demo shop, lets the fixer repair them, and judges by pixels.

The fixer decides from measurements. This judge does not: it draws the repaired page with
the overflow hidden and shown. If the two pictures match, no text is lost any more.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import threading
import time
from collections import Counter
from contextlib import AsyncExitStack
from urllib.parse import quote

from bharatready.browser import collect, launch, open_context, settle
from bharatready.checks.run import check_items
from bharatready.checks.text import DEFAULT_KEEP
from bharatready.fix import Fixer
from bharatready.languages import get_language
from demo_shop.server import serve
from playwright.async_api import BrowserContext, Page

from bharatready_evals.bench import (
    APPLY_CSS,
    CLEAR_LOSS_PX,
    PLAIN_CSS,
    SHOW_ALL,
    _changed,
    _pixels,
    wilson,
)
from bharatready_evals.variants import LANGS, Variant, all_variants

READ_STYLE = 't => document.querySelector(`[data-testid="${t}"]`).style.cssText'


async def _lost(page: Page, target: str) -> int:
    await page.add_style_tag(content=PLAIN_CSS)
    before = await _pixels(page)
    await page.evaluate(SHOW_ALL, target)
    return _changed(before, await _pixels(page))


async def _one(page: Page, base: str, v: Variant) -> str | None:
    """What happened to one bug. None means the page had no clear, detected bug."""
    address = f"{base}/{v.lang}/{v.path}"
    await page.goto(address)
    await settle(page)
    await page.evaluate(APPLY_CSS, [v.target, v.css])
    # Plant it again as a rule in the stylesheet, which is where real bugs live.
    css = await page.evaluate(READ_STYLE, v.target)
    address += "?bugs=" + quote(json.dumps([{"target": v.target, "css": css}]))

    async def reopen() -> None:
        await page.goto(address)
        await settle(page)

    await reopen()
    if await _lost(page, v.target) < CLEAR_LOSS_PX:
        return None
    await reopen()
    lang = get_language(v.lang)
    selector = f'[data-testid="{v.target}"]'
    issues = [
        i
        for i in check_items(await collect(page), lang, "")
        if i.selector == selector and i.kind in ("clipped", "cut_off")
    ]
    if not issues:
        return None
    fixer = Fixer(page, lang, DEFAULT_KEEP)
    fixes = [await fixer.attempt(i) for i in issues]
    if not all(fixes):
        return "no repair"
    return "repaired" if await _lost(page, v.target) < CLEAR_LOSS_PX else "wrongly accepted"


async def run(variants: list[Variant], workers: int) -> list[tuple[Variant, str]]:
    server = serve()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    results: list[tuple[Variant, str]] = []
    queue = iter(variants)

    async def worker(contexts: dict[str, BrowserContext]) -> None:
        pages = {lang: await context.new_page() for lang, context in contexts.items()}
        for v in queue:
            if outcome := await _one(pages[v.lang], base, v):
                results.append((v, outcome))

    async with launch() as browser, AsyncExitStack() as stack:
        contexts = {
            lang: await stack.enter_async_context(open_context(browser, get_language(lang)))
            for lang in LANGS
        }
        await asyncio.gather(*(worker(contexts) for _ in range(workers)))
    server.shutdown()
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=("dev", "test"), default="dev")
    parser.add_argument("--every", type=int, default=1, help="use one in this many bugs")
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--min-repaired", type=float, default=0.7)
    args = parser.parse_args()
    # Only bugs whose text really is hidden: the pixel judge cannot see a spill.
    variants = [v for v in all_variants() if v.label == "measure" and v.split == args.split]
    variants = sorted(variants, key=lambda v: v.id)[:: args.every]
    started = time.monotonic()
    results = asyncio.run(run(variants, args.workers))
    print(f"{args.split} half, {len(results)} bugs, {time.monotonic() - started:.0f}s\n")
    print("| Problem | Language | Bugs | Repaired (95% range) | No repair | Wrongly accepted |")
    print("|---|---|---|---|---|---|")
    for kind in ("clipped", "cut_off"):
        for lang in LANGS:
            c = Counter(o for v, o in results if (v.kind, v.lang) == (kind, lang))
            if total := c.total():
                low, high = wilson(c["repaired"], total)
                print(
                    f"| {kind} | {lang} | {total} | {c['repaired'] / total:.0%} ({low:.0%}–"
                    f"{high:.0%}) | {c['no repair']} | {c['wrongly accepted']} |"
                )
    failures = Counter((o, v.name, v.lang) for v, o in results if o != "repaired")
    for (outcome, name, language), n in failures.most_common(15):
        print(outcome, name, language, n)
    good = sum(o == "repaired" for _, o in results)
    sys.exit(not results or good / len(results) < args.min_repaired)


if __name__ == "__main__":
    main()
