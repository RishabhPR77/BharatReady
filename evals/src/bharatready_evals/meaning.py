"""Scores the meaning checks on labelled translation pairs.

Half of the English sentences are for tuning. The other half is only for the final score.
A sentence and its translations always stay in the same half.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import NamedTuple

from bharatready.backtranslate import BackTranslator
from bharatready.checks.pairs import compare
from bharatready.glossary import Entry, Glossary
from bharatready.languages import get_language
from bharatready.meaning import THRESHOLD, Labse

DATA = Path(__file__).parents[2] / "data" / "meaning_pairs.tsv"
LANGUAGES = ("hi", "ta", "bn")


class Pair(NamedTuple):
    english: str
    translated: str
    lang: str
    changed: bool


def load(split: str) -> list[Pair]:
    with DATA.open(encoding="utf8", newline="") as file:
        rows = list(csv.DictReader(file, delimiter="\t"))
    rows.sort(key=lambda r: hashlib.sha256(r["english"].encode()).hexdigest())
    half = len(rows) // 2
    return [
        Pair(row["english"], row[f"{lang}_{label}"], lang, label == "changed")
        for row in (rows[:half] if split == "dev" else rows[half:])
        for lang in LANGUAGES
        for label in ("same", "changed")
    ]


def pick_threshold(model: Labse, pairs: list[Pair], allowed: float) -> float:
    """The highest cutoff that keeps false alarms within the allowed share."""
    same = sorted(model.similarity(p.english, p.translated) for p in pairs if not p.changed)
    return round(same[int(len(same) * allowed)] - 0.005, 2)


def table(name: str, pairs: list[Pair], flagged: Callable[[Pair], bool]) -> Iterator[str]:
    for lang in (*LANGUAGES, "all"):
        group = [p for p in pairs if lang in (p.lang, "all")]
        changed = [flagged(p) for p in group if p.changed]
        same = [flagged(p) for p in group if not p.changed]
        yield (
            f"| {name} | {lang} | {sum(changed)} | {len(changed) - sum(changed)} "
            f"| {sum(same)} | {len(same) - sum(same)} |"
        )


def score_search(model: Labse) -> None:
    """How often the right glossary entry comes first, or in the first three."""
    with (DATA.parent / "glossary_queries.tsv").open(encoding="utf8", newline="") as file:
        rows = list(csv.DictReader(file, delimiter="\t"))
    glossary = Glossary([Entry(r["term"], "hi", ("-",)) for r in rows])
    asked = [(q, r["term"]) for r in rows for q in r["queries"].split("|")]
    ways: dict[str, Labse | None] = {"Letters": None, "Meaning": model}
    print(f"{len(asked)} searches, {len(rows)} terms\n")
    print("| Search | Right entry first | In the first three |\n|---|---|---|")
    for name, way in ways.items():
        found = [([e.term for e in glossary.search(q, "hi", way)], term) for q, term in asked]
        first, three = sum(f[0] == t for f, t in found), sum(t in f for f, t in found)
        print(f"| {name} | {first} | {three} |")


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=("dev", "test"), default="dev")
    parser.add_argument("--tune", action="store_true", help="suggest a cutoff from the dev half")
    parser.add_argument("--show", action="store_true", help="list the mistakes")
    parser.add_argument("--back-translate", action="store_true", help="also use IndicTrans2")
    parser.add_argument("--search", action="store_true", help="score the glossary search")
    args = parser.parse_args()

    model = Labse()
    if args.search:
        score_search(model)
        return
    if args.tune:
        for allowed in (0.02, 0.05, 0.1):
            print(f"{allowed:.0%} false alarms: {pick_threshold(model, load('dev'), allowed)}")
        return
    pairs = load(args.split)

    def rules(p: Pair) -> bool:
        lang = get_language(p.lang)
        return any(compare(p.english, p.translated, lang, from_file=True))

    def labse(p: Pair) -> bool:
        return model.compare(p.english, p.translated, p.lang) is not None

    judge = BackTranslator(model) if args.back_translate else None

    if judge:
        for lang in LANGUAGES:
            judge.warm([p.translated for p in pairs if p.lang == lang], lang)

    def both(p: Pair) -> bool:
        if judge:
            return rules(p) or judge.compare(p.english, p.translated, p.lang) is not None
        return rules(p) or labse(p)

    print(f"{args.split} half, {len(pairs)} pairs, cutoff {THRESHOLD}\n")
    print("| Check | Language | Wrong: caught | Wrong: missed | Right: flagged | Right: passed |")
    print("|---|---|---|---|---|---|")
    for name, check in (("Rules", rules), ("LaBSE", labse), ("Together", both)):
        print("\n".join(table(name, pairs, check)))
    if args.show:
        for p in pairs:
            if both(p) != p.changed:
                score = model.similarity(p.english, p.translated)
                print("missed " if p.changed else "flagged", p.lang, f"{score:.2f}", p.english,
                      "|", p.translated)  # fmt: skip


if __name__ == "__main__":
    main()
