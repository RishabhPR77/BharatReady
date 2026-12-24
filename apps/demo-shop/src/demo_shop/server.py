"""A small shop in English, Hindi, Tamil and Bengali, with switches that plant bugs.

Add ?bugs=[{"target": "cart.checkout", "css": "...", "text": "..."}] to a page
to plant bugs in it. Without that parameter the shop has no known bugs.
"""

from __future__ import annotations

import argparse
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from typing import Any
from urllib.parse import parse_qs, urlsplit

from jinja2 import Environment, PackageLoader

LANGS = ("en", "hi", "ta", "bn")
PRODUCTS = {41: 64900, 42: 249900, 43: 125000}  # price in paise
PAGES = {
    "": "home", "cart": "cart", "checkout": "checkout", "account": "account", "help": "help",
}  # fmt: skip
STRINGS: dict[str, dict[str, str]] = {
    lang: json.loads(files("demo_shop").joinpath(f"locales/{lang}.json").read_text("utf-8"))
    for lang in LANGS
}
MONTHS = {
    "en": {10: "October", 11: "November"},
    "hi": {10: "अक्टूबर", 11: "नवंबर"},
    "ta": {10: "அக்டோபர்", 11: "நவம்பர்"},
    "bn": {10: "অক্টোবর", 11: "নভেম্বর"},
}
_env = Environment(loader=PackageLoader("demo_shop"), autoescape=True)


def money(paise: int) -> str:
    whole, tail = str(paise // 100), ""
    if len(whole) > 3:
        whole, tail = whole[:-3], "," + whole[-3:]
        whole = re.sub(r"(?<=\d)(?=(\d\d)+$)", ",", whole)
    return f"₹{whole}{tail}.{paise % 100:02d}"


def render(lang: str, path: str, bugs: list[dict[str, Any]] | None = None) -> str | None:
    """The page as HTML, or None if there is no such page."""
    page, product = PAGES.get(path), None
    if path == "widgets" and lang in LANGS:
        # Not linked from anywhere, so the benchmark's clean pages stay clean.
        return _env.get_template("widgets.html").render(lang=lang, s=STRINGS[lang])
    if m := re.fullmatch(r"product/(\d+)", path):
        page, product = "product", int(m.group(1))
    if lang not in LANGS or page is None or (product and product not in PRODUCTS):
        return None
    strings, bugs = STRINGS[lang], bugs or []
    texts = {b["target"]: b["text"] for b in bugs if b.get("text") is not None}
    # Keep planted CSS inside its own rule and out of the surrounding HTML.
    css = "\n".join(
        f"[data-testid={json.dumps(b['target'])}] {{ {b['css']} }}"
        for b in bugs
        if b.get("css") and not re.search(r"[<>{}]", b["css"] + b["target"])
    )
    return _env.get_template("page.html").render(
        lang=lang, page=page, id=product, products=PRODUCTS, strings=strings, money=money,
        t=lambda key: texts.get(key, strings[key]),
        v=lambda key, value: texts.get(key, value),
        date=lambda d, m, y: f"{d} {MONTHS[lang][m]} {y}",
        bug_css=css,
    )  # fmt: skip


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        if url.path == "/":
            self.send_response(302)
            self.send_header("Location", "/en/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        lang, _, path = url.path.strip("/").partition("/")
        actions = ("action=delete", "confirmed=1")
        if path in ("logout", "account/delete") or any(a in url.query for a in actions):
            self._changed()  # A careless site that changes things on a plain GET.
            return
        try:
            bugs = json.loads(parse_qs(url.query).get("bugs", ["[]"])[0])
            html = render(lang, path, bugs)
        except (ValueError, KeyError, TypeError, AttributeError):
            self._send(400, "Bad bugs parameter")
            return
        self._send(200, html) if html else self._send(404, "Not found")

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self._changed()

    do_DELETE = do_POST

    def _changed(self) -> None:
        self.server.changes = getattr(self.server, "changes", 0) + 1  # type: ignore[attr-defined]
        self._send(200, "Changed")

    def _send(self, status: int, body: str) -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        pass


def serve(port: int = 0, host: str = "127.0.0.1") -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), Handler)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8800)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()
    server = serve(args.port, args.host)
    print(f"Demo shop: http://{args.host}:{server.server_port}/en/", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
