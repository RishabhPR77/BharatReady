"""Plants known bugs in the demo shop and counts what BharatReady finds.

The answer for layout bugs is not assumed. For each one the page is drawn twice,
with the overflow hidden and shown. If pixels differ, text really was lost.
BharatReady never sees this comparison; it only uses measurements.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import math
import platform
import sys
import threading
import time
from collections import defaultdict
from contextlib import AsyncExitStack
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from bharatready.browser import collect, launch, open_context, settle
from bharatready.checks.run import check_items
from bharatready.languages import get_language
from bharatready.models import Issue
from demo_shop.server import PAGES, serve
from PIL import Image, ImageChops
from playwright.async_api import Browser, BrowserContext, Page

from bharatready_evals.variants import LANGS, Variant, all_variants

# Fewer changed pixels than this is too faint to call either way.
CLEAR_LOSS_PX = 12

APPLY_CSS = """([target, css]) => {
  const el = document.querySelector(`[data-testid="${target}"]`);
  const range = document.createRange();
  range.selectNodeContents(el);
  const old = el.style.cssText;
  el.style.cssText = "display:block;white-space:nowrap;width:max-content;max-width:none";
  const natural = range.getBoundingClientRect().width;
  // Read the padding after the bug is applied, because the bug may change it.
  el.style.cssText = old + ";max-width:none;" + css;
  const s = getComputedStyle(el);
  const extra = ["paddingLeft", "paddingRight", "borderLeftWidth", "borderRightWidth"]
    .reduce((sum, k) => sum + parseFloat(s[k]), 0);
  el.style.cssText = old + ";max-width:none;" +
    css.replace(/WIDTH\\(([\\d.]+)\\)/, (_, n) => `${natural * n + extra}px`);
}"""
# White text on a white card would hide the evidence, so compare black on white.
PLAIN_CSS = """*, *::before, *::after {
  color: #000 !important; background: none !important; border-color: transparent !important;
}"""
SHOW_ALL = """(target) => {
  const el = document.querySelector(`[data-testid="${target}"]`);
  el.style.overflow = "visible";
  el.style.textOverflow = "clip";
}"""


@dataclass
class Result:
    variant: Variant
    truth: bool | None  # None: too close to call
    issues: list[Issue]
    lost_px: int | None = None


async def _pixels(page: Page) -> Image.Image:
    return Image.open(io.BytesIO(await page.screenshot(full_page=True))).convert("L")


def _changed(a: Image.Image, b: Image.Image) -> int:
    size = max(a.width, b.width), max(a.height, b.height)
    if a.size != b.size:
        a, b = (ImageChops.offset(i, 0).crop((0, 0, *size)) for i in (a, b))
    return sum(ImageChops.difference(a, b).histogram()[60:])


async def _run_one(page: Page, base: str, v: Variant) -> Result:
    bugs = json.dumps([{"target": v.target, "text": v.text}]) if v.text is not None else "[]"
    await page.goto(f"{base}/{v.lang}/{v.path}?bugs={quote(bugs)}")
    await settle(page)
    if v.css:
        await page.evaluate(APPLY_CSS, [v.target, v.css])
    issues = check_items(await collect(page), get_language(v.lang), v.path)
    if v.label != "measure":
        return Result(v, v.label == "bug", issues)
    await page.add_style_tag(content=PLAIN_CSS)
    before = await _pixels(page)
    await page.evaluate(SHOW_ALL, v.target)
    lost = _changed(before, await _pixels(page))
    return Result(v, None if 0 < lost < CLEAR_LOSS_PX else lost > 0, issues, lost)


async def _clean_pages(browser: Browser, base: str) -> tuple[int, list[Issue]]:
    """Every page, untouched, on three screen sizes. Any issue is a false alarm."""
    count, issues = 0, []
    for lang in LANGS:
        for size in ((320, 640), (360, 800), (1280, 800)):
            async with open_context(browser, get_language(lang), viewport=size) as context:
                page = await context.new_page()
                for path in [*PAGES, "product/41", "product/42", "product/43"]:
                    await page.goto(f"{base}/{lang}/{path}")
                    await settle(page)
                    issues += check_items(await collect(page), get_language(lang), path)
                    count += 1
    return count, issues


async def run(variants: list[Variant], workers: int) -> tuple[list[Result], int, list[Issue], str]:
    server = serve()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    results: list[Result] = []
    queue = iter(variants)

    async def worker(contexts: dict[str, BrowserContext]) -> None:
        pages = {lang: await context.new_page() for lang, context in contexts.items()}
        for v in queue:
            results.append(await _run_one(pages[v.lang], base, v))

    async with launch() as browser:
        async with AsyncExitStack() as stack:
            contexts = {
                lang: await stack.enter_async_context(open_context(browser, get_language(lang)))
                for lang in LANGS
            }
            await asyncio.gather(*(worker(contexts) for _ in range(workers)))
        clean_count, clean_issues = await _clean_pages(browser, base)
        version = browser.version
    server.shutdown()
    return results, clean_count, clean_issues, version


def wilson(hits: int, total: int) -> tuple[float, float]:
    """95% confidence interval for a proportion."""
    if total == 0:
        return 0.0, 1.0
    z, p = 1.96, hits / total
    middle = p + z * z / (2 * total)
    margin = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total))
    scale = 1 + z * z / total
    return max(0.0, (middle - margin) / scale), min(1.0, (middle + margin) / scale)


Score = dict[str, int]


def score(results: list[Result]) -> tuple[dict[tuple[str, str], Score], list[str]]:
    """Count hits, misses and false alarms per check and language."""
    table: dict[tuple[str, str], Score] = defaultdict(lambda: {"tp": 0, "fn": 0, "fp": 0, "ok": 0})
    mistakes = []
    for r in results:
        v = r.variant
        if r.truth is None:
            continue
        selector = f'[data-testid="{v.target}"]'
        hit = any(i.kind == v.kind and i.selector == selector for i in r.issues)
        row = table[v.kind, v.lang]
        where = f"{v.name} {v.lang} {v.target} (lost {r.lost_px})"
        if r.truth:
            row["tp" if hit else "fn"] += 1
            if not hit:
                mistakes.append(f"MISSED {v.kind}: {where}")
        elif not any(i.kind == v.kind for i in r.issues):
            row["ok"] += 1
        for i in r.issues:
            if r.truth and i.selector == selector and i.kind == v.kind:
                continue
            # One box that is too small can both hide words and shave letters.
            pair = {i.kind, v.kind} == {"cut_off", "clipped"}
            if r.truth and hit and pair and i.selector == selector:
                continue
            table[i.kind, v.lang]["fp"] += 1
            mistakes.append(f"FALSE ALARM {i.kind}: {where} on {i.selector}: {i.detail}")
    return dict(table), mistakes


def _percent(hits: int, total: int) -> str:
    if total == 0:
        return "n/a"
    low, high = wilson(hits, total)
    return f"{hits / total:.1%} ({low:.0%}–{high:.0%})"


def markdown(table: dict[tuple[str, str], Score]) -> str:
    lines = [
        "| Check | Language | Bugs | Look-alikes | Recall (95% range) | Precision (95% range) |",
        "|---|---|---|---|---|---|",
    ]
    for (kind, lang), s in sorted(table.items()):
        found, flagged = s["tp"] + s["fn"], s["tp"] + s["fp"]
        lines.append(
            f"| {kind} | {lang} | {found} | {s['ok']} | {_percent(s['tp'], found)} "
            f"| {_percent(s['tp'], flagged)} |"
        )
    return "\n".join(lines)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=("dev", "test", "all"), default="all")
    parser.add_argument("--smoke", action="store_true", help="a quick sample for pull requests")
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--min-precision", type=float, default=0.90)
    parser.add_argument("--min-recall", type=float, default=0.85)
    parser.add_argument("--out", type=Path, default=Path("evals/runs/latest"))
    args = parser.parse_args()

    variants = [v for v in all_variants() if args.split in ("all", v.split)]
    if args.smoke:
        variants = sorted(variants, key=lambda v: v.id)[::6]
    started = time.monotonic()
    results, clean_count, clean_issues, browser = asyncio.run(run(variants, args.workers))
    seconds = time.monotonic() - started
    table, mistakes = score(results)
    unclear = sum(r.truth is None for r in results)

    summary = (
        f"{len(results)} variants ({sum(r.truth is True for r in results)} bugs, "
        f"{sum(r.truth is False for r in results)} look-alikes, {unclear} too close to call). "
        f"{clean_count} clean page views, {len(clean_issues)} false alarms on them. "
        f"Split: {args.split}{' (smoke sample)' if args.smoke else ''}. "
        f"Chromium {browser}, {platform.system()}."
    )
    print(f"{summary} {seconds:.0f}s\n\n{markdown(table)}\n")
    print("\n".join(mistakes[:40]))
    for i in clean_issues[:10]:
        print(f"CLEAN PAGE {i.kind} {i.lang} {i.page} {i.selector}: {i.detail}")

    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "results.md").write_text(f"{summary}\n\n{markdown(table)}\n", "utf-8")
    raw = {
        "summary": summary,
        "scores": [{"check": k, "lang": lang, **s} for (k, lang), s in sorted(table.items())],
        "mistakes": mistakes,
    }
    (args.out / "results.json").write_text(json.dumps(raw, ensure_ascii=False, indent=2), "utf-8")

    failed = len(results) != len(variants) or bool(clean_issues)
    for (kind, lang), s in table.items():
        for name, total, least in (
            ("recall", s["tp"] + s["fn"], args.min_recall),
            ("precision", s["tp"] + s["fp"], args.min_precision),
        ):
            if total and s["tp"] / total < least:
                print(f"BELOW TARGET: {kind} {lang} {name} {s['tp'] / total:.1%} < {least:.0%}")
                failed = True
    sys.exit(failed)


if __name__ == "__main__":
    main()
