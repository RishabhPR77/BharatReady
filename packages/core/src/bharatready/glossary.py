"""The words a company has chosen, and whether a translation follows them."""

from __future__ import annotations

import csv
import re
import unicodedata
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Protocol

from bharatready.languages import get_language


class Embedder(Protocol):
    def similarity(self, english: str, translated: str) -> float: ...


def normalise(text: str) -> str:
    """The same word can be stored in several ways. This gives one of them."""
    return unicodedata.normalize("NFC", text).replace("\u200c", "").replace("\u200d", "").casefold()


def _contains(text: str, word: str) -> bool:
    """Whether text uses word, allowing for endings added to it.

    Indian languages add endings to nouns: Tamil கட்டணம் becomes கட்டணத்தை.
    """
    text, word = normalise(text), normalise(word)
    stem = word
    if len(word) > 4:
        if word.endswith("ம்"):
            stem = word[:-2]
        elif unicodedata.category(word[-1]) in ("Mn", "Mc"):
            stem = word[:-1]
    # A match may continue after the stem, but must start where a word starts.
    return re.search(rf"(?<![\w\u0900-\u0d7f]){re.escape(stem)}", text) is not None


@dataclass(frozen=True)
class Entry:
    term: str
    lang: str
    approved: tuple[str, ...]
    avoid: tuple[str, ...] = ()
    notes: str = ""

    @cached_property
    def pattern(self) -> re.Pattern[str]:
        return re.compile(rf"(?<!\w){re.escape(self.term)}(?:e?s)?(?!\w)", re.IGNORECASE)


class Glossary:
    def __init__(self, entries: list[Entry]) -> None:
        # Longest first, so "gift card" is matched before "card".
        self.entries = sorted(entries, key=lambda e: -len(e.term))

    @classmethod
    def load(cls, path: Path) -> Glossary:
        """Read a CSV file with the columns term, lang, approved, avoid and notes."""
        with path.open(encoding="utf-8-sig", newline="") as file:
            rows = csv.DictReader(file)
            if missing := {"term", "lang", "approved"} - set(rows.fieldnames or ()):
                raise ValueError(f"The glossary has no column named {', '.join(sorted(missing))}.")
            entries = []
            for number, row in enumerate(rows, start=2):
                many = {
                    key: tuple(w.strip() for w in (row.get(key) or "").split("|") if w.strip())
                    for key in ("approved", "avoid")
                }
                term, lang = (row["term"] or "").strip(), (row["lang"] or "").strip()
                if not term or not many["approved"]:
                    raise ValueError(f"Glossary line {number} needs a term and an approved word.")
                entries.append(
                    Entry(term, get_language(lang).code, notes=(row.get("notes") or "").strip(),
                          **many)
                )  # fmt: skip
        return cls(entries)

    def check(self, english: str, translated: str, lang: str) -> list[tuple[bool, str]]:
        """Return (certain, explanation) for each term that was not followed."""
        problems = []
        rest = english
        for entry in self.entries:
            if entry.lang != lang or not entry.pattern.search(rest):
                continue
            rest = entry.pattern.sub(" ", rest)
            approved = " or ".join(f"“{word}”" for word in entry.approved)
            note = f" Note: {entry.notes}" if entry.notes else ""
            used = next((w for w in entry.avoid if _contains(translated, w)), None)
            if used:
                problems.append(
                    (True, f"The glossary says to avoid “{used}” for “{entry.term}”. "
                           f"Use {approved}.{note}")
                )  # fmt: skip
            elif not any(_contains(translated, word) for word in entry.approved):
                problems.append(
                    (False, f"The glossary translates “{entry.term}” as {approved}, "
                            f"which is not used here.{note}")
                )  # fmt: skip
        return problems

    def search(
        self, text: str, lang: str, model: Embedder | None = None, top: int = 3
    ) -> list[Entry]:
        """The entries most related to text, best first.

        With a model it finds other words for the same thing. Without one it compares
        letters, which only finds the same word or a misspelling. Mixing the two rankings
        scored worse than the model alone. See docs/BENCHMARK.md.
        """
        score = model.similarity if model else letter_score
        entries = [e for e in self.entries if e.lang == lang]
        return sorted(entries, key=lambda e: -score(text, e.term))[:top]


def letter_score(text: str, term: str) -> float:
    """Share of the term's letter pairs found in the closest words of the text, from 0 to 1."""

    def pairs(value: str) -> set[str]:
        padded = f" {value.casefold()} "
        return {padded[i : i + 2] for i in range(len(padded) - 1)}

    words, wanted = re.findall(r"\w+", text), pairs(term)
    size = len(term.split())
    best = 0.0
    for start in range(max(1, len(words) - size + 1)):
        have = pairs(" ".join(words[start : start + size]))
        best = max(best, 2 * len(have & wanted) / (len(have) + len(wanted)))
    return best
