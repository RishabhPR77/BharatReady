"""What search engines and AI assistants read to find this website and understand what it does."""

from __future__ import annotations

from collections.abc import Callable
from importlib.resources import files
from typing import Any

from bharatready.languages import LANGUAGES

from bharatready_web import view

SOURCE = "https://github.com/RishabhPR77/BharatReady"
# The pages that are the same for everybody.
PAGES = ("", "guide", "demo", "privacy")
CHECKED = [lang.name for lang in LANGUAGES.values() if lang.code != "en"]


def robots(base_url: str) -> str:
    """AI crawlers are welcome too, so there is one rule for all of them."""
    return f"User-agent: *\nAllow: /\nDisallow: /api/\n\nSitemap: {base_url}/sitemap.xml\n"


def sitemap(base_url: str) -> str:
    entries = []
    for page in PAGES:
        others = "".join(
            f'<xhtml:link rel="alternate" hreflang="{ui}" href="{base_url}/{ui}/{page}"/>'
            for ui in view.UI
        )
        entries += [f"<url><loc>{base_url}/{ui}/{page}</loc>{others}</url>" for ui in view.UI]
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" '
        'xmlns:xhtml="http://www.w3.org/1999/xhtml">\n' + "\n".join(entries) + "\n</urlset>\n"
    )


def llms(base_url: str) -> str:
    """See llmstxt.org."""
    text = files("bharatready_web").joinpath("llms.txt").read_text("utf-8")
    return text.replace("{base}", base_url).replace(
        "{languages}", f"{', '.join(CHECKED[:-1])} and {CHECKED[-1]}"
    )


# These prove to Google and Bing who owns the website. They are not secret, and have to stay.
GOOGLE = "googlef126984e8702baf1.html"
BING = "2097FF6E58F1C9F5392885A77DB4FA7E"

FILES: dict[str, tuple[str, Callable[[str], str]]] = {
    "/robots.txt": ("text/plain", robots),
    "/sitemap.xml": ("application/xml", sitemap),
    "/llms.txt": ("text/plain", llms),
    f"/{GOOGLE}": ("text/html", lambda _: f"google-site-verification: {GOOGLE}"),
    "/BingSiteAuth.xml": (
        "application/xml",
        lambda _: f'<?xml version="1.0"?>\n<users>\n\t<user>{BING}</user>\n</users>',
    ),
}


def product(base_url: str, t: Callable[..., str], ui: str) -> dict[str, Any]:
    """The product for machines, in the words of schema.org."""
    return {
        "@context": "https://schema.org",
        "@type": "SoftwareApplication",
        "name": "BharatReady",
        "url": f"{base_url}/{ui}/",
        "description": t("intro", count=len(CHECKED)),
        "applicationCategory": "DeveloperApplication",
        "operatingSystem": "Web, Windows, macOS, Linux",
        "isAccessibleForFree": True,
        "offers": {"@type": "Offer", "price": "0", "priceCurrency": "INR"},
        "license": f"{SOURCE}/blob/main/LICENSE",
        "inLanguage": list(view.UI),
        "featureList": [t(f"kind_{kind}") for kind in view.KINDS],
        "image": f"{base_url}/static/preview.png",
        "sameAs": [
            SOURCE,
            "https://pypi.org/project/bharatready/",
            "https://huggingface.co/datasets/rishabhptdr/bharatready-benchmark",
        ],
    }
