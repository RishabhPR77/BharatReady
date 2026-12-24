"""Translates text back to English, using IndicTrans2 from AI4Bharat.

A wrong translation is easier to notice in English: "Payment failed" comes back as
"The payment was successful". It runs on this computer, so no text is sent anywhere.
"""

from __future__ import annotations

import re
import threading
import unicodedata
from typing import Any

from bharatready.languages import get_language
from bharatready.meaning import Labse, MeaningUnavailable
from bharatready.models import Severity

# The model comes with its own Python code, which was read before use. The fixed version
# means different code cannot be downloaded later.
_MODEL = "ai4bharat/indictrans2-indic-en-dist-200M"
_REVISION = "d66a2122ad6d28184f3dc3797b652bd80ae3f65f"
# The model's name for each language, and where the language's script starts in Unicode.
_LANGUAGES = {
    "hi": ("hin_Deva", 0x900), "mr": ("mar_Deva", 0x900), "bn": ("ben_Beng", 0x980),
    "pa": ("pan_Guru", 0xA00), "gu": ("guj_Gujr", 0xA80), "or": ("ory_Orya", 0xB00),
    "ta": ("tam_Taml", 0xB80), "te": ("tel_Telu", 0xC00), "kn": ("kan_Knda", 0xC80),
    "ml": ("mal_Mlym", 0xD00),
}  # fmt: skip
# Similarity to the text plus similarity to its back-translation, so at most 2. Chosen on
# the tuning half of evals/data/meaning_pairs.tsv. See docs/BENCHMARK.md.
THRESHOLD = 1.5
_BATCH = 16


def prepare(text: str, lang: str) -> str:
    """The form the model was trained on: Devanagari letters and spaced punctuation."""
    tag, start = _LANGUAGES[lang]
    text = unicodedata.normalize("NFC", text)
    text = "".join(str(unicodedata.digit(c)) if c.isdigit() else c for c in text)
    # Indian scripts are laid out alike in Unicode, so moving a letter converts it.
    text = "".join(
        chr(ord(c) - start + 0x900) if start <= ord(c) < start + 0x70 else c for c in text
    )
    text = re.sub(r"([।,;:?!()\"“”₹%])", r" \1 ", text)
    text = re.sub(r"(?<!\d)\.|\.(?!\d)", " . ", text)
    return f"{tag} eng_Latn {' '.join(text.split())}"


def _plain(text: str) -> str:
    return re.sub(r"[^\w₹ ]", "", text.casefold()).strip()


class BackTranslator:
    """A MeaningModel that compares the English with the text and its back-translation."""

    def __init__(self, labse: Labse, threshold: float = THRESHOLD) -> None:
        try:
            import torch
            from transformers import AutoModelForSeq2SeqLM, AutoTokenizer
        except ImportError as error:
            raise MeaningUnavailable(
                "Back-translation needs extra packages. Install bharatready[back-translation]."
            ) from error
        options = {"revision": _REVISION, "trust_remote_code": True}
        try:
            self._tokenizer: Any = AutoTokenizer.from_pretrained(_MODEL, **options)
            self._model: Any = AutoModelForSeq2SeqLM.from_pretrained(_MODEL, **options).eval()
        except Exception as error:
            raise MeaningUnavailable(
                f"Could not load IndicTrans2. Accept its terms at https://huggingface.co/{_MODEL} "
                f"and sign in with `hf auth login`, then try again. ({type(error).__name__})"
            ) from error
        self._torch: Any = torch
        self._labse = labse
        self.threshold = threshold
        self._done: dict[tuple[str, str], str] = {}
        # One at a time: the model already uses every processor core.
        self._lock = threading.Lock()

    def warm(self, texts: list[str], lang: str) -> None:
        """Translate many texts together, which is several times faster than one by one."""
        if lang not in _LANGUAGES:
            return
        with self._lock:
            todo = sorted({t for t in texts if (t, lang) not in self._done}, key=len)
            # Texts of similar length go together, so little work is spent on padding.
            for start in range(0, len(todo), _BATCH):
                group = todo[start : start + _BATCH]
                batch = self._tokenizer(
                    [prepare(t, lang) for t in group],
                    return_tensors="pt", padding=True, truncation=True, max_length=256,
                )  # fmt: skip
                with self._torch.inference_mode():
                    ids = self._model.generate(**batch, num_beams=4, max_length=256)
                for text, english in zip(
                    group, self._tokenizer.batch_decode(ids, skip_special_tokens=True), strict=True
                ):
                    english = re.sub(r"\s+([,.;:?!%)])", r"\1", english).replace("₹ ", "₹")
                    self._done[text, lang] = english

    def translate(self, text: str, lang: str) -> str:
        self.warm([text], lang)
        return self._done[text, lang]

    def similarity(self, english: str, translated: str) -> float:
        return self._labse.similarity(english, translated)

    def score(self, english: str, translated: str, lang: str) -> float:
        back = self.translate(translated, lang)
        return self.similarity(english, translated) + self.similarity(_plain(english), _plain(back))

    def compare(self, english: str, translated: str, lang: str) -> tuple[Severity, str] | None:
        if get_language(lang).code not in _LANGUAGES:
            return self._labse.compare(english, translated, lang)
        if self.score(english, translated, lang) >= self.threshold:
            return None
        return "needs_review", (
            "This may not mean the same as the English. "
            f"Translated back, it says “{self.translate(translated, lang).rstrip('.')}”."
        )
