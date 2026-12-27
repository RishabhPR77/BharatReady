"""The MCP server, used by a real MCP client."""

import os
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from bharatready.cli import app
from bharatready.glossary import Glossary
from bharatready.mcp_server import LOCAL, allowed, build, summarize
from bharatready.models import Issue, Report
from demo_shop.server import serve
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from mcp_types import ImageContent, TextContent
from typer.testing import CliRunner

BUG = '?bugs=[{"target":"cart.title","css":"line-height:0.9;overflow:hidden"}]'


@pytest.fixture
def shop() -> Iterator[ThreadingHTTPServer]:
    server = serve()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()


@pytest.fixture
def words(tmp_path: Path) -> Path:
    path = tmp_path / "words.csv"
    path.write_text(
        "term,lang,approved,avoid,notes\ncart,hi,कार्ट,ठेला,\ngift card,hi,गिफ़्ट कार्ड,,\n"
        "card,hi,कार्ड,,\norder,ta,ஆர்டர்,,\n",
        "utf-8",
    )
    return path


def words_of(result: Any) -> str:
    return "\n".join(c.text for c in result.content if isinstance(c, TextContent))


def test_only_named_sites() -> None:
    assert allowed("http://localhost:3000/{lang}/", LOCAL) and allowed("http://[::1]:80/", LOCAL)
    for url in (
        "https://shop.in/", "http://169.254.169.254/latest", "file:///etc/passwd", "localhost:3000",
        "http://localhost.evil.in/", "http://localhost@evil.in/", "http://evil.in#localhost",
        "http://{lang}.localhost/", "http://localhost:99999/", "",
    ):  # fmt: skip
        assert not allowed(url, LOCAL), url
    assert allowed("https://shop.in:8443/", frozenset({"shop.in"}))
    assert allowed("https://shop.in:8443/", frozenset({"shop.in:8443"}))
    assert not allowed("https://shop.in/", frozenset({"shop.in:8443"}))


def test_the_command_refuses_unclear_sites() -> None:
    for site in ("https://shop.in", "*.shop.in", " "):
        assert CliRunner().invoke(app, ["mcp", "--allow-site", site]).exit_code == 2


async def test_glossary(words: Path) -> None:
    async with Client(build(glossary=Glossary.load(words))) as client:

        async def look(text: str, language: str = "hi") -> list[dict[str, Any]]:
            result = await client.call_tool("glossary_lookup", {"text": text, "language": language})
            assert not result.is_error and result.structured_content
            return list(result.structured_content["result"])

        found = await look("Pay with a gift card")
        assert (found[0]["term"], found[0]["approved"]) == ("gift card", ["गिफ़्ट कार्ड"])
        assert [t["term"] for t in found if t["in_text"]] == ["gift card"]
        assert (await look("Your cart"))[0]["avoid"] == ["ठेला"]
        assert await look("Good morning") == []
        assert [t["term"] for t in await look("Track order", "ta")] == ["order"]
        bad = await client.call_tool("glossary_lookup", {"text": "cart", "language": "xx"})
        assert bad.is_error and "xx" in words_of(bad)
    async with Client(build()) as client:
        none = await client.call_tool("glossary_lookup", {"text": "cart", "language": "hi"})
        assert none.is_error and "--glossary" in words_of(none)


async def test_refuses_other_sites_and_unknown_issues() -> None:
    async with Client(build()) as client:
        away = await client.call_tool("check_page", {"url": "https://example.com/{lang}/"})
        assert away.is_error and "--allow-site" in words_of(away)
        many = {"url": "http://localhost/", "languages": ["hi", "ta", "bn", "mr", "te"]}
        assert (await client.call_tool("check_page", many)).is_error
        unknown = {"url": "http://localhost/", "languages": ["../x"]}
        assert (await client.call_tool("check_page", unknown)).is_error
        assert (await client.call_tool("explain_issue", {"issue_id": "nope"})).is_error


@pytest.mark.browser
async def test_a_page_cannot_lead_to_another_site() -> None:
    """Both servers are here, but only the first port was allowed."""
    asked: list[str] = []

    class Other(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            asked.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write("<p>secret {name} पता</p>".encode())

        def log_message(self, *args: object) -> None:
            pass

    other = ThreadingHTTPServer(("127.0.0.1", 0), Other)

    class First(Other):
        def do_GET(self) -> None:
            away = f"http://127.0.0.1:{other.server_port}{self.path}"
            if "script" in self.path:
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(f"<p>Hi</p><script>location='{away}'</script>".encode())
            else:
                self.send_response(302)
                self.send_header("Location", away)
                self.end_headers()

    first = ThreadingHTTPServer(("127.0.0.1", 0), First)
    for server in (first, other):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    home = f"127.0.0.1:{first.server_port}"
    try:
        async with Client(build(sites=frozenset({home}))) as client:
            for way in ("redirect", "script"):
                result = await client.call_tool("check_page", {"url": f"http://{home}/{way}"})
                assert "secret" not in str(result), way
                assert not (result.structured_content or {}).get("issues"), way
            assert not any("script" in path for path in asked)
    finally:
        first.shutdown()
        other.shutdown()


@pytest.mark.browser
async def test_as_an_editor_uses_it(shop: ThreadingHTTPServer) -> None:
    """Starts the real command and talks to it over stdin and stdout."""
    server = StdioServerParameters(
        command=sys.executable,
        args=["-c", "from bharatready.cli import main; main()", "mcp"],
        env=dict(os.environ),
    )
    steps: list[float] = []

    async def progress(done: float, total: float | None, message: str | None) -> None:
        steps.append(done / (total or 1))

    base = f"http://127.0.0.1:{shop.server_port}/{{lang}}/cart"
    async with Client(server, read_timeout_seconds=60) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
        assert set(tools) == {"check_page", "explain_issue", "glossary_lookup"}
        assert "ctx" not in str(tools["check_page"].input_schema)

        clean = await client.call_tool("check_page", {"url": base}, progress_callback=progress)
        assert not clean.is_error and clean.structured_content, words_of(clean)
        assert clean.structured_content["issues"] == []
        assert clean.structured_content["scores"] == {"hi": 100}
        assert clean.structured_content["also_in_english"] == []
        assert steps and steps[-1] == 1

        broken = await client.call_tool("check_page", {"url": base + BUG})
        assert broken.structured_content, words_of(broken)
        issue = broken.structured_content["issues"][0]
        assert issue["problem"] == "Clipped letters" and "line-height" in issue["tested_css_fix"]
        assert Path(broken.structured_content["full_report"]).is_file()

        told = await client.call_tool("explain_issue", {"issue_id": issue["id"]})
        assert "This CSS was tested" in words_of(told) and issue["tested_css_fix"] in words_of(told)
        assert any(isinstance(c, ImageContent) and len(c.data) > 100 for c in told.content)

        gone = await client.call_tool("check_page", {"url": base.replace("cart", "missing")})
        assert gone.structured_content and "not a clean result" in words_of(gone)


def test_thesummarize_counts_in_plain_words() -> None:
    def report(*severities: str) -> Report:
        issues = [
            Issue.model_construct(severity=s, also_in_source=False, kind="cut_off", lang="ta")
            for s in severities
        ]
        return Report.model_construct(issues=issues, pages_checked=3, seconds=2.0)

    assert summarize(report("breaks")).startswith("1 confirmed problem and 0 to review.")
    assert summarize(report("breaks", "warning")).startswith("2 confirmed problems and")
