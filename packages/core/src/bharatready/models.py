"""Data shared by the checks, the reports and the benchmark."""

from __future__ import annotations

import hashlib
import re
from typing import Literal

from pydantic import BaseModel, Field, computed_field

Kind = Literal[
    "cut_off", "clipped", "tofu", "untranslated", "format", "placeholder", "meaning",
    "glossary",
]  # fmt: skip
Severity = Literal["breaks", "warning", "needs_review"]


class TextItem(BaseModel):
    """One piece of visible text, as measured inside the page by collect.js."""

    selector: str
    text: str
    source: Literal["text", "placeholder", "value", "alt", "aria-label", "title"] = "text"
    context: str = ""
    rect: tuple[float, float, float, float]
    translatable: bool = True
    code: bool = False
    # Pixels of text hidden or spilling, per direction. Zero means it fits.
    cut_x: float = 0
    cut_y: float = 0
    spill: float = 0
    # Pixels of drawn letters shaved off the top or bottom.
    ink_lost: float = 0
    missing_chars: list[str] = Field(default_factory=list)
    line_height: str = ""
    font_size: str = ""


class Fix(BaseModel):
    """A repair that was tried in the browser and measured again."""

    css: str
    verified: bool
    screenshot: str | None = None


class Opinion(BaseModel):
    """What an AI model thinks of an unclear case. Advice only: it changes no result."""

    verdict: Literal["correct", "wrong", "unsure"]
    reason: str
    model: str
    suggestion: str | None = None


class Issue(BaseModel):
    kind: Kind
    severity: Severity
    lang: str
    page: str
    selector: str
    text: str
    detail: str
    rect: tuple[float, float, float, float] = (0, 0, 0, 0)
    pages: list[str] = Field(default_factory=list)
    english: str | None = None
    also_in_source: bool = False
    is_new: bool = True
    screenshot: str | None = None
    # What was clicked to get here, as labels in the source language.
    steps: list[str] = Field(default_factory=list)
    fix: Fix | None = None
    opinion: Opinion | None = None
    # A shorter translation that fits. Written by an AI model, so a person must approve it.
    wording: str | None = None
    # Where it is in the site's files, such as "src/app.css:42".
    source: str | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def fingerprint(self) -> str:
        """Stable ID, so the same bug on many pages or runs is one issue."""
        text = re.sub(r"\d+", "0", " ".join(self.text.split()))
        raw = "|".join((self.kind, self.lang, self.selector, text))
        return hashlib.sha256(raw.encode()).hexdigest()[:16]


class PageError(BaseModel):
    lang: str
    page: str
    error: str


class Report(BaseModel):
    version: str = "1"
    url: str
    source_lang: str
    languages: list[str]
    started_at: str
    seconds: float
    pages_checked: int
    # Different texts checked in each language, which the score is based on.
    texts: dict[str, int] = Field(default_factory=dict)
    unit: Literal["page view", "string"] = "page view"
    issues: list[Issue]
    errors: list[PageError] = Field(default_factory=list)
    # Clicks that could not be repeated in a language.
    skipped: list[PageError] = Field(default_factory=list)
    blocked_requests: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    has_baseline: bool = False
    fixed: int = 0

    def translation_issues(self) -> list[Issue]:
        """Issues that the source-language page does not have."""
        return [i for i in self.issues if not i.also_in_source]

    def new_issues(self) -> list[Issue]:
        """Translation issues that were not there before. Without a baseline, all of them."""
        return [i for i in self.translation_issues() if i.is_new]

    def scores(self) -> dict[str, int]:
        """Out of 100 texts, how many have no confirmed problem, for each language.

        Rounded down, so a language with a problem never shows 100. Unclear cases do not count.
        """
        found = {}
        for lang in self.languages:
            bad = {
                (i.selector, i.text)
                for i in self.translation_issues()
                if i.lang == lang and i.severity != "needs_review"
            }
            if total := self.texts.get(lang):
                found[lang] = max(0, 100 * (total - len(bad)) // total)
        return found
