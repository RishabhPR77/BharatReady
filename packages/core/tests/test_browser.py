"""Layout checks on tiny pages with known answers, in a real browser."""

import asyncio
import sys
import threading
from collections.abc import AsyncIterator, Iterator
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from bharatready.browser import collect, launch, open_context
from bharatready.checks.run import check_items
from bharatready.languages import get_language
from bharatready.report import write_report
from bharatready.runner import Options, run
from demo_shop.server import serve
from playwright.async_api import Browser, Page

pytestmark = pytest.mark.browser
HI = get_language("hi")
FONT = "font: 32px 'Noto Sans', 'Noto Sans Devanagari', 'Nirmala UI', sans-serif"


@pytest.fixture(scope="session")
async def browser() -> AsyncIterator[Browser]:
    async with launch() as shared:
        yield shared


@pytest.fixture
async def page(browser: Browser) -> AsyncIterator[Page]:
    async with open_context(browser, HI) as context:
        yield await context.new_page()


async def kinds(page: Page, body: str) -> set[str]:
    await page.set_content(f'<html lang="hi"><body style="{FONT}">{body}</body></html>')
    return {i.kind for i in check_items(await collect(page), HI, "/")}


CASES = {
    "fits": ("<p>कमल</p>", set()),
    "matras clipped": ('<div style="line-height:1;overflow:hidden">हिन्दी में कीर्ति</div>', {"clipped"}),
    "tight but nothing lost": ('<div style="line-height:1;overflow:hidden">कमल नमक</div>', set()),
    "tight but not hidden": ('<div style="line-height:1">हिन्दी में कीर्ति</div>', set()),
    "clipped by a parent": (
        '<div style="overflow:hidden;height:32px"><b style="line-height:1;display:block">कीर्ति हूँ</b></div>',
        {"clipped"},
    ),
    "cut by width": ('<div style="width:90px;white-space:nowrap;overflow:hidden">ऑर्डर करें अभी</div>', {"cut_off"}),
    "ellipsis": (
        '<div style="width:90px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">ऑर्डर करें अभी</div>',
        {"cut_off"},
    ),
    "hidden second line": ('<div style="width:200px;height:50px;overflow:hidden">भुगतान करने के लिए यहाँ दबाएँ</div>', {"cut_off"}),
    "spills from button": ('<button style="font:inherit;width:90px;white-space:nowrap;padding:4px;text-align:left">ऑर्डर करें अभी</button>', {"cut_off"}),
    "scrollable": ('<div style="width:90px;white-space:nowrap;overflow:auto">ऑर्डर करें अभी</div>', set()),
    "screen reader only": ('<span style="position:absolute;width:1px;height:1px;overflow:hidden">मुख्य सामग्री</span>', set()),
    "closed menu": ('<div style="height:0;overflow:hidden"><p>मेनू</p></div>', set()),
    "off-screen slide": ('<div style="width:200px;overflow:hidden;position:relative;height:60px"><p style="position:absolute;left:400px">स्लाइड</p></div>', set()),
    "long placeholder": ('<input style="font:inherit;width:120px" placeholder="अपना पूरा नाम यहाँ लिखें">', {"cut_off"}),
    "placeholder that just fits": ('<input style="font:inherit;box-sizing:content-box;width:max-content;min-width:220px;padding:0 40px" placeholder="पूरा नाम लिखें">', set()),
    "no glyph": ("<p>नमस्ते \ue83a</p>", {"tofu"}),
    "marked as untranslatable": ('<p translate="no">Dukaan Bazaar</p><code>npm install</code>', set()),
    "english label": ('<button aria-label="Close menu">✕</button>', {"untranslated"}),
}  # fmt: skip


@pytest.mark.parametrize("name", CASES)
async def test_layout(page: Page, name: str) -> None:
    body, expected = CASES[name]
    assert await kinds(page, body) == expected


