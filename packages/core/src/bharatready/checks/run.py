"""Turns measured text into issues."""

from __future__ import annotations

from collections.abc import Iterable

from bharatready.checks.text import (
    DEFAULT_KEEP,
    find_bad_format,
    find_placeholder,
    find_untranslated,
)
from bharatready.languages import Language
from bharatready.models import Issue, Kind, Severity, TextItem

# Browsers round sizes, so a pixel of overflow is not a bug.
SLACK_PX = 1.0
# Chosen on the benchmark's dev half: every clear loss of letters measured 1px or more.
INK_SLACK_PX = 0.9


def check_items(
    items: Iterable[TextItem], lang: Language, page: str, keep: frozenset[str] = DEFAULT_KEEP
) -> list[Issue]:
    issues: list[Issue] = []
    for item in items:
        issues.extend(_check(item, lang, page, keep))
    return issues


def _check(item: TextItem, lang: Language, page: str, keep: frozenset[str]) -> Iterable[Issue]:
    def issue(kind: Kind, severity: Severity, detail: str) -> Issue:
        return Issue(
            kind=kind, severity=severity, detail=detail, lang=lang.code, page=page,
            selector=item.selector, text=item.text, rect=item.rect,
        )  # fmt: skip

    # Layout ---------------------------------------------------------------
    if item.cut_x > SLACK_PX or item.cut_y > SLACK_PX:
        px = max(item.cut_x, item.cut_y)
        way = "wide" if item.cut_x >= item.cut_y else "tall"
        yield issue("cut_off", "breaks", f"The text is {px:.0f}px too {way}, so part is hidden.")
    elif item.spill > SLACK_PX:
        yield issue("cut_off", "breaks", f"The text sticks out of its box by {item.spill:.0f}px.")
    if item.ink_lost > INK_SLACK_PX:
        yield issue(
            "clipped", "breaks",
            f"{item.ink_lost:.1f}px of the letters is cut off at the top or bottom "
            f"(line-height {item.line_height}, font-size {item.font_size}).",
        )  # fmt: skip
    if item.missing_chars:
        codes = ", ".join(f"U+{ord(c):04X}" for c in item.missing_chars[:5])
        yield issue("tofu", "breaks", f"No font can draw these characters: {codes}.")

    # Words ----------------------------------------------------------------
    if item.code:
        return
    if raw := find_placeholder(item.text):
        yield issue("placeholder", "breaks", f"The raw code “{raw}” is showing to users.")
    bad_format = find_bad_format(item.text, lang, item.context)
    if bad_format:
        certain, detail = bad_format
        yield issue("format", "warning" if certain else "needs_review", detail)
    # An English date is one problem, not two.
    if item.translatable and not bad_format and (left := find_untranslated(item.text, lang, keep)):
        certain, detail = left
        where = "" if item.source == "text" else f" (in the {item.source} attribute)"
        yield issue("untranslated", "warning" if certain else "needs_review", detail + where)
