"""How often the "not" rule questions a correct translation, on real ones made by people.

The translations of GNOME, KDE and Ubuntu are full of misplaced lines. So only pairs count that
mean the same according to LaBSE, a model that has nothing to do with the rule.
"""

from __future__ import annotations

import argparse
import random
import sys
from collections import defaultdict
from pathlib import Path

from bharatready.checks.pairs import _ENGLISH_NO, compare_negation
from bharatready.languages import get_language, script_counts
from bharatready.meaning import Labse

from bharatready_evals.shorten_data import FOLDER, JUNK, LANGUAGES, SURE, download


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, default=FOLDER)
    parser.add_argument("--each", type=int, default=250, help="pairs per language")
    args = parser.parse_args()
    args.folder.mkdir(parents=True, exist_ok=True)

    found: dict[str, dict[tuple[str, str], None]] = defaultdict(dict)
    for lang, english, text in download(args.folder):
        script = get_language(lang).script
        if (
            8 <= len(english) <= 120
            and _ENGLISH_NO.search(english)
            and not JUNK.search(english + text)
            and script_counts(text).get(script, 0) > 5
        ):
            found[lang][english, text] = None
    model, chance = Labse(), random.Random(2)
    for lang in LANGUAGES:
        pairs = chance.sample(list(found[lang]), min(args.each, len(found[lang])))
        rows = model.vectors([text for pair in pairs for text in pair])
        near = (rows[::2] * rows[1::2]).sum(axis=1)
        good = [p for p, n in zip(pairs, near, strict=True) if n >= SURE]
        wrong = [p for p in good if compare_negation(*p, get_language(lang))]
        print(f"{lang}: {len(good)} correct translations, {len(wrong)} questioned")
        for english, text in wrong:
            print(f"   {english[:90]} | {text[:90]}")


if __name__ == "__main__":
    main()
