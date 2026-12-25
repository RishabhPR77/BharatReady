"""Suggests shorter translations with our own small model, on this computer.

It does the same as "advice.shorter", without an AI company. The model is a fine-tuned
IndicBART. See docs/BENCHMARK.md for how it was made and how often it is right.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Literal

from bharatready.advice import acceptable
from bharatready.glossary import Glossary
from bharatready.meaning import Labse, MeaningUnavailable

LANGUAGES = frozenset({"hi", "ta", "bn"})
OPTIONS = 4
# The end sign IndicBART was built with. Its tokenizer names another one, [SEP], as eos_token.
END = "</s>"
# The model learned these three as the first word of its input.
Size = Literal["short", "medium", "long"]


def load_parts(name: str, revision: str = "main") -> tuple[Any, Any]:
    """The tokenizer and the model, from a folder or from Hugging Face."""
    try:
        from transformers import AlbertTokenizer, MBartForConditionalGeneration
    except ImportError as error:
        raise MeaningUnavailable(
            "The shortening model needs extra packages. Install bharatready[shorten]."
        ) from error
    try:
        tokenizer = AlbertTokenizer.from_pretrained(
            name, revision=revision, do_lower_case=False, keep_accents=True
        )
        model = MBartForConditionalGeneration.from_pretrained(name, revision=revision)
    except Exception as error:
        raise MeaningUnavailable(f"Could not load the shortening model: {error}") from error
    return tokenizer, model


def encode_input(
    tokenizer: Any, english: str, text: str | None, lang: str, size: Size = "short"
) -> list[int]:
    """The length and the English, then the long translation if any, then the language."""

    def ids(value: str) -> list[int]:
        # Page text must not contain the model's own signs, such as </s>.
        clean = re.sub(r"</?s>|<2\w+>|\[(?:SEP|CLS|MASK)\]|<pad>", " ", value)
        found = tokenizer(clean, add_special_tokens=False, truncation=True, max_length=60)
        return list(found.input_ids)

    end = tokenizer.convert_tokens_to_ids(END)
    language = tokenizer.convert_tokens_to_ids(f"<2{lang}>")
    return [*ids(size), end, *ids(english), end, *([*ids(text), end] if text else []), language]


class Shortener:
    def __init__(
        self, name: str | Path, revision: str = "main", judge: Labse | None = None
    ) -> None:
        self.tokenizer, self.model = load_parts(str(name), revision)
        self.model.eval()
        self.judge = judge

    def write(self, english: str, text: str, lang: str) -> list[str]:
        """What the model writes, best first, without any check."""
        import torch

        ids = torch.tensor([encode_input(self.tokenizer, english, text, lang)])
        with torch.inference_mode():
            found = self.model.generate(
                ids, attention_mask=torch.ones_like(ids), num_beams=OPTIONS,
                num_return_sequences=OPTIONS, max_new_tokens=60, early_stopping=True,
                decoder_start_token_id=self.tokenizer.convert_tokens_to_ids(f"<2{lang}>"),
                eos_token_id=self.tokenizer.convert_tokens_to_ids(END), bos_token_id=None,
                pad_token_id=self.tokenizer.pad_token_id, forced_eos_token_id=None,
            )  # fmt: skip
        return [
            " ".join(t.split())
            for t in self.tokenizer.batch_decode(
                found, skip_special_tokens=True, clean_up_tokenization_spaces=False
            )
        ]

    def shorter(
        self, english: str, text: str, lang: str, glossary: Glossary | None = None
    ) -> list[str]:
        """Shorter translations that pass the checks, longest first. They still have to fit."""
        if lang not in LANGUAGES:
            return []
        good = [
            option
            for option in dict.fromkeys(self.write(english, text, lang))
            if len(option) < len(text)
            and acceptable(english, option, lang, glossary)
            and not (self.judge and self.judge.compare(english, option, lang))
        ]
        return sorted(good, key=len, reverse=True)
