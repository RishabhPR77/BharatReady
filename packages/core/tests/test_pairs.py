"""Checks that compare a translation with its English."""

import csv
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from bharatready.backtranslate import prepare
from bharatready.checks.pairs import (
    compare,
    compare_negation,
    compare_numbers,
    compare_placeholders,
)
from bharatready.files import check_files, flatten
from bharatready.glossary import Entry, Glossary
from bharatready.languages import get_language
from bharatready.models import Severity
from bharatready.runner import Options, run
from bharatready_evals import share

HI, TA, BN = get_language("hi"), get_language("ta"), get_language("bn")


@pytest.mark.parametrize(
    ("english", "translated", "wrong"),
    [
        ("Within 7 days", "7 दिनों के भीतर", False),
        ("Within 7 days", "७ दिनों के भीतर", False),
        ("Within 7 days", "10 दिनों के भीतर", True),
        ("₹123,456", "₹1,23,456", False),
        ("₹499.50", "₹499.05", True),
        ("Two items", "2 वस्तुएँ", False),
        ("2 items", "दो वस्तुएँ", False),
        ("Hello {0}", "नमस्ते {0}", False),
        ("2 of 5", "5 में से 2", False),
    ],
)
def test_numbers(english: str, translated: str, wrong: bool) -> None:
    assert bool(compare_numbers(english, translated)) is wrong


def test_negation() -> None:
    assert compare_negation("Do not share", "साझा करें", HI)
    assert not compare_negation("Do not share", "साझा न करें", HI)
    assert compare_negation("This cannot be returned", "திருப்பி அனுப்பலாம்", TA)
    assert not compare_negation("This cannot be returned", "திருப்பி அனுப்ப முடியாது", TA)
    assert compare_negation("No internet", "ইন্টারনেট আছে", BN)
    assert not compare_negation("No internet", "ইন্টারনেট নেই", BN)
    assert not compare_negation("Works without power", "বিদ্যুৎ ছাড়াই চলে", BN)
    assert compare_negation("Works without power", "বিদ্যুতে চলে", BN)
    assert compare_negation("No delivery fee", "বিনামূল্যে", BN)
    assert not compare_negation("Order No. 5", "ऑर्डर क्रमांक 5", HI)


@pytest.mark.parametrize(
    ("lang", "english", "translated"),
    [
        # Common ways to say "not", from the translations of GNOME and KDE.
        ("ta", "Could not open the file", "கோப்பைத் திறக்க முடியவில்லை"),
        ("ta", "You were not charged", "கட்டணம் வசூலிக்கப்படவில்லை"),
        ("ta", "It is not your turn", "இது உங்கள் முறையல்ல!"),
        ("bn", "The file was not found", "ফাইল পাওয়া যায়নি"),
        ("bn", "This will not be saved", "এটি সংরক্ষণ করা হবেনা"),
        ("bn", "Could not connect", "সংযোগ ব্যর্থ"),
        ("hi", "Could not connect", "कनेक्ट करने में असमर्थ"),
        ("hi", "Greyscale (without transparency)", "श्वेत श्याम (पारदर्शिता के बगैर)"),
        ("hi", "Whether or not to play a sound", "क्या ध्वनि बजानी है"),
        ("bn", "No border", "সীমারেখাবিহীন"),
    ],
)
def test_other_ways_to_say_not(lang: str, english: str, translated: str) -> None:
    assert compare_negation(english, translated, get_language(lang)) is None


@pytest.mark.parametrize(
    ("lang", "english", "translated"),
    [
        # Django tells Tamil readers that a superuser was not given all permissions.
        (
            "ta",
            "Designates that this user has all permissions without explicitly assigning them.",
            "இந்த பயனருக்கு எல்லா அங்கீகாரங்களும் வழங்கப்படவில்லை.",
        ),
        ("bn", "This company is not registered", "এই কোম্পানি নিবন্ধিত"),
        ("bn", "Do not drink water", "পানি পান করুন"),
        ("ta", "Not a good item", "நல்ல பொருள்"),
        ("ta", "No change", "சில்லறை உண்டு"),
    ],
)
def test_words_that_only_look_like_not(lang: str, english: str, translated: str) -> None:
    assert compare_negation(english, translated, get_language(lang))


def test_placeholders() -> None:
    assert not compare_placeholders("Hi {name}", "नमस्ते {name}")
    assert "missing" in (compare_placeholders("Hi {name}", "नमस्ते") or "")
    assert "changed to" in (compare_placeholders("Hi {name}", "नमस्ते {नाम}") or "")
    plural = "{n, plural, one {# item} other {# items}}"
    assert not compare_placeholders(plural, "{n, plural, one {# वस्तु} other {# वस्तुएँ}}")
    assert compare_placeholders(plural, "{संख्या} वस्तुएँ")


def test_glossary() -> None:
    glossary = Glossary(
        [
            Entry("order", "hi", ("ऑर्डर",), ("आदेश",)),
            Entry("card", "hi", ("कार्ड",)),
            Entry("gift card", "hi", ("उपहार पत्र",)),
            Entry("payment", "ta", ("கட்டணம்",)),
        ]
    )
    assert glossary.check("Your orders", "आपके ऑर्डर", "hi") == []
    assert [sure for sure, _ in glossary.check("Your order", "आपका आदेश", "hi")] == [True]
    assert [sure for sure, _ in glossary.check("Your order", "आपका सामान", "hi")] == [False]
    # The longer term wins, so "card" is not also expected.
    assert glossary.check("Buy a gift card", "उपहार पत्र खरीदें", "hi") == []
    # "border" is not "order", and another language's rules do not apply.
    assert glossary.check("Border", "सीमा", "hi") == []
    assert glossary.check("Your order", "உங்கள் பொருள்", "ta") == []
    # Tamil adds endings to words.
    assert glossary.check("Make payment", "கட்டணத்தை செலுத்து", "ta") == []


