"""Checks translation files directly, without opening a browser."""

from __future__ import annotations

import json
import time
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from bharatready.checks.pairs import MeaningModel, compare
from bharatready.checks.text import DEFAULT_KEEP, find_bad_format, find_untranslated
from bharatready.glossary import Glossary
from bharatready.languages import Language, get_language
from bharatready.models import Issue, Kind, PageError, Report, Severity


def flatten(data: Any, prefix: str = "") -> dict[str, str]:
    """{"cart": {"title": "Cart"}} becomes {"cart.title": "Cart"}."""
    if isinstance(data, str):
        return {prefix: data}
    pairs: Iterable[tuple[object, Any]] = ()
    if isinstance(data, dict):
        pairs = data.items()
    elif isinstance(data, list):
        pairs = enumerate(data)
    out: dict[str, str] = {}
    for key, value in pairs:
        out |= flatten(value, f"{prefix}.{key}" if prefix else str(key))
    return out


def load_strings(path: Path) -> dict[str, str]:
    return flatten(json.loads(path.read_text("utf-8-sig")))


def check_files(
    template: str,
    languages: list[str],
    source: str = "en",
    *,
    keep: frozenset[str] = frozenset(),
    glossary: Glossary | None = None,
    model: MeaningModel | None = None,
) -> Report:
    """Compare every translation file with the source file. {lang} marks the language."""
    if "{lang}" not in template:
        raise ValueError("Put {lang} in the file path, such as locales/{lang}.json.")
    targets = [get_language(code) for code in languages]
    started, clock = datetime.now(UTC), time.monotonic()
    try:
        english = load_strings(Path(template.replace("{lang}", source)))
    except (OSError, ValueError) as error:
        raise ValueError(f"Cannot read the {source} file: {error}") from error

    issues: list[Issue] = []
    errors: list[PageError] = []
    count = 0
    for lang in targets:
        path = template.replace("{lang}", lang.code)
        try:
            strings = load_strings(Path(path))
        except (OSError, ValueError) as error:
            errors.append(PageError(lang=lang.code, page=path, error=str(error)))
            continue
        if model:
            model.warm([t for key in english if (t := strings.get(key, "")).strip()], lang.code)
        for key, text in english.items():
            count += 1
            for kind, severity, detail in _check(
                text, strings.get(key), lang, DEFAULT_KEEP | keep, glossary, model
            ):
                issues.append(
                    Issue(
                        kind=kind, severity=severity, detail=detail, lang=lang.code, page=path,
                        pages=[path], selector=key, text=strings.get(key) or text, english=text,
                    )
                )  # fmt: skip
    order = {"breaks": 0, "warning": 1, "needs_review": 2}
    issues.sort(key=lambda i: (i.lang, order[i.severity]))
    return Report(
        url=template, source_lang=source, languages=[t.code for t in targets], unit="string",
        started_at=started.isoformat(timespec="seconds"),
        seconds=round(time.monotonic() - clock, 1),
        pages_checked=count, issues=issues, errors=errors,
    )  # fmt: skip


def _check(
    english: str,
    translated: str | None,
    lang: Language,
    keep: frozenset[str],
    glossary: Glossary | None,
    model: MeaningModel | None,
) -> Iterable[tuple[Kind, Severity, str]]:
    if not english.strip():
        return
    if not translated or not translated.strip():
        yield "untranslated", "warning", f"There is no {lang.name} translation for this text."
        return
    if left := find_untranslated(translated, lang, keep):
        yield "untranslated", "warning" if left[0] else "needs_review", left[1]
        if left[0]:
            return
    if bad := find_bad_format(translated, lang):
        yield "format", "warning" if bad[0] else "needs_review", bad[1]
    yield from compare(english, translated, lang, glossary=glossary, model=model, from_file=True)
