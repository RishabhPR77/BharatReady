import pytest
from bharatready.checks.text import (
    find_bad_format,
    find_placeholder,
    find_untranslated,
    group_indian,
)
from bharatready.languages import get_language

HI, TA, EN = map(get_language, ("hi", "ta", "en"))


@pytest.mark.parametrize("text", ["Free delivery", "Add to cart", "Track order BR-2041", "Pay"])
def test_english_is_untranslated(text: str) -> None:
    found = find_untranslated(text, HI)
    assert found and found[0]


@pytest.mark.parametrize(
    "text",
    ["कार्ट में जोड़ें", "UPI", "OK", "BR-2041", "₹1,299", "help@example.com", "www.example.in/a",
     "WhatsApp पर भेजें", "Tata Consultancy Services में नौकरी", "—", "", "{name}"],
)  # fmt: skip
def test_translated_or_neutral_text_passes(text: str) -> None:
    assert find_untranslated(text, HI) is None


def test_wrong_script_and_partial_translation() -> None:
    assert "Tamil" in find_untranslated("கூடை", HI)[1]
    certain, detail = find_untranslated("मुफ़्त delivery on all orders आज", HI)
    assert not certain and "delivery on all orders" in detail
    assert find_untranslated("Free delivery", EN) is None


def test_keep_list_is_respected() -> None:
    assert find_untranslated("Dukaan Prime", HI, frozenset({"dukaan", "prime"})) is None
    names = frozenset({"tata motors", "motors", "material for mkdocs"})
    assert find_untranslated("Tata Motors", HI, names) is None
    assert find_untranslated("Material for MkDocs", HI, names) is None
    assert find_untranslated("यह material for mkdocs से बना है", HI, names) is None
    assert find_untranslated("Tata Motorsport", HI, names)
    # Found by checking Django and Sphinx.
    assert find_untranslated("Go", HI) and find_untranslated("km", HI) is None
    assert find_untranslated("DEBUG=True", HI) is None


@pytest.mark.parametrize(
    "text",
    ["नमस्ते {name}", "{{count}} आइटम", "${total}", "%s मिले", "%1$s", "%(name)s", "{0} दिन",
     "undefined", "₹NaN", "null", "[object Object]", "checkout.pay_button",
     "{count, plural, one {# item} other {# items}}"],
)  # fmt: skip
def test_placeholders_are_found(text: str) -> None:
    assert find_placeholder(text)


@pytest.mark.parametrize(
    "text",
    ["50% छूट", "100%", "50%डिस्काउंट", "null and void", "कुल: 5", "example.com", "e.g.", "1.5", "a/b"],
)
def test_ordinary_text_is_not_a_placeholder(text: str) -> None:
    assert find_placeholder(text) is None


@pytest.mark.parametrize(
    "text",
    ["₹1.23456,78", "₹123,456", "₹1,234,567.50", "Rs. 12,34,56", "₹12.345", "₹2500000",
     "11/20/2026", "November 20, 2026", "20 Nov 2026", "2026-11-20"],
)  # fmt: skip
def test_bad_formats_are_found(text: str) -> None:
    assert find_bad_format(text, HI)


@pytest.mark.parametrize(
    "text",
    ["₹1,23,456.78", "₹499", "₹1299", "₹45000", "₹12,34,567", "₹१,२३,४५६", "Rs 1,299.",
     "₹1.5 लाख", "20/11/2026", "05/06/2026", "20 नवंबर 2026", "BR-2041-22", "1,234,567", "5.0"],
)  # fmt: skip
def test_good_formats_pass(text: str) -> None:
    assert find_bad_format(text, HI) is None


def test_amount_split_from_its_currency_sign() -> None:
    assert find_bad_format("123,456", HI, context="₹ 123,456")
    assert find_bad_format("123,456", HI, context="123,456 व्यूज़") is None


def test_english_dates_are_fine_in_english() -> None:
    assert find_bad_format("November 20, 2026", EN) is None


@pytest.mark.parametrize(
    ("raw", "grouped"),
    [("999", "999"), ("1000", "1,000"), ("123456", "1,23,456"), ("1234567.5", "12,34,567.5")],
)
def test_group_indian(raw: str, grouped: str) -> None:
    assert group_indian(raw) == grouped
