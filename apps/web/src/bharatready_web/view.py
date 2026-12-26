"""Turns stored reports into what the pages show."""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from importlib.resources import files
from typing import Any

from bharatready.models import Issue, Report
from bharatready.report import KIND_NAMES

NATIVE = {
    "en": "English", "hi": "हिन्दी", "mr": "मराठी", "ne": "नेपाली", "bn": "বাংলা", "as": "অসমীয়া",
    "pa": "ਪੰਜਾਬੀ", "gu": "ગુજરાતી", "or": "ଓଡ଼ିଆ", "ta": "தமிழ்", "te": "తెలుగు", "kn": "ಕನ್ನಡ",
    "ml": "മലയാളം",
}  # fmt: skip
UI = tuple(NATIVE)
# The name on the station sign.
SIGNS = {
    "hi": "भारत रेडी",
    "mr": "भारत रेडी",
    "ne": "भारत रेडी",
    "bn": "ভারত রেডি",
    "as": "ভাৰত ৰেডি",
    "pa": "ਭਾਰਤ ਰੈਡੀ",
    "gu": "ભારત રેડી",
    "or": "ଭାରତ ରେଡି",
    "ta": "பாரத் ரெடி",
    "te": "భారత్ రెడీ",
    "kn": "ಭಾರತ್ ರೆಡಿ",
    "ml": "ഭാരത് റെഡി",
}
STRINGS: dict[str, dict[str, str]] = {
    lang: json.loads(files("bharatready_web").joinpath(f"locales/{lang}.json").read_text("utf-8"))
    for lang in UI
}
KINDS = tuple(KIND_NAMES)
_WORST = ("breaks", "warning", "needs_review")


def translator(ui: str) -> Callable[..., str]:
    def translate(key: str, **values: object) -> str:
        text = STRINGS[ui][key]
        # Not str.format: some texts explain {lang} and must keep it.
        for name, value in values.items():
            text = text.replace(f"{{{name}}}", str(value))
        return text

    return translate


def _pattern(english: str) -> re.Pattern[str]:
    return re.compile(re.sub(r"\\\{\d\\\}", "(.+?)", re.escape(english)))


# Messages about something that went wrong. They are written in English where they happen,
# also in the checker itself, and translated here just before a visitor sees them.
MESSAGES: list[tuple[re.Pattern[str], dict[str, str]]] = [
    (_pattern(english), others)
    for english, others in json.loads(
        files("bharatready_web").joinpath("messages.json").read_text("utf-8")
    ).items()
]


def message(ui: str, english: str) -> tuple[str, str]:
    """The message for this visitor, and the language it is in now."""
    for pattern, others in MESSAGES:
        if ui in others and (found := pattern.fullmatch(english)):
            pieces = re.split(r"\{(\d)\}", others[ui])
            pieces[1::2] = [found[int(number)] for number in pieces[1::2]]
            return "".join(pieces), ui
    return english, "en"


def india(when: datetime) -> str:
    """India has one time zone and no summer time."""
    return when.astimezone(timezone(timedelta(hours=5, minutes=30))).strftime("%d.%m.%Y %H:%M IST")


@dataclass(frozen=True)
class Cell:
    count: int
    severity: str


def grid(report: Report) -> list[tuple[str, list[Cell | None]]]:
    """One row for each kind of problem that was found, one column for each language."""
    issues = report.translation_issues()
    rows = []
    for kind in KINDS:
        cells: list[Cell | None] = []
        for lang in report.languages:
            here = [i.severity for i in issues if (i.kind, i.lang) == (kind, lang)]
            cells.append(Cell(len(here), min(here, key=_WORST.index)) if here else None)
        if any(cells):
            rows.append((kind, cells))
    return rows


@dataclass(frozen=True)
class Fix:
    """One kind of problem in one language of one website."""

    run: str
    site: str
    kind: str
    lang: str
    severity: str
    count: int
    text: str


def fix_first(checks: Sequence[tuple[str, str, Report]], most: int = 4) -> list[Fix]:
    """What to look at first: serious problems, then what appears most often. Unclear cases last."""
    found: dict[tuple[str, str, str, str, str], list[str]] = {}
    for run, site, report in checks:
        for i in report.translation_issues():
            found.setdefault((run, site, i.kind, i.lang, i.severity), []).append(i.text)
    fixes = [Fix(*key, len(texts), texts[0]) for key, texts in found.items()]
    return sorted(fixes, key=lambda f: (_WORST.index(f.severity), -f.count))[:most]


def state(report: Report, lang: str) -> str:
    found = Counter(i.severity for i in report.translation_issues() if i.lang == lang)
    if any(e.lang in (lang, report.source_lang) for e in report.errors):
        return "incomplete"
    return "not_ready" if found["breaks"] else "almost" if found["warning"] else "ready"


def by_language(report: Report) -> list[tuple[str, list[Issue]]]:
    issues = report.translation_issues()
    return [(lang, [i for i in issues if i.lang == lang]) for lang in report.languages]


@dataclass(frozen=True)
class Point:
    x: float
    y: float
    score: int
    when: datetime


@dataclass(frozen=True)
class Trend:
    """One small chart. Languages get one each, so no colours have to be told apart."""

    lang: str
    points: list[Point]
    low: int

    @property
    def line(self) -> str:
        return " ".join(f"{p.x:.1f},{p.y:.1f}" for p in self.points)


WIDTH, TOP, BOTTOM, LEFT, RIGHT = 280, 16, 84, 34, 250


def trends(runs: Sequence[Any]) -> list[Trend]:
    """Scores over time, oldest first. Needs two runs to be a trend."""
    runs = [r for r in runs if r["scores"]][-20:]
    languages = list(dict.fromkeys(lang for r in runs for lang in r["scores"]))
    charts = []
    for lang in languages:
        seen = [(r["created_at"], r["scores"][lang]) for r in runs if lang in r["scores"]]
        if len(seen) < 2:
            continue
        # Most scores are near 100, so the axis starts lower only when it has to.
        low = max(0, min(score for _, score in seen) // 10 * 10 - 10)
        step = (RIGHT - LEFT) / (len(seen) - 1)
        charts.append(
            Trend(
                lang,
                [
                    Point(
                        LEFT + n * step,
                        BOTTOM - (score - low) / (100 - low) * (BOTTOM - TOP),
                        score,
                        when,
                    )
                    for n, (when, score) in enumerate(seen)
                ],
                low,
            )
        )
    return charts


def demo() -> tuple[list[dict[str, Any]], Report]:
    """The public example: real results for our own demo shop, stored with the program."""
    saved = json.loads(files("bharatready_web").joinpath("demo/history.json").read_text("utf-8"))
    runs = [r | {"created_at": datetime.fromisoformat(r["created_at"])} for r in saved["runs"]]
    return runs, Report.model_validate(saved["report"])