@pytest.mark.parametrize(
    "word", ["हिन्दी", "বাংলা", "ਪੰਜਾਬੀ", "ગુજરાતી", "ଓଡ଼ିଆ", "தமிழ்", "తెలుగు", "ಕನ್ನಡ", "മലയാളം"]
)
async def test_every_script_has_a_font(page: Page, word: str) -> None:
    """Catches a machine without Indian fonts before it reports fake problems."""
    await page.set_content(f"<p style='font-family:sans-serif'>{word}</p>")
    assert (await collect(page))[0].missing_chars == []


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="uses fontconfig")
async def test_real_missing_font(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """With only Latin fonts installed, Hindi and Tamil must be reported."""
    fonts = tmp_path / "fonts"
    fonts.mkdir()
    latin = next(Path("/usr/share/fonts").rglob("NotoSans-Regular.ttf"))
    (fonts / latin.name).write_bytes(latin.read_bytes())
    config = tmp_path / "fonts.conf"
    config.write_text(
        f"<?xml version='1.0'?><fontconfig><dir>{fonts}</dir>"
        f"<cachedir>{tmp_path}/cache</cachedir></fontconfig>"
    )
    monkeypatch.setenv("FONTCONFIG_FILE", str(config))
    async with launch() as browser, open_context(browser, HI) as context:
        page = await context.new_page()
        await page.set_content("<p>हिन्दी</p><p>தமிழ்</p><p>English</p>")
        items = await collect(page)
    assert [bool(i.missing_chars) for i in items] == [True, True, False]


@pytest.fixture
def shop() -> Iterator[ThreadingHTTPServer]:
    server = serve()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()


async def test_clean_shop_end_to_end(shop: ThreadingHTTPServer, tmp_path: Path) -> None:
    url = f"http://127.0.0.1:{shop.server_port}/{{lang}}/"
    report = await run(Options(url=url, languages=["hi", "ta", "bn"], out=tmp_path))
    assert report.issues == [] and report.errors == []
    assert report.pages_checked == 32  # 8 pages in 4 languages
    assert "Nothing found" in write_report(report, tmp_path).read_text("utf-8")


async def test_page_that_does_not_load_is_an_error(shop: ThreadingHTTPServer) -> None:
    url = f"http://127.0.0.1:{shop.server_port}/{{lang}}/"
    report = await run(Options(url=url, languages=["mr"], max_pages=1))
    assert [e.lang for e in report.errors] == ["mr"]


async def test_source_language_is_the_control(shop: ThreadingHTTPServer, tmp_path: Path) -> None:
    """A problem that English has too is not blamed on the translation."""
    css = "width:40px;white-space:nowrap;overflow:hidden"
    bugs = f'[{{"target":"home.title","css":"{css}"}},{{"target":"home.offer","text":"Free"}}]'
    url = f"http://127.0.0.1:{shop.server_port}/{{lang}}/?bugs={bugs}"
    report = await run(Options(url=url, languages=["hi"], max_pages=1, out=tmp_path))
    assert {(i.kind, i.also_in_source) for i in report.issues} == {
        ("cut_off", True), ("untranslated", False),
    }  # fmt: skip
    assert all((tmp_path / str(i.screenshot)).stat().st_size > 0 for i in report.issues)


async def test_requests_that_change_data_are_blocked(
    shop: ThreadingHTTPServer, browser: Browser
) -> None:
    blocked: list[str] = []
    base = f"http://127.0.0.1:{shop.server_port}/hi"
    async with open_context(browser, HI, blocked=blocked) as context:
        page = await context.new_page()
        await page.goto(f"{base}/account")
        await page.get_by_test_id("account.delete").click(no_wait_after=True)
        async with asyncio.timeout(10):
            while not blocked:
                await asyncio.sleep(0.02)
        # A new tab, because the blocked click is still opening its error page.
        page = await context.new_page()
        await page.goto(f"{base}/checkout")
        await page.evaluate("fetch('/hi/order', {method: 'POST'}).catch(() => 0)")
    assert getattr(shop, "changes", 0) == 0
    assert len(blocked) == 2


async def test_allowed_request_goes_through(shop: ThreadingHTTPServer, browser: Browser) -> None:
    base = f"http://127.0.0.1:{shop.server_port}/hi"
    async with open_context(browser, HI, allow_requests=[r"/hi/order$"]) as context:
        page = await context.new_page()
        await page.goto(f"{base}/checkout")
        await page.evaluate("fetch('/hi/order', {method: 'POST'}).then(r => r.status)")
    assert getattr(shop, "changes", 0) == 1
