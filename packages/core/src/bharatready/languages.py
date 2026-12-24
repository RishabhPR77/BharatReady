"""Scripts and languages BharatReady understands."""

from __future__ import annotations

import re
from dataclasses import dataclass

SCRIPTS: dict[str, tuple[int, int]] = {
    "Devanagari": (0x0900, 0x097F),
    "Bengali": (0x0980, 0x09FF),
    "Gurmukhi": (0x0A00, 0x0A7F),
    "Gujarati": (0x0A80, 0x0AFF),
    "Odia": (0x0B00, 0x0B7F),
    "Tamil": (0x0B80, 0x0BFF),
    "Telugu": (0x0C00, 0x0C7F),
    "Kannada": (0x0C80, 0x0CFF),
    "Malayalam": (0x0D00, 0x0D7F),
}


@dataclass(frozen=True)
class Language:
    code: str
    name: str
    script: str

    @property
    def locale(self) -> str:
        return f"{self.code}-IN"


LANGUAGES: dict[str, Language] = {
    lang.code: lang
    for lang in (
        Language("en", "English", "Latin"),
        Language("hi", "Hindi", "Devanagari"),
        Language("mr", "Marathi", "Devanagari"),
        Language("ne", "Nepali", "Devanagari"),
        Language("bn", "Bengali", "Bengali"),
        Language("as", "Assamese", "Bengali"),
        Language("pa", "Punjabi", "Gurmukhi"),
        Language("gu", "Gujarati", "Gujarati"),
        Language("or", "Odia", "Odia"),
        Language("ta", "Tamil", "Tamil"),
        Language("te", "Telugu", "Telugu"),
        Language("kn", "Kannada", "Kannada"),
        Language("ml", "Malayalam", "Malayalam"),
    )
}

LATIN_WORD = re.compile(r"[A-Za-z][A-Za-z'’]*")


def get_language(code: str) -> Language:
    base = code.split("-")[0].lower()
    if base not in LANGUAGES:
        raise ValueError(f"Unsupported language '{code}'. Choose from: {', '.join(LANGUAGES)}")
    return LANGUAGES[base]


def script_counts(text: str) -> dict[str, int]:
    """How many characters of each Indian script the text contains."""
    counts: dict[str, int] = {}
    for ch in text:
        cp = ord(ch)
        # The danda signs are shared by several scripts, so they identify none.
        if cp in (0x0964, 0x0965):
            continue
        for name, (low, high) in SCRIPTS.items():
            if low <= cp <= high:
                counts[name] = counts.get(name, 0) + 1
                break
    return counts
