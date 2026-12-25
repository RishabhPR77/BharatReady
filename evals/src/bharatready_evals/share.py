"""Writes the files that leave this repository: the dataset, and sheets for native speakers.

uv run bharatready-share drafts
"""

from __future__ import annotations

import argparse
import csv
import json
from collections.abc import Iterable, Sequence
from importlib.resources import files
from pathlib import Path

from bharatready.languages import LANGUAGES
from demo_shop.server import STRINGS

from bharatready_evals.meaning import load
from bharatready_evals.variants import LANGS, all_variants

CARD = """---
license: mit
language: [en, hi, ta, bn]
pretty_name: BharatReady benchmark
size_categories: [1K<n<10K]
task_categories: [text-classification]
tags: [localization, translation-quality, i18n, indic]
configs:
- config_name: meaning
  data_files:
  - {{split: validation, path: meaning_dev.csv}}
  - {{split: test, path: meaning_test.csv}}
- config_name: layout
  data_files:
  - {{split: validation, path: layout_dev.csv}}
  - {{split: test, path: layout_test.csv}}
---
# BharatReady benchmark

Mistakes that appear when a website is shown in Hindi, Tamil or Bengali. Used to score [BharatReady](https://github.com/RishabhPR77/BharatReady), which has the checker, the demo shop and the [results](https://github.com/RishabhPR77/BharatReady/blob/main/docs/BENCHMARK.md).

**`meaning`** ({meaning} rows): an English shop text, a translation, and whether both say the same. The wrong ones are mistakes that matter: a changed number, a missing "not", "saved" for "spent", or another action.

**`layout`** ({layout} rows): changes to one text of the demo shop. `css` or `text` is put into the page at `path`, on the element whose `data-testid` is `target`. In `css`, `WIDTH(n)` means n times the natural width of the text. `label` is `bug`, `ok` (a look-alike that is no bug) or `measure`: there the browser decides, by comparing the picture with one where nothing is hidden. `bharatready_evals.bench` does this.

**Splits.** Tune on `validation`, report on `test`.

**Limits**
- The project's author wrote the texts with an AI assistant. **No native speaker has reviewed them yet.**
- The mistakes were planted in one small shop. Real websites are harder.
- The texts are short, clean and all about shopping.
"""


def _write(path: Path, head: Sequence[str], rows: Iterable[Sequence[object]]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    # With a mark at the start, or Excel shows Indian letters as nonsense.
    review = "utf-8-sig" if path.parent.name == "review" else "utf-8"
    found = list(rows)
    with path.open("w", encoding=review, newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerows([head, *found])
    return len(found)


def dataset(folder: Path) -> tuple[int, int]:
    meaning = layout = 0
    for split in ("dev", "test"):
        meaning += _write(
            folder / f"meaning_{split}.csv",
            ("language", "english", "translation", "same_meaning"),
            ((p.lang, p.english, p.translated, str(not p.changed).lower()) for p in load(split)),
        )
        layout += _write(
            folder / f"layout_{split}.csv",
            ("id", "name", "language", "path", "target", "kind", "label", "text", "css"),
            (
                (v.id, v.name, v.lang, v.path, v.target, v.kind, v.label, v.text or "", v.css or "")
                for v in all_variants()
                if v.split == split
            ),
        )
    card = CARD.format(meaning=meaning, layout=f"{layout:,}")
    (folder / "README.md").write_text(card, encoding="utf-8", newline="\n")
    return meaning, layout


def review(folder: Path) -> int:
    """One sheet per language with everything a native speaker should read."""
    site = files("bharatready_web")
    english = json.loads(site.joinpath("locales/en.json").read_text("utf-8"))
    said = json.loads(site.joinpath("messages.json").read_text("utf-8"))
    total = 0
    for lang in [*LANGUAGES][1:]:
        own = json.loads(site.joinpath(f"locales/{lang}.json").read_text("utf-8"))
        rows = [("Website", key, text, own[key]) for key, text in english.items()]
        rows += [("Message", "", text, words[lang]) for text, words in said.items()]
        if lang in LANGS:
            rows += [("Demo shop", k, text, STRINGS[lang][k]) for k, text in STRINGS["en"].items()]
            for split in ("dev", "test"):
                rows += [
                    (
                        "Pair: wrong on purpose" if p.changed else "Pair: same",
                        "",
                        p.english,
                        p.translated,
                    )
                    for p in load(split)
                    if p.lang == lang
                ]
        total += _write(
            folder / f"{lang}.csv",
            ("Where", "Key", "English", "Translation", "OK? (yes/no)", "Better text"),
            ((*row, "", "") for row in rows),
        )
    return total


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    folder = parser.parse_args().folder
    meaning, layout = dataset(folder / "dataset")
    print(f"dataset: {meaning} meaning and {layout} layout rows")
    print(f"review: {review(folder / 'review')} texts in {len(LANGUAGES) - 1} languages")


if __name__ == "__main__":
    main()
