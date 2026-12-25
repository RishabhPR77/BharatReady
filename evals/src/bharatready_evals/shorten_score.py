"""Compares ways to shorten a translation, on texts no model was trained on.

A result counts as good only if it is at least 15% shorter, passes the plain checks and still
means the same when another model, IndicTrans2, translates it back to English.
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import sys
import time
from collections.abc import Callable
from pathlib import Path

import demo_shop
from bharatready.advice import _SHORTEN, _Shorter, acceptable
from bharatready.backtranslate import BackTranslator
from bharatready.languages import get_language
from bharatready.llm import PROVIDERS, Llm
from bharatready.meaning import Labse
from bharatready.shorten import Shortener

from bharatready_evals.shorten_data import FOLDER, LANGUAGES, SHORT_ENOUGH, Example, read
from bharatready_evals.shorten_train import BASE

Way = Callable[[Example], list[str]]


def shop_texts() -> list[Example]:
    """The demo shop's own texts, which are closer to what the checker meets."""
    folder = Path(demo_shop.__file__).parent / "locales"
    texts = {
        lang: json.loads((folder / f"{lang}.json").read_text("utf8")) for lang in ("en", *LANGUAGES)
    }
    return [
        Example(lang, english, texts[lang][name], "")
        for lang in LANGUAGES
        for name, english in texts["en"].items()
        if len(texts[lang][name]) >= 12
    ]


def large(url: str) -> Way:
    """A general model behind an OpenAI-style address, asked the way the product asks."""
    llm = Llm(PROVIDERS["ollama"], model="large", limit=10_000)
    llm._client.base_url = url

    def ask(e: Example) -> list[str]:
        data = {"language": get_language(e.lang).name, "english": e.english, "too_long": e.long}
        try:
            return llm.ask(_SHORTEN, data, _Shorter).options[:5]
        except Exception as error:
            print("no answer:", error, file=sys.stderr)
            return []

    return ask


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, default=FOLDER)
    parser.add_argument("--split", choices=("dev", "test", "shop"), default="dev")
    parser.add_argument("--ways", default="base,ours", help="base, ours, large=URL")
    parser.add_argument("--each", type=int, default=40, help="texts per language")
    parser.add_argument("--base", help="score another untrained model, for a trial")
    args = parser.parse_args()

    examples = shop_texts() if args.split == "shop" else read(args.folder, args.split)
    chosen: list[Example] = []
    for lang in LANGUAGES:
        group = [e for e in examples if e.lang == lang and e.long]
        random.Random(0).shuffle(group)
        chosen += group[: args.each]

    labse = Labse()
    judge = BackTranslator(labse)
    rows: list[tuple[str, ...]] = []
    for name in args.ways.split(","):
        way: Way
        if name.startswith("large="):
            way = large(name.partition("=")[2])
        else:
            model = (
                Shortener(*((args.base, "main") if args.base else BASE))
                if name == "base"
                else Shortener(args.folder / "model")
            )
            way = lambda e, m=model: m.write(e.english, e.long, e.lang)  # type: ignore[misc]  # noqa: E731
        clock = time.monotonic()
        written = [way(e) for e in chosen]
        seconds = (time.monotonic() - clock) / len(chosen)
        # As in the product: options that fail a plain check or the meaning check are dropped.
        kept: list[list[str]] = [
            [
                o for o in dict.fromkeys(options)
                if len(o) <= SHORT_ENOUGH * len(e.long) and acceptable(e.english, o, e.lang)
                and not labse.compare(e.english, o, e.lang)
            ]
            for e, options in zip(chosen, written, strict=True)
        ]  # fmt: skip
        for lang in LANGUAGES:
            texts = [k[0] for e, k in zip(chosen, kept, strict=True) if k and e.lang == lang]
            judge.warm(texts, lang)
        label = name.partition("=")[0]
        for lang in (*LANGUAGES, "all"):
            places = [n for n, e in enumerate(chosen) if lang in (e.lang, "all")]
            offered = [n for n in places if kept[n]]
            good = [
                n for n in offered
                if not judge.compare(chosen[n].english, kept[n][0], chosen[n].lang)
            ]  # fmt: skip
            print(
                f"| {label} | {lang} | {len(places)} | {len(offered)} | {len(good)} |", flush=True
            )
        print(f"{label}: {seconds:.2f} s each", flush=True)
        rows += [
            (label, e.lang, e.english, e.long, k[0] if k else "", " / ".join(w),
             judge.translate(k[0], e.lang) if k else "")
            for e, k, w in zip(chosen, kept, written, strict=True)
        ]  # fmt: skip
        out = args.folder / f"answers-{args.split}-{label}.tsv"
        with out.open("w", encoding="utf8", newline="") as file:
            csv.writer(file, delimiter="\t").writerows(r for r in rows if r[0] == label)


if __name__ == "__main__":
    main()
