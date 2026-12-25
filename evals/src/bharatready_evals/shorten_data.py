"""Makes training examples from public app translations.

Every example says how long its translation is, so the model learns to write at a chosen length.
Where people translated the same English differently, the pair also shows how to shorten one. The
texts have free-software licences, so they are downloaded here and not kept in this repository.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import random
import re
import sys
import time
import urllib.request
import zipfile
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

import demo_shop
from bharatready.advice import acceptable
from bharatready.checks.text import PLACEHOLDER
from bharatready.languages import get_language, script_counts
from bharatready.meaning import Labse

LANGUAGES = ("hi", "ta", "bn")
SOURCES = {
    "GNOME/v1": ("en-hi", "en-ta", "bn-en"),
    "KDE4/v2": ("en-hi", "en-ta", "bn-en"),
    "Ubuntu/v14.10": ("en-hi", "en-ta", "bn-en"),
}
# Both translations must mean the English. Stricter than the check itself, which is 0.68.
SURE, SHORT_ENOUGH = 0.75, 0.85
PER_TEXT, PER_LANGUAGE = 3, 25_000
# Code, addresses and people's names. "translator-credits" is where translators sign.
JUNK = re.compile(r"[@<>\\#=|~^*_\[\]$%&]|https?:|www\.|translator|your (?:names|emails)", re.I)
FOLDER = Path("training")


class Example(NamedTuple):
    lang: str
    english: str
    long: str  # Empty: the model must write a translation from the English alone.
    short: str  # What the model should write. Empty in the test, which has no single answer.


def key(english: str) -> str:
    """The same for texts that differ only in capitals or punctuation."""
    return " ".join(re.findall(r"\w+", english.lower()))


def split_of(english: str) -> str:
    """Decided by the English alone, so a text cannot be in training and in the test."""
    number = int(hashlib.sha256(key(english).encode()).hexdigest(), 16) % 100
    return "test" if number < 5 else "dev" if number < 8 else "train"


def tidy(text: str) -> str:
    # Shortcut keys: "& New", "_New" and "(_N)".
    text = re.sub(r"\s*\(\s*[_&]\s?\w\s*\)", "", text)
    return " ".join(re.sub(r"[_&]\s?(?=\w)", "", text).split())


def usable(english: str, text: str, lang: str) -> bool:
    if not 3 <= len(english) <= 80 or not 2 <= len(text) <= 160 or JUNK.search(english + text):
        return False
    if not re.search(r"[A-Za-z]{3}", english) or PLACEHOLDER.search(english):
        return False
    counts = script_counts(text)
    if set(counts) - {get_language(lang).script, "Latin"}:
        return False
    # Notes for translators were sometimes glued to the end, in English.
    words = set(re.findall(r"[a-z]+", english.lower()))
    if set(re.findall(r"[a-z]+", text.lower())) - words:
        return False
    return acceptable(english, text, lang)


def download(folder: Path) -> Iterator[tuple[str, str, str]]:
    for source, names in SOURCES.items():
        corpus, version = source.split("/")
        for name in names:
            path = folder / f"{corpus}-{name}.zip"
            for attempt in range(6):
                if path.exists():
                    break
                url = f"https://object.pouta.csc.fi/OPUS-{corpus}/{version}/moses/{name}.txt.zip"
                try:
                    with urllib.request.urlopen(url, timeout=60) as answer:
                        body = answer.read()
                    zipfile.ZipFile(io.BytesIO(body)).testzip()
                    path.write_bytes(body)
                except OSError:
                    if attempt == 5:
                        raise
                    time.sleep(3)
            lang = name.replace("en", "").strip("-")
            with zipfile.ZipFile(path) as file:
                texts = {}
                for code in ("en", lang):
                    inside = next(n for n in file.namelist() if n.endswith(f".{code}"))
                    texts[code] = file.read(inside).decode("utf8").split("\n")
            for english, text in zip(texts["en"], texts[lang], strict=True):
                yield lang, tidy(english), tidy(text)


def our_own() -> set[str]:
    """English texts of our benchmarks and demo shop. The model must never train on them."""
    found = set()
    for path in (Path(__file__).parents[2] / "data").glob("*.tsv"):
        with path.open(encoding="utf8", newline="") as file:
            found |= {key(r.get("english") or r.get("term") or "") for r in csv.DictReader(file, delimiter="\t")}  # fmt: skip  # noqa: E501
    shop = Path(demo_shop.__file__).parent / "locales" / "en.json"
    return found | {key(t) for t in json.loads(shop.read_text("utf8")).values()}


def build(folder: Path, sample: int | None) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    texts: dict[tuple[str, str], set[str]] = defaultdict(set)
    ours, seen = our_own(), 0
    for lang, english, text in download(folder):
        seen += 1
        if key(english) not in ours and usable(english, text, lang):
            texts[lang, english].add(text)
    print(f"{seen} lines, {sum(map(len, texts.values()))} different clean translations", flush=True)

    # Texts with several translations are rare and worth the most, so they come first.
    chance = random.Random(0)
    chosen: list[tuple[str, str]] = []
    for lang in LANGUAGES:
        group = sorted(k for k in texts if k[0] == lang)
        chance.shuffle(group)
        group.sort(key=lambda k: split_of(k[1]) == "train" and len(texts[k]) == 1)
        chosen += group[: sample or PER_LANGUAGE]
    every = sorted({e for _, e in chosen} | {t for k in chosen for t in texts[k]})
    print(f"Comparing the meaning of {len(every)} texts", flush=True)
    rows = dict(zip(every, Labse().vectors(every), strict=True))

    found: dict[str, list[Example]] = defaultdict(list)
    for lang, english in chosen:
        near = {t: float(rows[english] @ rows[t]) for t in sorted(texts[lang, english])}
        good = [t for t in near if near[t] >= SURE]
        if not good:
            continue
        split = split_of(english)
        if split == "test":
            # A text to shorten. Each one counts once.
            longest = max(good, key=len)
            if len(longest) >= 12:
                found[split].append(Example(lang, english, longest, ""))
            continue
        found[split] += [Example(lang, english, "", t) for t in good[:PER_TEXT]]
        pairs = [
            Example(lang, english, long, short)
            for long in good
            for short in good
            if len(short) <= SHORT_ENOUGH * len(long) and near[short] >= near[long] - 0.05
        ]
        chance.shuffle(pairs)
        found[split] += pairs[:PER_TEXT]
    # Only texts that are long for their English need shortening.
    for lang in LANGUAGES:
        ratios = sorted(len(e.long) / len(e.english) for e in found["test"] if e.lang == lang)
        middle = ratios[len(ratios) // 2] if ratios else 0
        found["test"] = [
            e for e in found["test"]
            if e.lang != lang or len(e.long) / len(e.english) >= middle
        ]  # fmt: skip
    for split in ("train", "dev", "test"):
        examples = found[split]
        chance.shuffle(examples)
        with (folder / f"{split}.tsv").open("w", encoding="utf8", newline="") as file:
            writer = csv.writer(file, delimiter="\t")
            writer.writerow(Example._fields)
            writer.writerows(examples)
        counts = {
            lang: (
                sum(e.lang == lang for e in examples),
                sum(e.lang == lang and bool(e.long) for e in examples),
            )
            for lang in LANGUAGES
        }
        print(split, "(all, of which with a long translation):", counts, flush=True)


def read(folder: Path, split: str) -> list[Example]:
    with (folder / f"{split}.tsv").open(encoding="utf8", newline="") as file:
        return [Example(**row) for row in csv.DictReader(file, delimiter="\t")]


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, default=FOLDER)
    parser.add_argument("--sample", type=int, help="only this many texts per language")
    args = parser.parse_args()
    build(args.folder, args.sample)


if __name__ == "__main__":
    main()
