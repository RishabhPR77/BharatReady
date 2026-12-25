"""Checks that read the text: leftover English, wrong formats, raw placeholders."""

from __future__ import annotations

import re
import unicodedata

from bharatready.languages import LATIN_WORD, Language, script_counts

# Words that normally stay in English in Indian-language interfaces.
DEFAULT_KEEP = frozenset(
    [
        "ok",
        "sms",
        "otp",
        "upi",
        "pin",
        "id",
        "email",
        "e-mail",
        "gst",
        "gstin",
        "pan",
        "ifsc",
        "kyc",
        "emi",
        "cod",
        "faq",
        "pdf",
        "app",
        "wifi",
        "wi-fi",
        "usb",
        "whatsapp",
        "google",
        "facebook",
        "instagram",
        "youtube",
        "twitter",
        "linkedin",
        "android",
        "ios",
        "iphone",
        "apple",
        "paytm",
        "phonepe",
        "rupay",
        "visa",
        "mastercard",
        "gpay",
        "amazon",
        "flipkart",
        "am",
        "pm",
        "kg",
        "km",
        "cm",
        "mm",
        "gb",
        "mb",
        "tb",
        "ltd",
        "pvt",
        "inc",
        "english",
    ]
)

_URLISH = re.compile(r"\S+@\S+|https?://\S+|www\.\S+|\b[\w-]+\.(?:com|in|org|net|io|dev|app)\b\S*")
_CODEISH = re.compile(r"\b(?=[\w-]*\d)[\w-]+\b|(?<!\w)[#@]\w+|\b\w+=\w+")
# Two letters are mostly units, such as km. These two are words that buttons use.
_SHORT_WORDS = frozenset({"go", "no"})

PLACEHOLDER = re.compile(
    r"""\{\{[^{}]*\}\}            # {{count}}
      | \$\{[^{}]*\}              # ${name}
      | \{\s*[A-Za-z_\u0900-\u0d7f][\w\u0900-\u0d7f]*\s*\}      # {name} or {नाम}
      | \{\s*\w+\s*,\s*(?:plural|select|selectordinal|number|date|time)\b   # {n, plural, ...}
      | \{\d+\}                   # {0}
      | %\(\w+\)[sd]              # %(name)s
      | (?<![\d%])%(?:\d+\$)?[sd@](?!\w)        # %s, %1$s
      | \[object\ Object\]
    """,
    re.VERBOSE,
)
LEAKED_VALUE = re.compile(r"(?<![\w.])(?:undefined|NaN)(?![\w.])|^null$")
RAW_KEY = re.compile(
    r"[a-z][A-Za-z0-9]*(?:[._][A-Za-z0-9]+)*\.[a-z][A-Za-z0-9]*(?:[._][A-Za-z0-9]+)*"
)

_AMOUNT = r"[\d०-९০-৯௦-௯౦-౯][\d०-९০-৯௦-௯౦-౯.,]*"
CURRENCY = re.compile(
    rf"(?:₹|(?<!\w)(?:Rs\.?|INR))\s*({_AMOUNT})|({_AMOUNT})\s*(?:₹|रुपये|रुपए|ரூபாய்|টাকা)"
)
BARE_AMOUNT = re.compile(rf"{_AMOUNT}")
INDIAN_AMOUNT = re.compile(r"(?:\d{1,3}|\d{1,2}(?:,\d{2})*,\d{3})(?:\.\d{1,2})?")
PLAIN_AMOUNT = re.compile(r"\d{4,5}(?:\.\d{1,2})?")

MONTH = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?"
    r"|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
)
ENGLISH_DATE = re.compile(
    rf"\b{MONTH}\.?\s+\d{{1,2}},?\s+\d{{4}}\b|\b\d{{1,2}}\s+{MONTH}\.?,?\s+\d{{4}}\b"
)
SLASH_DATE = re.compile(r"(?<![\d/])(\d{1,2})/(\d{1,2})/(\d{4}|\d{2})(?![\d/])")
ISO_DATE = re.compile(r"(?<![\w-])\d{4}-\d{2}-\d{2}(?![\w-])")


