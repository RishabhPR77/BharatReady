import pytest
from bharatready.models import Issue
from bharatready.urls import SiteUrls, normalise


def test_path_language() -> None:
    urls = SiteUrls("https://shop.in/{lang}/")
    assert urls.start("en") == "https://shop.in/en/"
    assert urls.translate("https://shop.in/en/cart?a=1", "hi") == "https://shop.in/hi/cart?a=1"
    assert urls.crawlable("https://shop.in/en/cart")
    assert not urls.crawlable("https://shop.in/hi/cart")
    assert not urls.crawlable("https://shop.in/enterprise")


def test_query_language() -> None:
    urls = SiteUrls("https://shop.in/?lang={lang}")
    assert (
        urls.translate("https://shop.in/cart?b=2&lang=en", "ta")
        == "https://shop.in/cart?b=2&lang=ta"
    )
    assert urls.translate("https://shop.in/cart", "ta") == "https://shop.in/cart?lang=ta"


def test_browser_language_keeps_the_address() -> None:
    assert (
        SiteUrls("https://shop.in/").translate("https://shop.in/cart", "hi")
        == "https://shop.in/cart"
    )


@pytest.mark.parametrize(
    "path", ["logout", "account/delete", "sign-out", "orders/5/cancel", "delete-account", "a.pdf"]
)
def test_unsafe_links_are_not_opened(path: str) -> None:
    assert not SiteUrls("https://shop.in/{lang}/").crawlable(f"https://shop.in/en/{path}")


def test_safe_lookalikes_are_opened() -> None:
    urls = SiteUrls("https://shop.in/{lang}/")
    assert urls.crawlable("https://shop.in/en/payments-help")
    assert not urls.crawlable("https://evil.example/en/")


def test_bad_address_and_normalise() -> None:
    with pytest.raises(ValueError, match="http"):
        SiteUrls("file:///etc/passwd")
    assert normalise("https://Shop.in/a?b=2&a=1#top") == "https://shop.in/a?a=1&b=2"


def test_fingerprint_ignores_numbers_and_page() -> None:
    def make(text: str, page: str) -> str:
        return Issue(kind="cut_off", severity="breaks", lang="hi", page=page, selector="a",
                     text=text, detail="").fingerprint  # fmt: skip

    assert make("5 आइटम", "/a") == make("12  आइटम", "/b")
    assert make("5 आइटम", "/a") != make("5 दिन", "/a")
