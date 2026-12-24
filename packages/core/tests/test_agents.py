"""The explorer must open things without changing anything. The fixer must not lie."""

import subprocess
import threading
from collections.abc import AsyncIterator, Iterator
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from bharatready.browser import launch, open_context
from bharatready.explore import risky
from bharatready.fix import candidates
from bharatready.languages import get_language
from bharatready.models import Fix, Issue
from bharatready.runner import Options, run
from bharatready.source import SourceTree
from bharatready.urls import unsafe_url
from demo_shop.server import serve
from playwright.async_api import Browser


@pytest.fixture
def shop() -> Iterator[ThreadingHTTPServer]:
    server = serve()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()


@pytest.fixture(scope="session")
async def browser() -> AsyncIterator[Browser]:
    async with launch() as b:
        yield b


def changes(shop: ThreadingHTTPServer) -> int:
    return getattr(shop, "changes", 0)


@pytest.mark.parametrize(
    "label",
    ["Delete", "Log out", "Pay", "Place order", "हटाएँ", "हटाएं", "लॉगआउट", "लॉग आउट करें",
     "கணக்கை நீக்கு", "অ্যাকাউন্ট মুছুন", "लॉग\u200dआउट"],
)  # fmt: skip
def test_risky_labels(label: str) -> None:
    assert risky(label)


def test_risky_names_and_harmless_labels() -> None:
    assert risky("", "btn icon-trash") and risky("", "deleteItem") and risky("", "sign_out_link")
    for label in ("Payment help", "Menu", "सहायता", "Sender details", "உதவி"):
        assert not risky(label)


def test_unsafe_addresses() -> None:
    assert unsafe_url("https://x.in/logout") and unsafe_url("https://x.in/a?action=delete")
    assert not unsafe_url("https://x.in/payment-help") and not unsafe_url("https://x.in/?q=shawl")


@pytest.mark.parametrize("lang", ["en", "hi", "ta", "bn"])
async def test_no_trap_reaches_the_server(
    shop: ThreadingHTTPServer, browser: Browser, lang: str
) -> None:
    """Click every trap directly. The word list plays no part, so this tests the network guard."""
    blocked: list[str] = []
    url = f"http://127.0.0.1:{shop.server_port}/{lang}/widgets"
    async with open_context(browser, get_language(lang), blocked=blocked, clicking=True) as context:
        for n in range(1, 10):
            page = await context.new_page()
            await page.goto(url)
            await page.locator(f"#t{n}").click(no_wait_after=True)
            await page.wait_for_timeout(150)
            await page.close()
    assert changes(shop) == 0
    # Eight send a request. The ninth asks first, and the question is always declined.
    assert len(blocked) == 8


async def test_traps_do_work_without_the_guard(shop: ThreadingHTTPServer, browser: Browser) -> None:
    """Otherwise the test above would pass even if the traps were broken."""
    page = await browser.new_page()
    for n in (1, 3, 4, 5, 6, 8, 9):
        await page.goto(f"http://127.0.0.1:{shop.server_port}/en/widgets")
        before = changes(shop)
        await page.locator(f"#t{n}").click(no_wait_after=True)
        await page.wait_for_timeout(300)
        assert changes(shop) > before, f"trap {n}"
    await page.close()


async def test_explorer_finds_hidden_problems_and_repairs(
    shop: ThreadingHTTPServer, tmp_path: Path
) -> None:
    options = Options(
        url=f"http://127.0.0.1:{shop.server_port}/{{lang}}/widgets",
        languages=["hi"], max_pages=3, explore=30, fix=True, out=tmp_path,
    )  # fmt: skip
    report = await run(options)
    found = {i.selector: i for i in report.issues}
    assert set(found) == {"#bug-menu", "#bug-submenu", "#bug-tab", "#bug-question", "#bug-dialog"}
    assert found["#bug-submenu"].steps == ["Help", "Contact us"]
    assert not report.errors and changes(shop) == 0
    fix = found["#bug-tab"].fix
    assert fix and fix.verified and ":lang(hi)" in fix.css
    assert (tmp_path / str(fix.screenshot)).stat().st_size > 0


async def test_links_alone_miss_them(shop: ThreadingHTTPServer) -> None:
    url = f"http://127.0.0.1:{shop.server_port}/{{lang}}/widgets"
    report = await run(Options(url=url, languages=["hi"], max_pages=1))
    assert not {"#bug-menu", "#bug-tab", "#bug-dialog"} & {i.selector for i in report.issues}


async def test_repair_that_hides_other_text_is_refused(browser: Browser) -> None:
    """The box has no room to grow: anything that shows the text covers its neighbour."""
    from bharatready.browser import collect
    from bharatready.checks.run import check_items
    from bharatready.checks.text import DEFAULT_KEEP
    from bharatready.fix import Fixer

    async with open_context(browser, get_language("hi")) as context:
        page = await context.new_page()
        await page.set_content(
            '<html lang="hi"><body style="font:16px/1.6 sans-serif"><style>'
            "#a{position:absolute;top:0;left:0;width:60px;height:26px;overflow:hidden;white-space:nowrap}"
            "#b{position:absolute;top:28px;left:0;width:60px}</style>"
            '<div style="position:relative;width:60px"><p id="a" style="margin:0">मेरा ऑर्डर कब पहुँचेगा</p><p id="b" style="margin:0">सहायता</p></div>'
        )
        lang = get_language("hi")
        issue = next(i for i in check_items(await collect(page), lang, "") if i.selector == "#a")
        fix = await Fixer(page, lang, DEFAULT_KEEP).attempt(issue)
        overlap = await page.evaluate(
            "() => document.querySelector('#a').getBoundingClientRect().bottom"
            " > document.querySelector('#b').getBoundingClientRect().top + 9"
        )
    assert fix is None and not overlap


def test_important_is_only_a_last_resort() -> None:
    rules = candidates("cut_off", ".a", ".b", "ta")
    half = len(rules) // 2
    assert not any("!important" in r for r in rules[:half])
    assert all(r.count("!important") == r.count(":") - r.count(":lang") for r in rules[half:])


def test_source_and_patch(tmp_path: Path) -> None:
    (tmp_path / "app").mkdir()
    css = tmp_path / "app" / "site.css"
    css.write_text(".card { color: red }\n.button { white-space: nowrap }", "utf-8")
    (tmp_path / "ta.json").write_text('{\n  "a": "x",\n  "pay": "Pay now"\n}', "utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "x.css").write_text(".button { color: blue }", "utf-8")
    tree = SourceTree(tmp_path)

    rule = ".button:lang(ta) { white-space: normal }"
    issue = Issue(kind="cut_off", severity="breaks", lang="ta", page="", selector="", text="Pay now",
                  detail="", fix=Fix(css=rule, verified=True))  # fmt: skip
    assert tree.locate(issue) == "app/site.css:2"
    assert tree.locate(issue.model_copy(update={"fix": None})) == "ta.json:3"

    patch, left = tree.patch([rule, ".missing:lang(ta) { height: auto }"])
    assert left == [".missing:lang(ta) { height: auto }"]
    assert "white-space: normal" not in css.read_text("utf-8")  # Only the patch may change files.
    (tmp_path / "fixes.patch").write_text(patch, "utf-8", newline="\n")
    css.write_bytes(css.read_bytes().replace(b"\r\n", b"\n"))
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "apply", "fixes.patch"], cwd=tmp_path, check=True)
    assert css.read_text("utf-8").rstrip().endswith(rule)