def _latin_words(text: str, keep: frozenset[str]) -> list[str]:
    text = _CODEISH.sub(" ", _URLISH.sub(" ", text))
    # Names of several words, such as "Tata Motors". The longest first, so none is cut in two.
    for name in sorted((k for k in keep if not LATIN_WORD.fullmatch(k)), key=len, reverse=True):
        text = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", " ", text, flags=re.IGNORECASE)
    return [w for w in LATIN_WORD.findall(text) if len(w) > 1 and w.lower() not in keep]


def find_untranslated(
    text: str, lang: Language, keep: frozenset[str] = DEFAULT_KEEP
) -> tuple[bool, str] | None:
    """Return (certain, explanation) when text was not translated into lang."""
    if lang.script == "Latin":
        return None
    counts = script_counts(text)
    own = counts.pop(lang.script, 0)
    if own == 0 and counts:
        other = max(counts, key=lambda k: counts[k])
        return True, f"This text is in {other} script on a {lang.name} page."

    # Placeholders are reported by their own check.
    cleaned = PLACEHOLDER.sub(" ", text)
    if LEAKED_VALUE.search(cleaned) or RAW_KEY.fullmatch(cleaned.strip()):
        return None
    if own == 0:
        words = _latin_words(cleaned, keep)
        if sum(map(len, words)) >= 3 or (words and words[0].lower() in _SHORT_WORDS):
            return True, f"This text is still in English on a {lang.name} page."
        return None

    # Three English words in a row inside translated text is a missed fragment.
    for run in re.findall(r"[A-Za-z][A-Za-z'’]*(?:[ ,]+[A-Za-z][A-Za-z'’]*){2,}", cleaned):
        words = _latin_words(run, keep)
        # All capitalised usually means a name, such as "Tata Consultancy Services".
        if len(words) >= 3 and not all(w[0].isupper() for w in words):
            return False, f"Part of this text is still in English: “{run.strip()}”."
    return None


def find_placeholder(text: str) -> str | None:
    """Return the raw placeholder or leaked value shown to the user, if any."""
    if m := PLACEHOLDER.search(text) or LEAKED_VALUE.search(text):
        return m.group()
    if RAW_KEY.fullmatch(text) and not _URLISH.fullmatch(text):
        return text
    return None


def _ascii_digits(text: str) -> str:
    return "".join(str(unicodedata.digit(c)) if c.isdigit() else c for c in text)


def group_indian(amount: str) -> str:
    """1234567.5 -> 12,34,567.5"""
    whole, _, fraction = amount.partition(".")
    head, tail = whole[:-3], whole[-3:]
    pairs: list[str] = []
    while head:
        pairs.insert(0, head[-2:])
        head = head[:-2]
    return ",".join([*pairs, tail]) + (f".{fraction}" if fraction else "")


def _bad_amount(raw: str) -> str | None:
    amount = _ascii_digits(raw).rstrip(".,")
    if INDIAN_AMOUNT.fullmatch(amount) or PLAIN_AMOUNT.fullmatch(amount):
        return None
    if re.fullmatch(r"\d[\d,]*(?:\.\d{1,2})?", amount):
        return (
            f"“{amount}” should be grouped the Indian way: {group_indian(amount.replace(',', ''))}."
        )
    return f"“{amount}” is not a valid Indian number format (expected style: 1,23,456.78)."


def find_bad_format(text: str, lang: Language, context: str = "") -> tuple[bool, str] | None:
    """Return (certain, explanation) for a wrongly formatted amount or date."""
    for m in CURRENCY.finditer(text):
        if problem := _bad_amount(m.group(1) or m.group(2)):
            return True, problem
    # "₹" and the number are often in separate elements.
    if (
        BARE_AMOUNT.fullmatch(text)
        and re.search(rf"(?:₹|Rs\.?|INR)\s*{re.escape(text)}(?![\d.,])", context)
        and (problem := _bad_amount(text))
    ):
        return True, problem

    for m in SLASH_DATE.finditer(_ascii_digits(text)):
        first, second = int(m.group(1)), int(m.group(2))
        if first <= 12 < second <= 31:
            return True, f"“{m.group()}” puts the month first. India writes day/month/year."
    if lang.script != "Latin" and (d := ENGLISH_DATE.search(text)):
        return True, f"The date “{d.group()}” is written in English on a {lang.name} page."
    if d := ISO_DATE.search(text):
        return False, f"“{d.group()}” is a machine-style date. Readers expect day, month, year."
    return None
