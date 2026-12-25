"""How the training examples for the shortening model are made, and the run that makes it."""

import random
import sys
from pathlib import Path

import pytest
from bharatready.shorten import encode_input
from bharatready_evals import shorten_night
from bharatready_evals.shorten_data import Example, our_own, split_of, tidy, usable
from bharatready_evals.shorten_train import batches, cuts, size_of


def test_examples_are_clean() -> None:
    assert tidy("फ़ाइल (_F)") == "फ़ाइल"
    assert tidy("_New  &File") == "New File"
    assert usable("Open file", "फ़ाइल खोलें", "hi")
    for english, text, why in (
        ("Open file", "Open file", "not translated"),
        ("Open file", "கோப்பைத் திற", "another script"),
        ("Open file", "फ़ाइल खोलें by Ravi", "English that is not in the original"),
        ("Hello {name}", "नमस्ते {name}", "a placeholder"),
        ("translator-credits", "रवि", "the name of a person"),
        ("Write to a@b.in", "a@b.in को लिखें", "an address"),
        ("Wait 5 minutes", "6 मिनट रुकें", "another number"),
    ):
        assert not usable(english, text, "hi"), why


def test_no_text_is_in_training_and_in_the_test() -> None:
    assert split_of("Open File...") == split_of("open file")
    splits = [split_of(f"text {n}") for n in range(2000)]
    assert 60 < splits.count("test") < 140 and 30 < splits.count("dev") < 90
    # The demo shop is a test set, so its texts are kept out of training.
    assert "your cart" in our_own() or len(our_own()) > 50


def test_length_is_judged_for_each_language() -> None:
    examples = [Example("hi", "x" * 10, "", "y" * n) for n in range(1, 31)]
    examples += [Example("ta", "x" * 10, "", "y" * n) for n in range(31, 61)]
    limits = cuts(examples)
    assert [size_of(examples[n], limits) for n in (0, 15, 29)] == ["short", "medium", "long"]
    assert [size_of(examples[n], limits) for n in (30, 45, 59)] == ["short", "medium", "long"]
    found = batches(examples, 7, random.Random(0))
    assert sorted(e for b in found for e in b) == sorted(examples)
    assert max(map(len, found)) == 7


class Tokenizer:
    eos_token_id = 3  # Not the sign the model was built with, as in the real tokenizer.

    def __call__(self, text: str, **_: object) -> "Tokenizer":
        self.input_ids = [ord(c) for c in text]
        return self

    def convert_tokens_to_ids(self, token: str) -> int:
        return {"<2hi>": 2, "</s>": 1}[token]


def test_page_text_cannot_contain_signs_of_the_model() -> None:
    ids = encode_input(Tokenizer(), "a</s><2ta>b", "ग[MASK]", "hi")
    text = "".join(map(chr, ids))
    assert text.startswith("short\x01a") and text.endswith("\x01\x02")
    assert "<" not in text and "MASK" not in text and text.count("\x01") == 3


def test_the_night_run_goes_on_after_an_interruption(tmp_path: Path) -> None:
    night = shorten_night.Night(tmp_path)
    # Any module will do: "this" ignores the folder it is given.
    assert night.step("first", "this")
    assert "Beautiful is better" in night.log.read_text("utf8")
    night.log.unlink()
    assert night.step("first", "this")
    assert "already done" in night.log.read_text("utf8")
    assert not night.step("second", "no_such_module")
    assert not (tmp_path / "second.done").exists()


def test_the_night_run_needs_a_charger(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(shorten_night, "on_battery", lambda: True)
    monkeypatch.setattr(sys, "argv", ["night", "--folder", str(tmp_path)])
    with pytest.raises(SystemExit, match="charger"):
        shorten_night.main()
