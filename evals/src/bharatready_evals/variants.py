"""The planted bugs, and look-alikes that are not bugs."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Literal

from bharatready.models import Kind
from demo_shop.server import STRINGS

LANGS = ("hi", "ta", "bn")
# "measure" means the browser decides: did hiding the overflow really hide pixels?
Label = Literal["bug", "ok", "measure"]

# Where each text appears in the demo shop.
TARGETS: dict[str, tuple[str, ...]] = {
    "": ("home.title", "home.intro", "home.offer", "home.popular", "nav.account", "nav.help"),
    "product/42": (
        "product.42.name", "product.42.about", "product.add", "product.stock", "product.seller",
        "product.returns",
    ),
    "cart": ("cart.title", "cart.subtotal", "cart.delivery", "cart.total", "cart.checkout"),
    "checkout": ("checkout.title", "checkout.name", "checkout.method", "checkout.cod", "checkout.pay"),
    "account": ("account.title", "account.hello", "account.orders", "account.delivered", "account.track"),
    "help": ("help.title", "help.q1", "help.a1", "help.q2", "help.a2", "help.contact"),
}  # fmt: skip
AMOUNTS = {
    "product/42": "product.42.price", "cart": "cart.total.value", "account": "account.amount",
}  # fmt: skip
DATES = {"checkout": "checkout.date", "account": "account.date"}


@dataclass(frozen=True)
class Variant:
    name: str
    lang: str
    path: str
    target: str
    kind: Kind
    label: Label
    text: str | None = None
    # Applied in the page. WIDTH(n) is n times the natural width of the text.
    css: str | None = None

    @property
    def id(self) -> str:
        return hashlib.sha256(f"{self.name}|{self.lang}|{self.target}".encode()).hexdigest()[:12]

    @property
    def split(self) -> str:
        """Rules may be tuned on "dev". Scores are reported on "test"."""
        return "test" if int(self.id[-1], 16) % 2 else "dev"


def _layout(lang: str, path: str, target: str) -> list[Variant]:
    out = []

    def add(name: str, kind: Kind, label: Label, css: str) -> None:
        out.append(Variant(name, lang, path, target, kind, label, css=css))

    one_line = "display:block;white-space:nowrap;"
    for lh in (0.9, 1.0, 1.15, 1.3, 1.6):
        add(
            f"line-height-{lh}",
            "clipped",
            "measure",
            f"display:block;line-height:{lh};padding-block:0;overflow:hidden",
        )
    for size, weight, lh in (
        (13, 400, 1.0),
        (13, 400, 1.2),
        (22, 700, 1.05),
        (22, 700, 1.2),
        (30, 600, 1.1),
    ):
        add(
            f"font-{size}-{weight}-{lh}",
            "clipped",
            "measure",
            f"display:block;font-size:{size}px;font-weight:{weight};line-height:{lh};padding-block:0;overflow:hidden",
        )
    for n in (0.6, 0.85, 1.05):
        add(
            f"hidden-width-{n}", "cut_off", "measure", f"{one_line}width:WIDTH({n});overflow:hidden"
        )
    for n in (0.75, 1.1):
        add(
            f"ellipsis-{n}",
            "cut_off",
            "measure",
            f"{one_line}width:WIDTH({n});overflow:hidden;text-overflow:ellipsis",
        )
    spills: tuple[tuple[float, Label], ...] = ((0.7, "bug"), (1.2, "ok"))
    for n, label in spills:
        add(
            f"spill-{n}",
            "cut_off",
            label,
            f"{one_line}width:WIDTH({n});padding:0;text-align:left;background:#ddd;color:#000",
        )
    add(
        "one-line-window",
        "cut_off",
        "measure",
        "display:block;width:WIDTH(0.6);line-height:1.6;height:1.6em;padding-block:0;overflow:hidden",
    )
    return out


def _words(lang: str, path: str, target: str) -> list[Variant]:
    own, english = STRINGS[lang][target], STRINGS["en"][target]
    rows: list[tuple[str, Kind, Label, str]] = [
        ("english", "untranslated", "bug", english),
        ("wrong-script", "untranslated", "bug", STRINGS["ta" if lang == "hi" else "hi"][target]),
        ("partly-english", "untranslated", "bug", f"{own} with your next order"),
        ("brand-inside", "untranslated", "ok", f"WhatsApp {own}"),
        ("name-inside", "untranslated", "ok", f"{own} (Tata Neu)"),
        ("order-code", "untranslated", "ok", "BR-2041"),
        ("curly", "placeholder", "bug", f"{own} {{name}}"),
        ("double-curly", "placeholder", "bug", f"{{{{ count }}}} {own}"),
        ("printf", "placeholder", "bug", f"%s {own}"),
        ("leaked-value", "placeholder", "bug", f"{own} undefined"),
        ("raw-key", "placeholder", "bug", target),
        ("percent", "placeholder", "ok", f"50% {own}"),
        ("private-glyph", "tofu", "bug", f"{own} \ue83a"),
        ("broken-encoding", "tofu", "bug", own[:2] + "\ufffd" + own[2:]),
        ("joiner", "tofu", "ok", f"{own}\u200d"),
    ]
    return [Variant(n, lang, path, target, kind, label, text=t) for n, kind, label, t in rows]


def _formats(lang: str) -> list[Variant]:
    amounts: list[tuple[str, Label, str]] = [
        ("western-commas", "bug", "₹1,234,567.00"), ("lakh-western", "bug", "₹123,456"),
        ("european", "bug", "₹1.23456,78"), ("european-thousands", "bug", "₹12.345,00"),
        ("ungrouped-lakhs", "bug", "₹2500000"), ("rs-western", "bug", "Rs. 450,000"),
        ("three-decimals", "bug", "₹99.999"), ("shifted-comma", "bug", "₹12,3456"),
        ("indian", "ok", "₹12,34,567.00"), ("indian-crore", "ok", "₹1,23,45,678"),
        ("small", "ok", "₹499"), ("no-commas", "ok", "₹1299"), ("rs-indian", "ok", "Rs. 4,50,000"),
    ]  # fmt: skip
    dates: list[tuple[str, Label, str]] = [
        ("month-first", "bug", "11/20/2026"), ("month-first-short", "bug", "3/25/26"),
        ("english-long", "bug", "November 20, 2026"), ("english-short", "bug", "20 Nov 2026"),
        ("machine", "bug", "2026-11-20"), ("day-first", "ok", "20/11/2026"),
        ("both-small", "ok", "05/06/2026"),
    ]  # fmt: skip
    return [
        Variant(name, lang, path, target, "format", label, text=text)
        for places, rows in ((AMOUNTS, amounts), (DATES, dates))
        for path, target in places.items()
        for name, label, text in rows
    ]


def all_variants() -> list[Variant]:
    out: list[Variant] = []
    for lang in LANGS:
        for path, targets in TARGETS.items():
            for i, target in enumerate(targets):
                out += _layout(lang, path, target)
                # Text rules do not depend on the box, so a third of the places is enough.
                if i % 3 == 0:
                    out += _words(lang, path, target)
        out += _formats(lang)
    assert len({v.id for v in out}) == len(out)
    return out
