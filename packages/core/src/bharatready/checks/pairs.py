"""Checks that compare a translation with the English it came from."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable
from typing import Protocol

from bharatready.checks.text import PLACEHOLDER
from bharatready.glossary import Glossary
from bharatready.languages import Language
from bharatready.models import Kind, Severity

Finding = tuple[Kind, Severity, str]

_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_ICU = re.compile(r"\{\s*(\w+)\s*,\s*(?:plural|select|selectordinal)\b")
_ENGLISH_NO = re.compile(r"\b(?:not|never|cannot|without|no(?!\.))\b|n['’]t\b", re.IGNORECASE)
# How each language says "not", "no", "without" or "cannot".
_NEGATION = {
    "hi": r"नहीं|(?<!\S)(?:न|ना|मत|बिना|बग़ैर|बगैर)(?!\S)",
    "mr": r"नाही|नका|नये|नको|(?<!\S)(?:न|विना)(?!\S)|शिवाय",
    "ta": r"இல்ல|வேண்டா|கூடாது|முடியா|ாது(?!\w)|ாதீர்|ாமல்|ாத(?!\w)|அல்ல|இன்றி",
    # ই and ও only add emphasis: ছাড়াই is still "without".
    "bn": r"(?<!\S)(?:না|নেই|নয়|নি|ছাড়া|বিনা)[ইও]?(?![\w\u0980-\u09ff])",
}


class MeaningModel(Protocol):
    def warm(self, texts: list[str], lang: str) -> None:
        """Called with texts that will be compared soon, so they can be handled together."""

    def compare(self, english: str, translated: str, lang: str) -> tuple[Severity, str] | None: ...


def _numbers(text: str) -> Counter[str]:
    digits = "".join(str(unicodedata.digit(c)) if c.isdigit() else c for c in text)
    # 1,23,456 and 123,456 are the same amount. Grouping has its own check.
    return Counter(n.replace(",", "") for n in _NUMBER.findall(PLACEHOLDER.sub(" ", digits)))


def compare_numbers(english: str, translated: str) -> str | None:
    before, after = _numbers(english), _numbers(translated)
    # Either side may write a small number as a word, so both must have digits.
    if not before or not after or before == after:
        return None
    lost, added = ", ".join(before - after), ", ".join(after - before)
    if lost and added:
        return f"The English says {lost}, but the translation says {added}."
    return f"The number {lost or added} is only in {'the English' if lost else 'the translation'}."


def compare_negation(english: str, translated: str, lang: Language) -> str | None:
    pattern = _NEGATION.get(lang.code)
    if not pattern or not (found := _ENGLISH_NO.search(english)):
        return None
    # Some letters can be stored in two ways. NFC makes both sides the same.
    if re.search(unicodedata.normalize("NFC", pattern), unicodedata.normalize("NFC", translated)):
        return None
    return f"The English says “{found.group()}”, but the translation seems to leave that out."


def _placeholders(text: str) -> set[str]:
    # {n, plural, one {item}} holds text to translate, so only its name must stay.
    if names := _ICU.findall(text):
        return {f"{{{name}}}" for name in names}
    return {re.sub(r"\s+", "", p) for p in PLACEHOLDER.findall(text)}


def compare_placeholders(english: str, translated: str) -> str | None:
    """For translation files, where {name} must survive translation unchanged."""
    before, after = _placeholders(english), _placeholders(translated)
    if before == after:
        return None
    lost, added = ", ".join(sorted(before - after)), ", ".join(sorted(after - before))
    if lost and added:
        return f"{lost} was changed to {added}, so the value will not be filled in."
    if lost:
        return f"{lost} is missing, so its value will not be shown."
    return f"{added} is not in the English text, so nothing will fill it in."


def compare(
    english: str,
    translated: str,
    lang: Language,
    *,
    glossary: Glossary | None = None,
    model: MeaningModel | None = None,
    from_file: bool = False,
) -> Iterable[Finding]:
    """Compare one pair. from_file means the text is a template, not a live page."""
    if from_file and (detail := compare_placeholders(english, translated)):
        yield "placeholder", "breaks", detail
    certain = False
    if detail := compare_numbers(english, translated):
        # On a live page a number can change between two visits, such as a view count.
        certain = True
        yield "meaning", "breaks" if from_file else "needs_review", detail
    elif detail := compare_negation(english, translated, lang):
        certain = True
        yield "meaning", "needs_review", detail
    if glossary:
        for sure, detail in glossary.check(english, translated, lang.code):
            yield "glossary", "warning" if sure else "needs_review", detail
    if model and not certain and (verdict := model.compare(english, translated, lang.code)):
        yield "meaning", *verdict
