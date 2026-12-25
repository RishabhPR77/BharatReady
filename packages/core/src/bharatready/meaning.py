"""Judges whether a translation means the same as the English, using LaBSE.

LaBSE turns a sentence in any language into a list of numbers. Sentences that mean the
same get similar numbers. It runs on this computer, so no text is sent anywhere.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from bharatready.models import Severity

# Fixed versions, so a change to the published model cannot change results.
_MODEL = ("Xenova/LaBSE", "147002d501fc76ecd313c631999ea796520fea74")
_DENSE = ("sentence-transformers/LaBSE", "836121a0533e5664b21c7aacc5d22951f2b8b25b")
# Chosen on the tuning half of evals/data/meaning_pairs.tsv. See docs/BENCHMARK.md.
THRESHOLD = 0.68


class MeaningUnavailable(Exception):
    pass


def _download(repo: tuple[str, str], name: str) -> Path:
    from huggingface_hub import hf_hub_download

    # Both repositories are public, so the user's own token is not needed or sent.
    return Path(hf_hub_download(repo[0], name, revision=repo[1], token=False))


class Labse:
    def __init__(self, threshold: float = THRESHOLD) -> None:
        try:
            import numpy as np
            import onnxruntime
            from safetensors.numpy import load_file
            from tokenizers import Tokenizer
        except ImportError as error:
            raise MeaningUnavailable(
                "Meaning checks need extra packages. Install bharatready[meaning]."
            ) from error
        try:
            model = _download(_MODEL, "onnx/model_int8.onnx")
            words = _download(_MODEL, "tokenizer.json")
            dense = load_file(_download(_DENSE, "2_Dense/model.safetensors"))
        except Exception as error:
            raise MeaningUnavailable(f"Could not download the meaning model: {error}") from error
        self.threshold = threshold
        self._np: Any = np
        self._weights, self._bias = dense["linear.weight"], dense["linear.bias"]
        self._tokenizer: Any = Tokenizer.from_file(str(words))
        self._tokenizer.enable_truncation(256)
        self._session: Any = onnxruntime.InferenceSession(
            str(model), providers=["CPUExecutionProvider"]
        )
        self._inputs = {i.name for i in self._session.get_inputs()}
        # Menus and footers repeat on every page.
        self._vector = lru_cache(maxsize=10_000)(self._embed)

    def _embed(self, text: str) -> Any:
        np = self._np
        ids = np.array([self._tokenizer.encode(text).ids], dtype=np.int64)
        every = {
            "input_ids": ids,
            "attention_mask": np.ones_like(ids),
            "token_type_ids": np.zeros_like(ids),
        }
        hidden = self._session.run(None, {k: v for k, v in every.items() if k in self._inputs})[0]
        vector = np.tanh(hidden[0, 0] @ self._weights.T + self._bias)
        return vector / np.linalg.norm(vector)

    def vectors(self, texts: list[str], batch: int = 64) -> Any:
        """The numbers for many texts at once, one row each. Much faster than one by one."""
        np = self._np
        rows = np.zeros((len(texts), 768), dtype=np.float32)
        # Texts of similar length together, so little is wasted on padding.
        order = sorted(range(len(texts)), key=lambda n: len(texts[n]))
        for start in range(0, len(order), batch):
            part = order[start : start + batch]
            ids = [self._tokenizer.encode(texts[n]).ids for n in part]
            size = max(map(len, ids))
            padded = np.array([i + [0] * (size - len(i)) for i in ids], dtype=np.int64)
            every = {
                "input_ids": padded,
                "attention_mask": (np.arange(size) < np.array([[len(i)] for i in ids])) * 1,
                "token_type_ids": np.zeros_like(padded),
            }
            inputs = {k: v.astype(np.int64) for k, v in every.items() if k in self._inputs}
            found = np.tanh(self._session.run(None, inputs)[0][:, 0] @ self._weights.T + self._bias)
            rows[part] = found / np.linalg.norm(found, axis=1, keepdims=True)
        return rows

    def similarity(self, english: str, translated: str) -> float:
        return float(self._vector(english) @ self._vector(translated))

    def warm(self, texts: list[str], lang: str) -> None:
        pass  # Fast enough one by one.

    def compare(self, english: str, translated: str, lang: str) -> tuple[Severity, str] | None:
        score = self.similarity(english, translated)
        if score >= self.threshold:
            return None
        # The model misjudges some correct translations, so a person decides.
        return "needs_review", (
            f"This may not mean the same as the English (similarity {score:.2f}, "
            f"expected {self.threshold:.2f} or more)."
        )
