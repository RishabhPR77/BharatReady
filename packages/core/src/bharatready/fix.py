"""Tries small CSS repairs in the browser and keeps only those that measurably work.

A repair is accepted when the problem is gone, the text is still there, nothing else on
the page got worse, no text lies on other text, and the page does not scroll sideways.
Every rule applies to one language only, so the original pages cannot change.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from playwright.async_api import Page

from bharatready.browser import collect, script
from bharatready.checks.run import check_items
from bharatready.languages import Language
from bharatready.models import Fix, Issue

FIX_JS = script("fix.js")
LAYOUT_KINDS = frozenset({"cut_off", "clipped"})

# T is the text and B is the box that hides it. Gentlest first: more room for tall letters,
# then more lines, then a box that grows. Breaking inside words comes last.
_LADDER: dict[str, tuple[tuple[str, str], ...]] = {
    "clipped": (
        ("line-height: 1.6", ""),
        ("line-height: 1.6", "height: auto"),
        ("line-height: 1.7", "height: auto; max-height: none; padding-block: 0.25em"),
    ),
    "cut_off": (
        ("white-space: normal; line-height: 1.6", ""),
        ("white-space: normal; line-height: 1.6", "height: auto; max-height: none"),
        (
            "white-space: normal; line-height: 1.6",
            "width: auto; max-width: 100%; height: auto; max-height: none",
        ),
        (
            "white-space: normal; line-height: 1.6; overflow-wrap: anywhere",
            "height: auto; max-height: none; max-width: 100%",
        ),
    ),
}


async def _call(page: Page, name: str, *arguments: str) -> Any:
    return await page.evaluate(f"(a) => ({FIX_JS})().{name}(...a)", list(arguments))


async def apply_css(page: Page, css: str) -> None:
    await _call(page, "apply", css)


def candidates(kind: str, text: str, box: str, lang: str) -> list[str]:
    out = []
    for for_text, for_box in _LADDER[kind]:
        if text == box:
            # One element: the box's height and width rules join the text rules.
            both = "; ".join(filter(None, (for_text, for_box)))
            out.append(f"{text}:lang({lang}) {{ {both} }}")
        else:
            rules = [f"{text}:lang({lang}) {{ {for_text} }}"]
            if for_box:
                rules.append(f"{box}:lang({lang}) {{ {for_box} }}")
            out.append("\n".join(rules))
    # Inline styles win over any stylesheet, unless the rule is marked important.
    return out + [c.replace(" }", " !important }").replace(";", " !important;") for c in out]


@dataclass
class Fixer:
    """Repairs one page. Accepted rules stay, so later repairs are tested with them."""

    page: Page
    lang: Language
    keep: frozenset[str]
    accepted: list[str] = field(default_factory=list)

    async def _layout(self) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
        items = await collect(self.page)
        issues = check_items(items, self.lang, "", self.keep)
        return (
            {(i.kind, i.selector) for i in issues if i.kind in LAYOUT_KINDS},
            {(i.selector, i.text) for i in items},
        )

    async def attempt(self, issue: Issue) -> Fix | None:
        if issue.kind not in LAYOUT_KINDS:
            return None
        found = await _call(self.page, "targets", issue.selector)
        if not found:
            return None
        problem = (issue.kind, issue.selector)
        problems, texts = await self._layout()
        if problem not in problems:
            # An earlier repair on this page already covered it.
            return Fix(css=self.accepted[-1], verified=True) if self.accepted else None
        harm = await _call(self.page, "harm")
        limit = max(
            harm["width"], self.page.viewport_size["width"] if self.page.viewport_size else 0
        )
        for css in candidates(issue.kind, found["text"], found["box"], self.lang.code):
            await apply_css(self.page, "\n".join([*self.accepted, css]))
            now, now_texts = await self._layout()
            if problem in now or now - problems or texts - now_texts:
                continue
            after = await _call(self.page, "harm")
            if after["overlaps"] > harm["overlaps"] or after["width"] > limit:
                continue
            self.accepted.append(css)
            return Fix(css=css, verified=True)
        await apply_css(self.page, "\n".join(self.accepted))
        return None

    async def fitting(self, issue: Issue, options: list[str]) -> str | None:
        """The first of these texts that fits where the current one does not."""
        problems, _ = await self._layout()
        harm = await _call(self.page, "harm")
        for text in options:
            if not await _call(self.page, "reword", issue.selector, text):
                return None
            try:
                now, _ = await self._layout()
                after = await _call(self.page, "harm")
            finally:
                await _call(self.page, "restore")
            same_place = {kind for kind, selector in now if selector == issue.selector}
            if not same_place and not now - problems and after["overlaps"] <= harm["overlaps"]:
                return text
        return None
