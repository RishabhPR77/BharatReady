"""How a site puts the language in its address, and which links are safe to open."""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qsl, urldefrag, urlencode, urlsplit, urlunsplit

# Opening these links can change something, even with a plain GET.
UNSAFE_PATH = re.compile(
    r"(?:^|[/_-])(?:log-?out|sign-?out|delete|remove|unsubscribe|deactivate|pay|cancel)(?:$|[/_.-])",
    re.IGNORECASE,
)
NOT_A_PAGE = re.compile(
    r"\.(?:pdf|zip|png|jpe?g|gif|svg|webp|mp4|mp3|csv|xlsx?|docx?|xml|json|apk)$", re.IGNORECASE
)


def unsafe_url(url: str) -> bool:
    """Whether the path or the query names an action, such as ?action=delete."""
    parts = urlsplit(url)
    query = "/".join(f"{k}/{v}" for k, v in parse_qsl(parts.query, keep_blank_values=True))
    return bool(UNSAFE_PATH.search(parts.path) or UNSAFE_PATH.search(f"/{query}"))


def normalise(url: str) -> str:
    parts = urlsplit(urldefrag(url).url)
    query = urlencode(sorted(parse_qsl(parts.query, keep_blank_values=True)))
    return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path or "/", query, ""))


@dataclass(frozen=True)
class SiteUrls:
    """Maps a page in the source language to the same page in another one.

    The template marks where the language goes: "https://shop.in/{lang}/" or
    "https://shop.in/?lang={lang}". Without a marker, the site is expected to
    choose from the browser language or a cookie, so the address stays the same.
    """

    template: str
    source: str = "en"

    def __post_init__(self) -> None:
        if urlsplit(self.template).scheme not in ("http", "https"):
            raise ValueError(f"The address must start with http:// or https://: {self.template}")

    @property
    def query_key(self) -> str | None:
        pairs = parse_qsl(urlsplit(self.template).query)
        return next((k for k, v in pairs if v == "{lang}"), None)

    def start(self, lang: str) -> str:
        return normalise(self.template.replace("{lang}", lang))

    def translate(self, url: str, lang: str) -> str:
        if "{lang}" not in self.template:
            return url
        parts = urlsplit(url)
        if key := self.query_key:
            pairs = [(k, v) for k, v in parse_qsl(parts.query) if k != key]
            query = urlencode(sorted([*pairs, (key, lang)]))
            return urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))
        before = self.template.split("{lang}")[0]
        source_prefix = before + self.source
        if url.startswith(source_prefix):
            return before + lang + url[len(source_prefix) :]
        return url

    def crawlable(self, url: str) -> bool:
        """Same site, same language, an ordinary page, and safe to open."""
        parts, home = urlsplit(url), urlsplit(self.start(self.source))
        if (parts.scheme, parts.netloc.lower()) != (home.scheme, home.netloc.lower()):
            return False
        if unsafe_url(url) or NOT_A_PAGE.search(parts.path):
            return False
        if self.query_key or "{lang}" not in self.template:
            return True
        prefix = self.template.split("{lang}")[0] + self.source
        return url == prefix or url.startswith((prefix + "/", prefix + "?"))