def test_glossary_search() -> None:
    glossary = Glossary([Entry(t, "hi", ("x",)) for t in ("order", "cart", "out of stock")])

    class Synonyms:
        def similarity(self, english: str, translated: str) -> float:
            return float((english, translated) == ("Your basket", "cart"))

    assert glossary.search("Your ordr", "hi")[0].term == "order"
    assert glossary.search("Now out of stok", "hi")[0].term == "out of stock"
    assert glossary.search("Your basket", "hi", Synonyms())[0].term == "cart"
    assert glossary.search("Your order", "ta") == []


def test_glossary_file(tmp_path: Path) -> None:
    path = tmp_path / "glossary.csv"
    path.write_text("term,lang,approved\norder,hi,ऑर्डर\n", "utf-8-sig")
    assert Glossary.load(path).entries[0].approved == ("ऑर्डर",)
    for bad in ("term,lang\norder,hi\n", "term,lang,approved\norder,hi,\n"):
        path.write_text(bad, "utf8")
        with pytest.raises(ValueError):
            Glossary.load(path)


def test_flatten() -> None:
    data = {"a": {"b": "x"}, "c": ["y", {"d": "z"}], "n": 3}
    assert flatten(data) == {"a.b": "x", "c.0": "y", "c.1.d": "z"}


def test_live_pages_are_judged_more_gently() -> None:
    page = list(compare("Within 7 days", "10 दिनों के भीतर", HI))
    file = list(compare("Within 7 days", "10 दिनों के भीतर", HI, from_file=True))
    assert [f[1] for f in page] == ["needs_review"]
    assert [f[1] for f in file] == ["breaks"]


def test_files(tmp_path: Path) -> None:
    def write(lang: str, data: object) -> None:
        (tmp_path / f"{lang}.json").write_text(json.dumps(data, ensure_ascii=False), "utf8")

    write("en", {"ok": "Cart", "days": "Within 7 days", "hi": "Hi {name}", "gone": "Help"})
    write("hi", {"ok": "कार्ट", "days": "10 दिनों के भीतर", "hi": "नमस्ते"})
    report = check_files(str(tmp_path / "{lang}.json"), ["hi", "ta"])
    assert {(i.selector, i.kind) for i in report.issues} == {
        ("days", "meaning"),
        ("hi", "placeholder"),
        ("gone", "untranslated"),
    }
    assert [e.lang for e in report.errors] == ["ta"]
    assert report.pages_checked == 4
    with pytest.raises(ValueError, match="lang"):
        check_files("en.json", ["hi"])


class AlwaysDoubts:
    def warm(self, texts: list[str], lang: str) -> None:
        pass

    def compare(self, english: str, translated: str, lang: str) -> tuple[Severity, str]:
        return "needs_review", "doubt"


def test_model_is_not_asked_when_a_rule_is_sure() -> None:
    sure = list(compare("7 days", "10 दिन", HI, model=AlwaysDoubts()))
    unsure = list(compare("7 days", "7 दिन", HI, model=AlwaysDoubts()))
    assert len(sure) == 1 and sure[0][2] != "doubt"
    assert [f[2] for f in unsure] == ["doubt"]


async def test_live_page_is_compared_with_english(tmp_path: Path) -> None:
    """The whole path: crawl, pair by position, compare, report."""
    pages = {
        "/en/": "<html lang=en><body><p>Returns within 7 days</p><p>Your order</p></body></html>",
        "/hi/": "<html lang=hi><body><p>10 दिनों के भीतर वापसी</p><p>आपका आदेश</p></body></html>",
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = pages.get(self.path)
            self.send_response(200 if body else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write((body or "").encode())

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        report = await run(
            Options(
                url=f"http://127.0.0.1:{server.server_port}/{{lang}}/",
                languages=["hi"],
                glossary=Glossary([Entry("order", "hi", ("ऑर्डर",), ("आदेश",))]),
            )
        )
    finally:
        server.shutdown()
    found = {(i.kind, i.severity, i.english) for i in report.issues}
    assert ("meaning", "needs_review", "Returns within 7 days") in found
    assert ("glossary", "warning", "Your order") in found


def test_text_is_prepared_for_back_translation() -> None:
    assert prepare("7 நாட்களுக்குள்", "ta") == "tam_Taml eng_Latn 7 नाट्कळुक्कुळ्"
    assert prepare("২টি বাকি।", "bn") == "ben_Beng eng_Latn 2टि बाकि ।"
    assert prepare("₹499.50, अभी", "hi") == "hin_Deva eng_Latn ₹ 499.50 , अभी"


def test_the_dataset_and_the_review_sheets(tmp_path: Path) -> None:
    meaning, layout = share.dataset(tmp_path / "dataset")
    assert meaning == 252 and layout > 1_000
    halves = []
    for split in ("dev", "test"):
        with (tmp_path / f"dataset/meaning_{split}.csv").open(encoding="utf-8", newline="") as file:
            halves.append({row["english"] for row in csv.DictReader(file)})
    assert halves[0] and halves[1] and not halves[0] & halves[1]
    share.review(tmp_path / "review")
    assert len(list((tmp_path / "review").glob("*.csv"))) == 12
    with (tmp_path / "review/ta.csv").open(encoding="utf-8-sig", newline="") as file:
        assert all(row["English"] and row["Translation"] for row in csv.DictReader(file))
