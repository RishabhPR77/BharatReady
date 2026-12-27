"""The hosted version, against a real Postgres database, a real browser and a fake GitHub."""

import asyncio
import base64
import hashlib
import json
import os
import re
import secrets
import threading
import time
from collections.abc import AsyncIterator, Iterator
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import parse_qs, urlencode, urlsplit
from xml.etree import ElementTree

import asyncpg
import httpx2
import jwt
import pytest
from bharatready import llm as ai
from bharatready.browser import launch
from bharatready.models import Issue, Report
from bharatready_web import db, found, view
from bharatready_web import worker as worker_module
from bharatready_web.app import create_app
from bharatready_web.config import Limits, Settings
from bharatready_web.guard import BROWSER_ARGS, GuardProxy, NotAllowed, public_ip, resolve
from bharatready_web.worker import AiChoice, Worker
from cryptography.hazmat.primitives.asymmetric import rsa
from demo_shop.server import serve
from jinja2 import Environment, PackageLoader, StrictUndefined
from mcp import Client
from mcp.client.oauth import BrowserAuth
from mcp.client.streamable_http import streamable_http_client

SERVER = os.environ.get("TEST_DATABASE_URL", "")
needs_database = pytest.mark.skipif(not SERVER, reason="TEST_DATABASE_URL is not set")
BASE = "http://testserver"
KEY = "made-up-key-for-tests"


# --- Helpers -------------------------------------------------------------------------


@pytest.fixture
async def database() -> AsyncIterator[str]:
    """An empty database for one test."""
    name = f"test_{secrets.token_hex(6)}"
    admin = await asyncpg.connect(SERVER)
    await admin.execute(f"CREATE DATABASE {name}")
    yield f"{SERVER.rsplit('/', 1)[0]}/{name}"
    await admin.execute(f"DROP DATABASE {name} WITH (FORCE)")
    await admin.close()


def background(server: ThreadingHTTPServer) -> ThreadingHTTPServer:
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture
def shop() -> Iterator[ThreadingHTTPServer]:
    server = background(serve())
    yield server
    server.shutdown()


class GitHub(BaseHTTPRequestHandler):
    """Signs people in by the code they bring: code "7" is user 7."""

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def log_message(self, *args: object) -> None:
        pass

    def reply(self, body: object) -> None:
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self) -> None:
        form = parse_qs(self.rfile.read(int(self.headers["content-length"])).decode())
        good = form["client_secret"] == ["app-secret"] and form["code"][0].isdigit()
        self.reply({"access_token": form["code"][0]} if good else {"error": "bad code"})

    def do_GET(self) -> None:
        if self.path.endswith("/jwks"):
            public = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
            return self.reply({"keys": [public | {"kid": "k1", "alg": "RS256", "use": "sig"}]})
        if self.path.startswith("/login/oauth/authorize"):  # The person says yes at once.
            query = parse_qs(urlsplit(self.path).query)
            self.send_response(302)
            self.send_header(
                "location", f"{query['redirect_uri'][0]}?code=7&state={query['state'][0]}"
            )
            self.send_header("content-length", "0")
            self.end_headers()
            return
        number = int(self.headers["authorization"].split()[1])
        self.reply({"id": number, "login": f"user{number}"})


class Google(GitHub):
    """Signs people in as the claims they bring as their code."""

    def do_POST(self) -> None:
        form = parse_qs(self.rfile.read(int(self.headers["content-length"])).decode())
        good = form["client_secret"] == ["google-secret"] and form["code"][0].startswith("{")
        claims = json.loads(form["code"][0]) if good else {}
        token = jwt.encode(
            {
                "iss": "https://accounts.google.com", "aud": "google-app", "sub": "g1",
                "exp": time.time() + 600, "email": "asha@gmail.com", "email_verified": True,
            } | claims,
            "k" * 32,
        )  # fmt: skip
        self.reply({"id_token": token} if good else {"error": "invalid_grant"})


class Brevo(BaseHTTPRequestHandler):
    """Keeps the emails instead of sending them."""

    mails: ClassVar[list[dict[str, Any]]] = []

    def log_message(self, *args: object) -> None:
        pass

    def do_POST(self) -> None:
        mail = json.loads(self.rfile.read(int(self.headers["content-length"])))
        good = self.path == "/v3/smtp/email" and self.headers["api-key"] == "mail-key"
        broken = "broken" in mail["to"][0]["email"]
        if good and not broken:
            self.mails.append(mail)
        raw = b'{"messageId": "1"}' if good and not broken else b'{"code": "unauthorized"}'
        self.send_response(201 if good and not broken else 401)
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


@pytest.fixture
def brevo() -> Iterator[str]:
    Brevo.mails.clear()
    server = background(ThreadingHTTPServer(("127.0.0.1", 0), Brevo))
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def last_code(email: str) -> str:
    mail = next(m for m in reversed(Brevo.mails) if m["to"][0]["email"] == email)
    found = re.search(r"\b\d{6}\b", mail["textContent"])
    assert found and found[0] in mail["subject"]
    return found[0]


@pytest.fixture(scope="module")
def github() -> Iterator[str]:
    server = background(ThreadingHTTPServer(("127.0.0.1", 0), GitHub))
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture(scope="module")
def google() -> Iterator[str]:
    server = background(ThreadingHTTPServer(("127.0.0.1", 0), Google))
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


async def by_google(client: httpx2.AsyncClient, **claims: object) -> httpx2.Response:
    go = urlsplit((await client.get("/login/google?ui=ta")).headers["location"])
    query = parse_qs(go.query)
    assert query["redirect_uri"] == [f"{BASE}/auth/google"]
    return await client.get(
        "/auth/google", params={"code": json.dumps(claims), "state": query["state"][0]}
    )


class Site:
    def __init__(self, app: Any) -> None:
        self.app, self.pool, self.worker = app, app.state.pool, app.state.worker

    async def visitor(self, user: int | None = None) -> httpx2.AsyncClient:
        client = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=self.app), base_url=BASE, headers={"origin": BASE}
        )
        if user:
            go = (await client.get("/login")).headers["location"]
            state = parse_qs(urlsplit(go).query)["state"][0]
            answer = await client.get(f"/auth/callback?code={user}&state={state}")
            assert answer.status_code == 302, answer.text
        return client

    async def finished(self, run_id: str, seconds: float = 90) -> Any:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            run = await self.pool.fetchrow("SELECT * FROM runs WHERE id = $1", run_id)
            if run["status"] in ("done", "failed"):
                return run
            await asyncio.sleep(0.3)
        raise AssertionError(f"still {run['status']}")


@pytest.fixture
def settings(
    database: str, github: str, google: str, brevo: str, shop: ThreadingHTTPServer
) -> Settings:
    return Settings(
        database_url=database, base_url=BASE, github_id="app", github_secret="app-secret",
        github_url=github, github_api=github, github_tokens=github, concurrency=3,
        google_id="google-app", google_secret="google-secret", google_tokens=google,
        brevo_key="mail-key", mail_from="hello@bharatready.example", brevo_url=brevo,
        allow_private=frozenset({f"127.0.0.1:{shop.server_port}"}),
    )  # fmt: skip


@pytest.fixture
async def site(settings: Settings) -> AsyncIterator[Site]:
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        yield Site(app)


def address(shop: ThreadingHTTPServer) -> str:
    return f"http://127.0.0.1:{shop.server_port}/{{lang}}/"


async def add_run(pool: Any, user: int = 7, **values: Any) -> str:
    await pool.execute("INSERT INTO users VALUES ($1, 'x') ON CONFLICT DO NOTHING", user)
    row = {
        "id": secrets.token_hex(6),
        "user_id": user,
        "url": "https://a.in/{lang}/",
        "host": "a.in",
    }
    row |= values
    names = ", ".join(row)
    marks = ", ".join(f"${n}" for n in range(1, len(row) + 1))
    await pool.execute(f"INSERT INTO runs ({names}) VALUES ({marks})", *row.values())
    return str(row["id"])


# --- The network guard ---------------------------------------------------------------


@pytest.mark.parametrize(
    "ip",
    ["127.0.0.1", "10.0.0.5", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0",
     "224.0.0.1", "255.255.255.255", "::1", "::ffff:127.0.0.1", "64:ff9b::7f00:1", "fd00::1"],
)  # fmt: skip
def test_private_addresses_are_refused(ip: str) -> None:
    assert not public_ip(ip)


@pytest.mark.parametrize("host", ["localhost", "127.1", "2130706433", "0x7f000001", "127.0.0.1"])
async def test_other_spellings_of_this_computer_are_refused(host: str) -> None:
    with pytest.raises(NotAllowed):
        await resolve(host, 80)


async def test_a_name_with_one_private_answer_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    async def answers(*args: Any, **more: Any) -> list[Any]:
        return [(2, 1, 6, "", ("8.8.8.8", 443)), (2, 1, 6, "", ("10.0.0.1", 443))]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", answers)
    with pytest.raises(NotAllowed, match="not on the public internet"):
        await resolve("trick.example", 443)
    with pytest.raises(NotAllowed, match="Port 22"):
        await resolve("trick.example", 22)


async def test_the_browser_cannot_reach_this_computer() -> None:
    """The real browser tries every way a page has. The private server must see nothing."""
    hits: list[str] = []

    class Private(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            hits.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"secret")

    private = background(ThreadingHTTPServer(("127.0.0.1", 0), Private))
    port = private.server_port
    page_html = f"""<img src="http://127.0.0.1:{port}/img"><iframe src="http://localhost:{port}/frame"></iframe>
        <link rel="stylesheet" href="http://[::1]:{port}/css"><script src="http://127.0.0.1:{port}/js"></script>
        <script>fetch("http://localhost:{port}/fetch", {{mode: "no-cors"}});
        new WebSocket("ws://127.0.0.1:{port}/ws"); navigator.sendBeacon("http://127.0.0.1:{port}/ping")</script>"""

    class Evil(Private):
        def do_GET(self) -> None:
            self.send_response(302 if self.path == "/go" else 200)
            self.send_header("location", f"http://127.0.0.1:{port}/redirect")
            self.send_header("content-type", "text/html")
            self.end_headers()
            self.wfile.write(page_html.encode())

    evil = background(ThreadingHTTPServer(("127.0.0.1", 0), Evil))
    allowed = frozenset({f"127.0.0.1:{evil.server_port}"})
    async with (
        GuardProxy(5, allowed) as proxy,
        launch(proxy=proxy.url, args=BROWSER_ARGS) as browser,
    ):
        page = await browser.new_page()
        answer = await page.goto(f"http://127.0.0.1:{evil.server_port}/")
        assert answer and answer.status == 200
        await page.wait_for_timeout(800)
        answer = await page.goto(f"http://127.0.0.1:{evil.server_port}/go")
        assert answer and answer.status == 403
    assert hits == []
    assert "127.0.0.1" in proxy.refused and "localhost" in proxy.refused
    private.shutdown()
    evil.shutdown()


async def test_download_limit(shop: ThreadingHTTPServer) -> None:
    async with GuardProxy(1, frozenset({f"127.0.0.1:{shop.server_port}"})) as proxy:
        proxy.left = 1000
        async with httpx2.AsyncClient(proxy=proxy.url, trust_env=False) as client:
            with pytest.raises(httpx2.HTTPError):
                await client.get(f"http://127.0.0.1:{shop.server_port}/en/")
            answer = await client.get(f"http://127.0.0.1:{shop.server_port}/en/")
        assert answer.status_code == 403 and "too much" in answer.text


async def test_the_browser_gets_no_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    from bharatready import browser as module

    seen: dict[str, str] = {}

    class Stop(Exception):
        pass

    class Fake:
        async def __aenter__(self) -> Any:
            async def start(**options: Any) -> None:
                seen.update(options["env"])
                raise Stop

            fake = type("P", (), {})()
            fake.chromium = type("C", (), {"launch": staticmethod(start)})()
            return fake

        async def __aexit__(self, *_: object) -> None:
            pass

    monkeypatch.setattr(module, "async_playwright", Fake)
    for name in ("DATABASE_URL", "BHARATREADY_SECRET", "GITHUB_CLIENT_SECRET", "GEMINI_API_KEY"):
        monkeypatch.setenv(name, "x")
    with pytest.raises(Stop):
        async with launch():
            pass
    assert "PATH" in {name.upper() for name in seen}
    assert not [n for n in seen if "SECRET" in n or "DATABASE" in n or "KEY" in n]


# --- Pages ---------------------------------------------------------------------------


def test_messages_are_translated() -> None:
    others = set(view.UI) - {"en"}
    code = "".join(
        path.read_text("utf-8")
        for folder in (files("bharatready_web"), files("bharatready"))
        for path in Path(str(folder)).glob("*.py")
    )
    table = json.loads(files("bharatready_web").joinpath("messages.json").read_text("utf-8"))
    for english, texts in table.items():
        assert set(texts) == others, english
        # Still written like this somewhere, or the translation would never be used.
        longest = max(re.split(r"\{\d\}", english), key=len).strip()
        assert longest in code, english
        for text in texts.values():
            assert re.findall(r"\{\w+\}", text) == re.findall(r"\{\w+\}", english)
    assert view.message("hi", "You can start 10 checks a day.")[0].count("10") == 1
    assert (
        view.message("ta", "Mistral AI did not accept the key. Check it at https://a.b")[1] == "ta"
    )
    assert view.message("ta", "Something new") == ("Something new", "en")
    assert view.message("en", "Please sign in first.") == ("Please sign in first.", "en")


@needs_database
async def test_visitors_see_messages_in_their_language(site: Site) -> None:
    client = await site.visitor()
    answer = await client.post("/api/runs", json={}, headers={"x-language": "ta"})
    assert answer.status_code == 401 and "உள்நுழையுங்கள்" in answer.json()["error"]
    page = await client.get("/hi/runs")
    assert page.status_code in (302, 401) and ("पहले साइन इन" in page.text or page.is_redirect)
    member = await site.visitor(7)
    run_id = await add_run(site.pool, status="failed", error="It took too long.")
    assert '<p lang="bn">এতে খুব' in (await member.get(f"/bn/runs/{run_id}")).text


@pytest.mark.parametrize("ui", view.UI)
def test_all_languages_have_the_same_texts(ui: str) -> None:
    english, other = view.STRINGS["en"], view.STRINGS[ui]
    assert english.keys() == other.keys()
    for key in english:
        gaps = [sorted(re.findall(r"{\w+}", texts[key])) for texts in (english, other)]
        assert gaps[0] == gaps[1] and other[key].strip(), key
    assert other["headline"].count("*") == 2


def test_scores() -> None:
    def issue(severity: Any, selector: str, **more: Any) -> Issue:
        return Issue(kind="cut_off", severity=severity, lang="hi", page="p", selector=selector,
                     text="t", detail="d", **more)  # fmt: skip

    report = Report(
        url="u", source_lang="en", languages=["hi", "ta"], started_at="", seconds=1,
        pages_checked=1, texts={"hi": 300, "ta": 10},
        issues=[issue("breaks", "a"), issue("warning", "a"), issue("needs_review", "b"),
                issue("breaks", "c", also_in_source=True)],
    )  # fmt: skip
    # One bad text of 300 is 99.67, which must not be shown as 100.
    assert report.scores() == {"hi": 99, "ta": 100}
    assert view.state(report, "hi") == "not_ready" and view.state(report, "ta") == "ready"


@needs_database
async def test_the_tab_shows_the_logo(site: Site) -> None:
    client = await site.visitor()
    old = await client.get("/favicon.ico", follow_redirects=True)
    assert old.status_code == 200 and old.headers["content-type"] == "image/png"
    home = (await client.get("/en/")).text
    icon = await client.get(home.split('rel="icon" href="')[1].split('"')[0])
    assert icon.status_code == 200 and "svg" in icon.headers["content-type"]
    for ui in view.UI:
        name = view.SIGNS.get(ui, "BharatReady")
        assert (await client.get(f"/{ui}/privacy")).text.count(f'height="40">{name}<') == 2


async def test_search_engines_and_assistants_can_read_it(site: Site) -> None:
    client = await site.visitor()
    robots = await client.get("/robots.txt")
    assert robots.headers["content-type"].startswith("text/plain")
    base = re.search(r"Sitemap: (.+)/sitemap.xml", robots.text)
    assert base and "Disallow: /\n" not in robots.text
    sitemap = ElementTree.fromstring((await client.get("/sitemap.xml")).content)
    listed = [str(e.text) for e in sitemap.iter() if e.tag.endswith("}loc")]
    assert len(listed) == len(set(listed)) == 4 * len(view.UI)
    descriptions = set()
    for url in listed:
        answer = await client.get(url.removeprefix(base[1]))
        assert answer.status_code == 200, url
        assert (
            f'<link rel="canonical" href="{url}">' in answer.text and "noindex" not in answer.text
        )
        about = re.search(r'<meta name="description" content="([^"]+)">', answer.text)
        assert about and "{" not in about[1], url
        descriptions.add(about[1])
    # The home page and the privacy page share one text in each language.
    assert len(descriptions) == 3 * len(view.UI)
    for ui in view.UI:
        home = (await client.get(f"/{ui}/")).text
        facts = re.search(r'<script type="application/ld\+json">(.+?)</script>', home, re.S)
        assert facts and json.loads(facts[1])["name"] == "BharatReady"
    # The addresses in the text for assistants exist, and so do the places in the pages.
    text = (await client.get("/llms.txt")).text
    assert text.startswith("# BharatReady\n") and "{base}" not in text and "{languages}" not in text
    for link in re.findall(rf"\]\({re.escape(base[1])}([^)]+)\)", text):
        path, _, place = link.partition("#")
        answer = await client.get(path)
        assert answer.status_code == 200 and (not place or f'id="{place}"' in answer.text), link
    # Google and Bing read these again from time to time.
    proof = await client.get(f"/{found.GOOGLE}")
    assert proof.status_code == 200 and proof.text == f"google-site-verification: {found.GOOGLE}"
    users = ElementTree.fromstring((await client.get("/BingSiteAuth.xml")).content)
    assert users.findtext("user") == found.BING
    # Pages that are not for everybody stay out of search engines.
    assert 'content="noindex"' in (await client.get("/en/sign-in")).text
    assert (await client.get("/runs/none/images/a.png")).headers["x-robots-tag"] == "noindex"


async def test_public_pages_and_protection(site: Site) -> None:
    client = await site.visitor()
    for path in (
        "/en/",
        "/hi/",
        "/en/demo",
        "/hi/demo",
        "/en/guide",
        "/hi/guide",
        "/en/privacy",
        "/hi/privacy",
    ):
        answer = await client.get(path)
        assert answer.status_code == 200, path
        assert "default-src 'none'" in answer.headers["content-security-policy"]
        assert "style=" not in answer.text and "onclick" not in answer.text
    images = re.findall(r"/demo/images/[\w-]+\.png", (await client.get("/en/demo")).text)
    assert images and (await client.get(images[0])).headers["content-type"] == "image/png"
    assert (await client.get("/", headers={"accept-language": "hi-IN"})).headers[
        "location"
    ] == "/hi/"
    assert (await client.get("/health")).json() == {"status": "ok"}
    for path in ("/xx/", "/en/nothing", "/en/runs/a.b", "/demo/images/..%2Fhistory.json"):
        assert (await client.get(path)).status_code == 404, path
    # Signed out: no list, and no changes.
    assert (await client.get("/en/runs")).status_code == 302
    for path in ("/api/runs", "/api/models", "/api/sites", "/api/account/delete"):
        assert (await client.post(path, json={})).status_code == 401, path


@needs_database
async def test_sign_in(site: Site) -> None:
    client = await site.visitor()
    assert (await client.get("/auth/callback?code=7&state=guess")).status_code == 400
    go = (await client.get("/login")).headers["location"]
    state = parse_qs(urlsplit(go).query)["state"][0]
    assert "scope" not in go  # It asks for nothing but the name.
    assert (await client.get(f"/auth/callback?code=bad&state={state}")).status_code == 502
    signed = await site.visitor(7)
    assert (await signed.get("/en/runs")).status_code == 200
    # Another site cannot use the visitor's session.
    answer = await signed.post("/api/account/delete", headers={"origin": "https://evil.in"})
    assert answer.status_code == 403
    assert (await signed.post("/api/account/delete")).status_code == 200
    assert (await signed.get("/en/runs")).status_code == 302


PASSWORD = "नमस्ते Tall mango 7!"
PLACES = ("dashboard", "demo", "runs", "sites", "guide", "privacy")


async def register(client: httpx2.AsyncClient, email: str, password: str = PASSWORD) -> Any:
    return await client.post(
        "/api/register", json={"ui": "en", "email": email, "password": password, "again": password}
    )


@needs_database
async def test_an_account_with_an_email_address(site: Site) -> None:
    client = await site.visitor()
    assert (await client.get("/en/confirm")).headers["location"] == "/en/register"
    assert (await register(client, " Asha@Example.in ")).json() == {"go": "/en/confirm"}
    assert "asha@example.in" in (await client.get("/en/confirm")).text
    # Not an account yet, and neither the password nor the code is stored.
    assert await site.pool.fetchval("SELECT count(*) FROM users") == 0
    code = last_code("asha@example.in")
    stored = str(dict(await site.pool.fetchrow("SELECT * FROM codes")))
    assert PASSWORD not in stored and code not in stored
    # The code is worth nothing in another browser.
    other = await site.visitor()
    assert (await other.post("/api/confirm", json={"ui": "en", "code": code})).status_code == 400
    answer = await client.post("/api/confirm", json={"ui": "hi", "code": f"{code[:3]} {code[3:]}"})
    assert answer.json() == {"go": "/hi/"}
    assert (await client.get("/en/runs")).status_code == 200
    assert (await client.get("/en/sign-in")).headers["location"] == "/en/"
    assert await site.pool.fetchval("SELECT id < 0 FROM users")
    # Once only.
    assert (await client.post("/api/confirm", json={"ui": "en", "code": code})).status_code == 400

    # The second way in.
    async def sign_in(email: str, password: str) -> httpx2.Response:
        fresh = await site.visitor()
        return await fresh.post(
            "/api/sign-in", json={"ui": "en", "email": email, "password": password}
        )

    assert (await sign_in("ASHA@example.in", PASSWORD)).json() == {"go": "/en/"}
    wrong = await sign_in("asha@example.in", "something else")
    unknown = await sign_in("nobody@example.in", "something else")
    assert wrong.status_code == unknown.status_code == 401 and wrong.json() == unknown.json()
    for _ in range(8):
        await sign_in("asha@example.in", "guess")
    assert (await sign_in("asha@example.in", PASSWORD)).status_code == 429


@needs_database
@pytest.mark.parametrize("ui", ["en", "ta"])
async def test_the_emails(site: Site, ui: str) -> None:
    client, text = await site.visitor(), view.translator(ui)
    form = {"ui": ui, "email": f"{ui}@example.in", "password": PASSWORD, "again": PASSWORD}
    assert (await client.post("/api/register", json=form)).status_code == 200
    mail = Brevo.mails[-1]
    assert f'<html lang="{ui}">' in mail["htmlContent"]
    assert text("mail_heading") in mail["htmlContent"]
    code = last_code(f"{ui}@example.in")
    assert f">{code}</td>" in mail["htmlContent"]
    await client.post("/api/confirm", json={"ui": ui, "code": code})
    # The link to change the password.
    answer = (await client.post("/api/password-link", json={"ui": ui})).json()
    assert f"{ui}@example.in" in answer["text"]
    mail = Brevo.mails[-1]
    assert mail["subject"] == text("mail_change_subject")
    assert f"/{ui}/change#" in mail["textContent"] and f"/{ui}/change#" in mail["htmlContent"]


@needs_database
async def test_continue_with_google(site: Site) -> None:
    async def who(client: httpx2.AsyncClient) -> int:
        row = await site.pool.fetchrow("SELECT * FROM users WHERE google IS NOT NULL")
        assert row["email"] in (await client.get("/en/account")).text
        return int(row["id"])

    first, again = await site.visitor(), await site.visitor()
    assert "/login/google?ui=en" in (await first.get("/en/sign-in")).text
    assert "/login/google?ui=en" in (await first.get("/en/register")).text
    assert (await by_google(first)).headers["location"] == "/ta/"
    number = await who(first)
    assert number < 0
    # The same person, also after changing the address at Google.
    assert (await by_google(again, email="new@gmail.com")).status_code == 302
    assert (
        await who(again) == number and await site.pool.fetchval("SELECT count(*) FROM users") == 1
    )
    # They can also choose a password.
    assert "/api/password-link" in (await first.get("/en/account")).text


@needs_database
async def test_google_and_an_account_with_the_same_email(site: Site) -> None:
    for email in ("ravi@gmail.com", "ravi@example.in"):
        client = await site.visitor()
        await register(client, email)
        await client.post("/api/confirm", json={"ui": "en", "code": last_code(email)})
    # Google runs Gmail, so this is the same person, and there is no second account.
    client = await site.visitor()
    assert (await by_google(client, sub="g2", email="Ravi@Gmail.com")).headers["location"] == "/ta/"
    assert "ravi@gmail.com" in (await client.get("/en/account")).text
    # Another address could have a new owner. So the password decides.
    client = await site.visitor()
    answer = await by_google(client, sub="g3", email="ravi@example.in")
    assert answer.headers["location"] == "/ta/sign-in"
    assert 'value="ravi@example.in"' in (await client.get("/ta/sign-in")).text
    # Somebody else cannot take over an account that already belongs to a Google account.
    client = await site.visitor()
    answer = await by_google(client, sub="g4", email="ravi@gmail.com")
    assert answer.headers["location"] == "/ta/sign-in"
    assert await site.pool.fetchval("SELECT count(*) FROM users") == 2


@needs_database
async def test_google_sign_ins_that_must_fail(site: Site) -> None:
    client = await site.visitor()
    for wrong in (
        {"email_verified": False}, {"aud": "another-app"}, {"iss": "https://evil.example"},
        {"exp": 1}, {"email": "no address"},
    ):  # fmt: skip
        answer = await by_google(client, **wrong)
        assert answer.status_code == 502, wrong
        assert view.message("ta", "Google did not confirm the sign-in.")[0] in answer.text
    assert (await client.get("/auth/google?code=x&state=guess")).status_code == 400
    # Whoever presses Cancel comes back to the sign-in page.
    for login, back in (("/login/google", "/auth/google"), ("/login", "/auth/callback")):
        go = (await client.get(login)).headers["location"]
        state = parse_qs(urlsplit(go).query)["state"][0]
        answer = await client.get(f"{back}?error=access_denied&state={state}")
        assert answer.headers["location"] == "/en/sign-in"
    assert await site.pool.fetchval("SELECT count(*) FROM users") == 0


@needs_database
async def test_people_are_sent_to_the_page_they_need(site: Site) -> None:
    first = await site.visitor()
    await register(first, "ravi@example.in")
    await first.post("/api/confirm", json={"ui": "en", "code": last_code("ravi@example.in")})
    # Registered already: to the sign-in page, with the address filled in and no email.
    other, sent = await site.visitor(), len(Brevo.mails)
    assert (await register(other, "Ravi@example.in")).json() == {"go": "/en/sign-in"}
    page = (await other.get("/en/sign-in")).text
    assert "already has an account" in page and 'value="ravi@example.in"' in page
    assert "already has an account" not in (await other.get("/en/sign-in")).text  # Only once.
    # No account yet: to the page that creates one.
    answer = await other.post("/api/forgot", json={"ui": "hi", "email": "nobody@example.in"})
    assert answer.json() == {"go": "/hi/register"}
    page = (await other.get("/hi/register")).text
    assert view.STRINGS["hi"]["no_account"] in page and 'value="nobody@example.in"' in page
    assert len(Brevo.mails) == sent
    # Trying many addresses does not work.
    for _ in range(4):
        last = await register(other, "ravi@example.in")
    assert last.status_code == 429


@needs_database
async def test_changing_the_password_with_a_link(site: Site) -> None:
    owner, phone = await site.visitor(), await site.visitor()
    await register(owner, "tara@example.in")
    await owner.post("/api/confirm", json={"ui": "en", "code": last_code("tara@example.in")})
    account = (await owner.get("/en/account")).text
    assert "tara@example.in" in account and "/api/password-link" in account

    async def link() -> str:
        assert (await owner.post("/api/password-link", json={"ui": "en"})).status_code == 200
        return re.search(r"/en/change#([\w-]+)", Brevo.mails[-1]["textContent"])[1]  # type: ignore[index]

    async def change(key: str, password: str, again: str | None = None) -> httpx2.Response:
        return await phone.post(
            "/api/change",
            json={"ui": "en", "key": key, "password": password, "again": again or password},
        )

    old, key = await link(), await link()
    assert key not in str([dict(r) for r in await site.pool.fetch("SELECT * FROM codes")])
    assert (await phone.get("/en/change")).status_code == 200
    # Mistakes do not use the link up.
    assert "capital" in (await change(key, "all small letters 1!")).json()["error"]
    assert "not the same" in (await change(key, "Quite new 1!", "Quite new 2!")).json()["error"]
    assert "no longer" in (await change("guess", "Quite new 1!")).json()["error"]
    assert (await change(key, "Quite new 1!")).json() == {"go": "/en/account"}
    # Signed in here, signed out everywhere else, and no link works again.
    assert (await phone.get("/en/account")).status_code == 200
    assert (await owner.get("/en/account")).status_code == 302
    for used in (key, old):
        assert "no longer" in (await change(used, "Another one 1!")).json()["error"]
    # Too late.
    owner = phone
    late = await link()
    await site.pool.execute("UPDATE codes SET expires_at = now() - interval '1 minute'")
    assert (await change(late, "Another one 1!")).status_code == 400
    # GitHub keeps the password of its own people, and strangers cannot ask for a link.
    member = await site.visitor(7)
    assert "/api/password-link" not in (await member.get("/en/account")).text
    assert (await member.post("/api/password-link", json={"ui": "en"})).status_code == 404
    stranger = await site.visitor()
    assert (await stranger.post("/api/password-link", json={"ui": "en"})).status_code == 401


@needs_database
async def test_codes_cannot_be_guessed(site: Site) -> None:
    client = await site.visitor()
    await register(client, "meera@example.in")
    code = last_code("meera@example.in")
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(5):
        answer = await client.post("/api/confirm", json={"ui": "en", "code": wrong})
        assert answer.json() == {"error": "This code is not right."}
    assert (await client.post("/api/confirm", json={"ui": "en", "code": code})).status_code == 400
    # A new one works, the old one does not come back, and too many emails are refused.
    assert (await client.post("/api/code-again", json={"ui": "en"})).status_code == 200
    await site.pool.execute("UPDATE codes SET expires_at = now() - interval '1 minute'")
    late = last_code("meera@example.in")
    assert (await client.post("/api/confirm", json={"ui": "en", "code": late})).status_code == 400
    for _ in range(2):
        assert (await register(client, "meera@example.in")).status_code == 200
    assert (await register(client, "meera@example.in")).status_code == 429


@needs_database
async def test_a_new_password_ends_old_sign_ins(site: Site) -> None:
    owner = await site.visitor()
    await register(owner, "devi@example.in")
    await owner.post("/api/confirm", json={"ui": "en", "code": last_code("devi@example.in")})
    assert (await owner.get("/en/runs")).status_code == 200
    client = await site.visitor()
    await client.post("/api/forgot", json={"ui": "en", "email": "devi@example.in"})
    await asyncio.sleep(0.5)
    fields = {"ui": "en", "code": last_code("devi@example.in"), "password": "A brand new 1!"}
    answer = await client.post("/api/reset", json=fields | {"again": "A brand new 1"})
    assert answer.json() == {"error": "The two passwords are not the same."}
    assert (
        await client.post("/api/reset", json=fields | {"again": fields["password"]})
    ).json() == {"go": "/en/"}
    assert (await client.get("/en/runs")).status_code == 200
    assert (await owner.get("/en/runs")).status_code == 302
    fresh = await site.visitor()
    old = {"ui": "en", "email": "devi@example.in", "password": PASSWORD}
    assert (await fresh.post("/api/sign-in", json=old)).status_code == 401


@needs_database
async def test_registering_with_mistakes(site: Site) -> None:
    client = await site.visitor()
    for email in ("asha", "a@b", "a@b.in\nBcc: x@y.in", "<b>@example.in"):
        assert (await register(client, email)).json() == {
            "error": "Please check the email address."
        }
    assert "10 to 128" in (await register(client, "a@example.in", "short")).json()["error"]
    for missing in ("tall mango 7!", "TALL MANGO 7!", "Tall mango !!", "Tall mango 77"):
        assert "capital" in (await register(client, "a@example.in", missing)).json()["error"]
    same = await register(client, "asha1@example.in", "Asha1@Example.in")
    assert "guess" in same.json()["error"]
    answer = await register(client, "broken@example.in")
    assert answer.status_code == 502 and "could not be sent" in answer.json()["error"]
    foreign = await client.post("/api/sign-in", json={}, headers={"origin": "https://evil.in"})
    assert foreign.status_code == 403


@needs_database
async def test_without_email_only_github_is_offered(settings: Settings) -> None:
    app = create_app(replace(settings, brevo_key=""))
    async with app.router.lifespan_context(app):
        client = await Site(app).visitor()
        page = (await client.get("/en/sign-in")).text
        assert "Sign in with GitHub" in page and "Password" not in page
        assert (await client.get("/en/register")).status_code == 302
        assert (await register(client, "a@example.in")).status_code == 404


@needs_database
async def test_the_dashboard(site: Site) -> None:
    owner = await site.visitor(7)
    assert (await (await site.visitor()).get("/en/dashboard")).headers["location"] == "/en/"
    assert (await owner.get("/en/")).headers["location"] == "/en/dashboard"
    new = (await owner.get("/en/dashboard")).text
    assert "Your first report in three steps" in new and "Fix these first" not in new
    assert 'id="new-run"' in new

    _, report = view.demo()
    await add_run(site.pool, url="https://new.in/{lang}/", host="new.in")
    first = (await owner.get("/en/dashboard")).text
    assert "Fix these first" not in first and "Nothing to fix" not in first
    done = await add_run(
        site.pool, status="done", report=report.model_dump(mode="json"), scores=report.scores(),
        settings={"languages": ["hi", "ta"]},
    )  # fmt: skip
    await add_run(site.pool, 8, url="https://secret.in/{lang}/", host="secret.in")
    # A newer check that is not finished does not hide the last result.
    waiting = await add_run(site.pool)
    text = (await owner.get("/en/dashboard")).text
    assert "Your first report" not in text and "secret.in" not in text
    assert text.count(f"/en/runs/{done}#") == 4 and waiting in text
    assert 'data-languages="hi ta"' in text
    # Serious problems come first, and what English also has is not listed.
    order = [f.severity for f in view.fix_first([("r", "s", report)], 99)]
    assert order == sorted(order, key=["breaks", "warning", "needs_review"].index)
    for issue in report.issues:
        issue.also_in_source = True
    assert view.fix_first([("r", "s", report)]) == []


@needs_database
async def test_people_see_only_their_own_runs(site: Site) -> None:
    run_id = await add_run(site.pool, 7, status="failed", error="<script>alert(1)</script>")
    await site.pool.execute("INSERT INTO images VALUES ($1, 'a.png', 'x')", run_id)
    owner, other = await site.visitor(7), await site.visitor(8)
    page = await owner.get(f"/en/runs/{run_id}")
    assert page.status_code == 200 and "<script>alert" not in page.text
    paths = [f"/en/runs/{run_id}", f"/api/runs/{run_id}", f"/runs/{run_id}/images/a.png"]
    for path in paths:
        assert (await other.get(path)).status_code == 404
    # Signed out: the way leads through sign-in to the report. A made-up address gets the same
    # answer, and pictures and data stay closed.
    visitor = await site.visitor()
    for path in ("/en/runs/none", paths[0]):
        answer = await visitor.get(path)
        assert (answer.status_code, answer.headers["location"]) == (302, "/en/sign-in"), path
    for path in paths[1:]:
        assert (await visitor.get(path)).status_code == 404
    state = parse_qs(urlsplit((await visitor.get("/login")).headers["location"]).query)["state"][0]
    await visitor.get(f"/auth/callback?code=7&state={state}")
    assert (await visitor.get("/en/")).headers["location"] == paths[0]
    assert (await visitor.get("/en/")).headers["location"] == "/en/dashboard"  # Only once.
    for action, body in (("share", {"public": True}), ("delete", {})):
        assert (await other.post(f"/api/runs/{run_id}/{action}", json=body)).status_code == 404
    assert (await owner.post(f"/api/runs/{run_id}/share", json={"public": True})).status_code == 200
    stranger = await site.visitor()
    for path in paths:
        assert (await stranger.get(path)).status_code == 200
    assert (await owner.post(f"/api/runs/{run_id}/delete")).status_code == 200
    assert await site.pool.fetchval("SELECT count(*) FROM images") == 0


# --- Checks --------------------------------------------------------------------------


@needs_database
async def test_a_whole_check(site: Site, shop: ThreadingHTTPServer) -> None:
    client = await site.visitor(7)
    bugs = '[{"target":"cart.title","css":"line-height:0.9;overflow:hidden"}]'
    url = f"http://127.0.0.1:{shop.server_port}/{{lang}}/cart?bugs={bugs}"
    answer = await client.post("/api/runs", json={"url": url, "languages": ["hi"]})
    assert answer.status_code == 200, answer.text
    run_id = answer.json()["id"]
    assert (await client.get(f"/en/runs/{run_id}")).status_code == 200
    run = await site.finished(run_id)
    assert run["status"] == "done", run["error"]
    assert run["progress"] is None and run["scores"]["hi"] < 100
    for ui in ("en", "hi"):
        page = (await client.get(f"/{ui}/runs/{run_id}")).text
        assert 'class="compare"' in page
        image = re.search(rf"/runs/{run_id}/images/[\w-]+\.png", page)
        assert image and (await client.get(image[0])).content.startswith(b"\x89PNG")
    assert run_id in (await client.get("/en/runs")).text


@needs_database
async def test_what_may_be_checked(site: Site, shop: ThreadingHTTPServer) -> None:
    client = await site.visitor(7)

    async def refused(url: str, languages: list[str] | None = None) -> str:
        answer = await client.post("/api/runs", json={"url": url, "languages": languages or ["hi"]})
        assert answer.status_code in (400, 422, 429), (url, answer.text)
        return str(answer.json()["error"])

    for url in ("file:///etc/passwd", "ftp://a.in/", "https://", "https://me:pw@a.in/", "nonsense",
                "http://[::1/"):  # fmt: skip
        assert "full address" in await refused(url)
    assert "public internet" in await refused("http://127.0.0.1/{lang}/")
    assert "public internet" in await refused("http://169.254.169.254/latest/")
    assert "Port" in await refused("http://a.in:22/")
    assert "at most 3" in await refused(address(shop), ["hi", "ta", "bn", "te"])
    assert "from the list" in await refused(address(shop), ["xx"])
    for _ in range(Limits().host_per_day):
        await add_run(site.pool, 8, host="127.0.0.1", status="failed")
    assert "often today" in await refused(address(shop))
    for _ in range(Limits().runs_per_day):
        await add_run(site.pool, 7, status="failed")
    assert "checks a day" in await refused(address(shop))


def token_of(answer: httpx2.Response) -> str:
    assert answer.status_code == 200, answer.text
    token = str(answer.json()["token"])
    assert f"{BASE}/mcp" in answer.json()["command"] and token in answer.json()["command"]
    return token


async def ask(client: httpx2.AsyncClient, token: str, tool: str, **given: object) -> dict[str, Any]:
    """What an assistant gets from one tool."""
    answer = await client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
              "params": {"name": tool, "arguments": given}},
        headers={"authorization": f"Bearer {token}", "accept": "application/json, text/event-stream"},
    )  # fmt: skip
    assert answer.status_code == 200, answer.text
    return dict(answer.json()["result"])


@pytest.mark.parametrize("on_demand", [False, True])
@needs_database
async def test_an_assistant_over_the_internet(
    settings: Settings, shop: ThreadingHTTPServer, on_demand: bool
) -> None:
    app = create_app(replace(settings, on_demand=on_demand))
    async with app.router.lifespan_context(app):
        site = Site(app)
        me = await site.visitor(7)
        name = f"127.0.0.1:{shop.server_port}"
        token = token_of(await me.post("/api/tokens", json={"host": f"http://{name}/"}))
        assert token not in str(await site.pool.fetch("SELECT * FROM tokens"))
        assert "Not used yet" in (await me.get("/en/account")).text

        # The library that assistants use themselves. It has no cookie.
        outside = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), timeout=90,
            headers={"authorization": f"Bearer {token}"},
        )  # fmt: skip
        bugs = '[{"target":"cart.title","css":"line-height:0.9;overflow:hidden"}]'
        async with Client(streamable_http_client(f"{BASE}/mcp", http_client=outside)) as assistant:
            tools = {t.name for t in (await assistant.list_tools()).tools}
            assert tools == {"check_page", "get_check", "explain_issue"}
            result = await assistant.call_tool(
                "check_page", {"url": f"http://{name}/{{lang}}/cart?bugs={bugs}"}
            )
            found: Any = result.structured_content
            assert not result.is_error and found["status"] == "done", result
            assert found["scores"]["hi"] < 100 and found["issues"][0]["tested_css_fix"]
            given = {"check_id": found["check_id"], "issue_id": found["issues"][0]["id"]}
            told = (await assistant.call_tool("explain_issue", given)).content
            assert "repairs it" in told[0].text and told[1].type == "image"
            assert found["also_in_english"] == []
            # A mistake that the English page has too is listed, but does not lower the score.
            await site.pool.execute(
                """UPDATE runs SET report = jsonb_set(report, '{issues,0,also_in_source}', 'true')
                   WHERE id = $1""",
                found["check_id"],
            )
            again: Any = (
                await assistant.call_tool("get_check", {"check_id": found["check_id"]})
            ).structured_content
            assert [i["id"] for i in again["also_in_english"]] == [given["issue_id"]]
            assert given["issue_id"] not in [i["id"] for i in again["issues"]]
        assert "Last used" in (await me.get("/en/account")).text
        assert found["check_id"] in (await me.get("/en/runs")).text


@needs_database
async def test_what_a_token_cannot_do(site: Site, shop: ThreadingHTTPServer) -> None:
    me, other = await site.visitor(7), await site.visitor(8)
    out = httpx2.AsyncClient(transport=httpx2.ASGITransport(app=site.app), base_url=BASE)
    name = f"127.0.0.1:{shop.server_port}"
    token = token_of(await me.post("/api/tokens", json={"host": f"http://{name}"}))
    theirs = token_of(await other.post("/api/tokens", json={"host": f"http://{name}"}))

    async def refused(tool: str, given: dict[str, object], by: str = token) -> str:
        result = await ask(out, by, tool, **given)
        assert result["isError"], result
        return str(result["content"][0]["text"])

    # Another website, also when the address only looks like the right one.
    for url in ("https://evil.in/?secret=1", "http://127.0.0.1.evil.in/", "http://a.in#127.0.0.1"):
        assert "only for 127.0.0.1" in await refused("check_page", {"url": url})
    assert "full address" in await refused("check_page", {"url": "http://127.0.0.1@evil.in/"})
    assert "from the list" in await refused(
        "check_page", {"url": address(shop), "languages": ["xx"]}
    )
    # Checks of other people, and of the same person's other websites.
    mine = await add_run(site.pool, 7, host="127.0.0.1", status="failed", error="It took too long.")
    secret = await add_run(site.pool, 7, host="secret.in", status="done")
    assert "took too long" in await refused("get_check", {"check_id": mine})
    assert "no check" in await refused("get_check", {"check_id": mine}, theirs)
    assert "no check" in await refused("get_check", {"check_id": secret})
    assert "no check" in await refused("explain_issue", {"check_id": secret, "issue_id": "x"})
    # The same daily limit as on the website.
    for _ in range(Limits().runs_per_day):
        await add_run(site.pool, 7, status="failed")
    assert "checks a day" in await refused("check_page", {"url": address(shop)})

    # No token, a wrong one, a sign-in instead of a token, and a page of another website.
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    for client, headers, status in (
        (out, {}, 401),
        (out, {"authorization": "Bearer br_" + "x" * 43}, 401),
        (me, {}, 401),
        (out, {"authorization": f"Bearer {token}", "origin": "https://evil.in"}, 403),
    ):
        assert (await client.post("/mcp", json=body, headers=headers)).status_code == status

    # Only its owner can delete it, and then it is over at once.
    row = await site.pool.fetchval("SELECT id FROM tokens WHERE user_id = 7")
    head = {"authorization": f"Bearer {token}"}
    await other.post(f"/api/tokens/{row}/delete")
    assert (await out.post("/mcp", json=body, headers=head)).status_code != 401
    await me.post(f"/api/tokens/{row}/delete")
    assert (await out.post("/mcp", json=body, headers=head)).status_code == 401


@needs_database
async def test_making_tokens(site: Site) -> None:
    assert (
        await (await site.visitor()).post("/api/tokens", json={"host": "a.in"})
    ).status_code == 401
    me = await site.visitor(7)
    for host in ("127.0.0.1", "169.254.169.254", "", "a b", "file:///etc"):
        assert (await me.post("/api/tokens", json={"host": host})).status_code == 400, host
    await site.pool.executemany(
        "INSERT INTO tokens (id, user_id, hash, host) VALUES ($1, 7, $1, 'a.in')",
        [(str(n),) for n in range(10)],
    )
    allowed = next(iter(site.app.state.worker.settings.allow_private))
    answer = await me.post("/api/tokens", json={"host": f"http://{allowed}"})
    assert answer.status_code == 400 and "10 tokens" in answer.json()["error"]
    # Forgotten tokens end by themselves.
    await site.pool.execute("UPDATE tokens SET created_at = now() - interval '91 days'")
    await db.clean_up(site.pool, 30)
    assert not await site.pool.fetchval("SELECT count(*) FROM tokens")


# --- Connecting an assistant with one click ------------------------------------------

PROOF = "p" * 43
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(PROOF.encode()).digest()).decode().rstrip("=")
CLAUDE = "https://claude.ai/api/mcp/auth_callback"


async def introduce(client: httpx2.AsyncClient, *addresses: str, name: str = "Claude") -> str:
    given = {"client_name": name, "redirect_uris": addresses, "scope": "x", "new": 1}
    answer = await client.post("/oauth/register", json=given, headers={"origin": "https://x.in"})
    assert answer.status_code == 201, answer.text
    assert answer.json()["token_endpoint_auth_method"] == "none"
    return str(answer.json()["client_id"])


def wish(client_id: str, **changes: str | None) -> str:
    given = {
        "response_type": "code", "client_id": client_id, "redirect_uri": CLAUDE, "state": "s&1",
        "code_challenge": CHALLENGE, "code_challenge_method": "S256", "resource": f"{BASE}/mcp",
    } | changes  # fmt: skip
    return urlencode({k: v for k, v in given.items() if v is not None})


async def allowed(me: httpx2.AsyncClient, site: Site, query: str) -> dict[str, str]:
    """What the assistant gets back after the user has pressed Allow."""
    host = next(iter(site.app.state.worker.settings.allow_private))
    given = {"ui": "en", "host": f"http://{host}", "request": query}
    answer = await me.post("/api/connect", json=given)
    assert answer.status_code == 200, answer.text
    return {k: v[0] for k, v in parse_qs(urlsplit(answer.json()["go"]).query).items()}


async def exchange(client: httpx2.AsyncClient, **form: str) -> tuple[int, dict[str, Any]]:
    answer = await client.post("/oauth/token", data=form)
    assert answer.headers["cache-control"] == "private, no-store"
    return answer.status_code, answer.json()


async def works(client: httpx2.AsyncClient, token: str) -> bool:
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    answer = await client.post("/mcp", json=body, headers={"authorization": f"Bearer {token}"})
    return answer.status_code != 401


@needs_database
async def test_connecting_with_one_click(site: Site) -> None:
    out = httpx2.AsyncClient(transport=httpx2.ASGITransport(app=site.app), base_url=BASE)
    # The refusal leads to the documents, and those lead to everything else.
    first = await out.post("/mcp", json={})
    found = re.search(r'resource_metadata="([^"]+)"', first.headers["www-authenticate"])
    assert first.status_code == 401 and found
    about = (await out.get(found[1])).json()
    assert about["resource"] == f"{BASE}/mcp" and about["authorization_servers"] == [BASE]
    server = (await out.get("/.well-known/oauth-authorization-server")).json()
    assert server["issuer"] == BASE and server["code_challenge_methods_supported"] == ["S256"]

    client = await introduce(out, CLAUDE)
    query = wish(client)
    # A visitor who is not signed in comes back here afterwards.
    visitor = await site.visitor()
    go = await visitor.get(f"/oauth/authorize?{query}", headers={"accept-language": "hi-IN,en"})
    assert go.headers["location"] == "/hi/sign-in"
    assert "पहले साइन इन करें" in (await visitor.get("/hi/sign-in")).text
    state = parse_qs(urlsplit((await visitor.get("/login")).headers["location"]).query)["state"][0]
    await visitor.get(f"/auth/callback?code=7&state={state}")
    assert (await visitor.get("/hi/")).headers["location"] == "/hi/connect"
    text = (await visitor.get("/en/connect")).text
    assert ">claude.ai<" in text and "started this yourself" in text
    assert "error=access_denied&amp;state=s%261&amp;iss=http" in text

    back = await allowed(visitor, site, query)
    assert back["state"] == "s&1" and back["iss"] == BASE
    assert (await visitor.get("/hi/")).headers["location"] == "/hi/dashboard"
    assert "Not used yet" not in (await visitor.get("/en/account")).text  # It has no token yet.
    form = {"client_id": client, "resource": f"{BASE}/mcp"}
    code = {"grant_type": "authorization_code", "code": back["code"], "redirect_uri": CLAUDE}
    status, made = await exchange(out, **form, **code, code_verifier=PROOF)
    assert status == 200 and made["token_type"] == "Bearer" and made["expires_in"] == 3600
    assert await works(out, made["access_token"])
    kept = str(await site.pool.fetch("SELECT * FROM tokens"))
    for secret in (made["access_token"], made["refresh_token"], back["code"]):
        assert secret not in kept
    assert "Claude" in (await visitor.get("/en/account")).text

    # After an hour the token ends. The assistant renews it by itself.
    await site.pool.execute("UPDATE tokens SET ends_at = now()")
    assert not await works(out, made["access_token"])
    renewing = form | {"grant_type": "refresh_token"}
    status, new = await exchange(out, **renewing, refresh_token=made["refresh_token"])
    assert status == 200 and await works(out, new["access_token"])
    # Two parts of the assistant may renew at once. Later, the old secret must be a stolen one.
    assert (await exchange(out, **renewing, refresh_token=made["refresh_token"]))[0] == 400
    assert await works(out, new["access_token"])
    await site.pool.execute("UPDATE tokens SET renewed_at = now() - interval '2 minutes'")
    status, told = await exchange(out, **renewing, refresh_token=made["refresh_token"])
    assert (status, told["error"]) == (400, "invalid_grant")
    assert not await works(out, new["access_token"])


@needs_database
async def test_attacks_on_connecting(site: Site) -> None:
    out = httpx2.AsyncClient(transport=httpx2.ASGITransport(app=site.app), base_url=BASE)
    me = await site.visitor(7)
    for bad in (
        "http://evil.in/", "javascript:alert(1)", "javascript://claude.ai/%0aalert(1)",
        "data:text/html,x", "https://claude.ai@evil.in/", "https://claude.ai\\@evil.in/",
        "https://a.in/#x", "https:///x", "https://a.in:99999/", "https://a.in/\nx", "https://ａ.in/",
        "http://localhost.evil.in/", "", "x" * 400,
    ):  # fmt: skip
        answer = await out.post("/oauth/register", json={"redirect_uris": [CLAUDE, bad]})
        assert answer.status_code == 400, bad
        assert answer.json()["error"] == "invalid_redirect_uri"
    for data in ("", "[]", "{}", '"x"', "[" * 9000, '{"redirect_uris": "https://a.in/"}',
                 '{"redirect_uris": ["https://a.in/"], "client_name": 5}'):  # fmt: skip
        assert (await out.post("/oauth/register", content=data)).status_code == 400, data[:40]
    assert (await out.post("/oauth/register", content="x" * 30_000)).status_code == 413

    client = await introduce(out, CLAUDE)
    # Without a proven address nobody is sent anywhere.
    for query in (
        "", wish("made-up"), wish(client[:-2] + "xx"), wish(client, redirect_uri="https://evil.in/"),
        wish(client, redirect_uri=f"{CLAUDE}/x"), wish(client, redirect_uri=f"{CLAUDE}?x=1"),
        wish(client) + "&redirect_uri=https://evil.in/", wish(client, state="x" * 2200),
    ):  # fmt: skip
        answer = await me.get(f"/oauth/authorize?{query}")
        assert answer.status_code == 400 and "location" not in answer.headers, query
        given = {"ui": "en", "host": "a.in", "request": query}
        assert (await me.post("/api/connect", json=given)).status_code in (400, 422)
    for changes, error in (
        ({"code_challenge": None}, "invalid_request"),
        ({"code_challenge_method": "plain"}, "invalid_request"),
        ({"response_type": "token"}, "unsupported_response_type"),
        ({"resource": "https://other.in/mcp"}, "invalid_target"),
    ):
        answer = await me.get(f"/oauth/authorize?{wish(client, **changes)}")
        assert answer.headers["location"].startswith(f"{CLAUDE}?error={error}&state=s%261")
        given = {"ui": "en", "host": "a.in", "request": wish(client, **changes)}
        assert (await me.post("/api/connect", json=given)).status_code == 400

    # The name is only a claim, and it cannot bring its own HTML.
    loud = await introduce(out, "http://localhost/callback", name="<b>Claude</b>\n" + "y" * 99)
    local = wish(loud, redirect_uri="http://localhost:3118/callback")
    assert (await me.get(f"/oauth/authorize?{local}")).status_code == 302
    text = (await me.get("/en/connect")).text
    assert "&lt;b&gt;Claude" in text and "<b>Claude" not in text and "own computer" in text
    for other in ("http://127.0.0.1:3118/callback", "http://localhost:3118/x"):
        wrong = wish(loud, redirect_uri=other)
        assert (await me.get(f"/oauth/authorize?{wrong}")).status_code == 400
    # Only the signed-in user, on this website, can allow it.
    query = wish(client)
    given = {"ui": "en", "host": "a.in", "request": query}
    assert (await (await site.visitor()).post("/api/connect", json=given)).status_code == 401
    evil = {"origin": "https://evil.in"}
    assert (await me.post("/api/connect", json=given, headers=evil)).status_code == 403
    inside = given | {"host": "169.254.169.254"}
    assert (await me.post("/api/connect", json=inside)).status_code == 400
    assert not await site.pool.fetchval("SELECT count(*) FROM tokens")

    # A code works once, for the assistant that asked, with its secret, and for five minutes.
    other = await introduce(out, CLAUDE, name="Other")
    right = {
        "grant_type": "authorization_code", "client_id": client, "code_verifier": PROOF,
        "redirect_uri": CLAUDE,
    }  # fmt: skip
    for changes in (
        {"code_verifier": "q" * 43}, {"code_verifier": ""}, {"client_id": other},
        {"redirect_uri": "https://evil.in/"},
    ):  # fmt: skip
        code = (await allowed(me, site, query))["code"]
        status, told = await exchange(out, **right | {"code": code} | changes)
        assert (status, told["error"]) == (400, "invalid_grant"), changes
        # Whoever got it wrong also ended it.
        assert (await exchange(out, **right, code=code))[0] == 400
    late = (await allowed(me, site, query))["code"]
    await site.pool.execute("UPDATE tokens SET created_at = now() - interval '6 minutes'")
    assert (await exchange(out, **right, code=late))[0] == 400
    code = (await allowed(me, site, query))["code"]
    status, made = await exchange(out, **right, code=code)
    assert status == 200
    renewing = {"grant_type": "refresh_token", "refresh_token": made["refresh_token"]}
    assert (await exchange(out, **renewing, client_id=other))[0] == 400
    assert (await exchange(out, **renewing, client_id=client, resource="https://b.in"))[0] == 400
    # The two kinds of token cannot be swapped.
    assert not await works(out, made["refresh_token"])
    swapped = renewing | {"refresh_token": made["access_token"]}
    assert (await exchange(out, **swapped, client_id=client))[0] == 400
    assert await works(out, made["access_token"])
    # A code that comes a second time was copied, so the connection ends.
    assert (await exchange(out, **right, code=code))[0] == 400
    assert not await works(out, made["access_token"])
    for content in (b"grant_type=x", b"", b"\xff", b"grant_type=a&grant_type=b"):
        answer = await out.post("/oauth/token", content=content)
        assert answer.status_code == 400 and answer.json()["error"]

    # Its owner can end it at once, and connections count like tokens.
    made = (await exchange(out, **right, code=(await allowed(me, site, query))["code"]))[1]
    row = await site.pool.fetchval("SELECT id FROM tokens")
    await me.post(f"/api/tokens/{row}/delete")
    assert not await works(out, made["access_token"])
    renewing["refresh_token"] = made["refresh_token"]
    assert (await exchange(out, **renewing, client_id=client))[0] == 400
    await site.pool.executemany(
        "INSERT INTO tokens (id, user_id, hash, host) VALUES ($1, 7, $1, 'a.in')",
        [(str(n),) for n in range(10)],
    )
    host = next(iter(site.app.state.worker.settings.allow_private))
    given = {"ui": "en", "host": f"http://{host}", "request": query}
    answer = await me.post("/api/connect", json=given)
    assert answer.status_code == 400 and "10 tokens" in answer.json()["error"]


@needs_database
async def test_connecting_in_its_own_website(running: str, shop: ThreadingHTTPServer) -> None:
    """The library that assistants use, a real browser, and somebody who has no account yet."""
    name = f"127.0.0.1:{shop.server_port}"
    problems: list[str] = []
    async with launch() as browser:
        page = await browser.new_page(viewport={"width": 360, "height": 800})
        page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)

        async def person(url: str) -> None:
            await page.goto(url)
            await page.get_by_text("Then you can connect your assistant").wait_for()
            await page.get_by_role("link", name="Create an account").last.click()
            await page.get_by_label("Email address").fill("ravi@example.in")
            await page.get_by_label("Password", exact=True).fill(PASSWORD)
            await page.get_by_label("Type the password again").fill(PASSWORD)
            await page.get_by_role("button", name="Create an account").click()
            await page.wait_for_url("**/en/confirm")
            await page.keyboard.type(last_code("ravi@example.in"))
            await page.get_by_role("button", name="Confirm my email").click()
            await page.get_by_text("“Test assistant”").wait_for()
            await page.get_by_label("Website name").fill(f"http://{name}")
            await page.get_by_role("button", name="Allow").click()

        people: list[asyncio.Task[None]] = []

        async def open_url(url: str) -> None:
            people.append(asyncio.create_task(person(url)))

        auth = BrowserAuth("Test assistant", open_url=open_url)
        async with (
            httpx2.AsyncClient(auth=auth, timeout=90) as outside,
            Client(streamable_http_client(f"{running}/mcp", http_client=outside)) as assistant,
        ):
            result = await assistant.call_tool("check_page", {"url": f"http://{name}/{{lang}}/"})
            assert not result.is_error, result
        await asyncio.gather(*people)
        await page.goto(f"{running}/en/account")
        await page.locator(".tokens li", has_text="Test assistant").wait_for()
    assert not [p for p in problems if "favicon" not in p]


@needs_database
async def test_confirming_a_site(site: Site, settings: Settings) -> None:
    text = ["wrong"]

    class Mine(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(text[0].encode())

    mine = background(ThreadingHTTPServer(("127.0.0.1", 0), Mine))
    host = f"127.0.0.1:{mine.server_port}"
    object.__setattr__(settings, "allow_private", settings.allow_private | {host})
    client, other = await site.visitor(7), await site.visitor(8)
    assert (await client.post("/api/sites", json={"host": host})).status_code == 400
    found = re.search(r"bharatready-[0-9a-f]{32}", (await client.get("/en/sites")).text)
    assert found
    text[0] = found[0] + "\n"
    # The text is different for everyone, so it proves nothing for another person.
    assert (await other.post("/api/sites", json={"host": host})).status_code == 400
    assert (await client.post("/api/sites", json={"host": host})).status_code == 200
    languages = ["hi", "ta", "bn", "te"]
    wanted = {"url": f"http://{host}/{{lang}}/", "languages": languages, "explore": True}
    run_id = (await client.post("/api/runs", json=wanted)).json()["id"]
    kept = await site.pool.fetchval("SELECT settings FROM runs WHERE id = $1", run_id)
    assert kept["pages"] == Limits().owner_pages and kept["explore"]
    mine.shutdown()


# --- AI keys -------------------------------------------------------------------------


class FakeAi(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        pass

    def reply(self, status: int, body: object) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def allowed(self) -> bool:
        if KEY in self.headers.get("authorization", ""):
            return True
        self.reply(401, {"error": {"message": "bad key " + self.headers["authorization"]}})
        return False

    def do_GET(self) -> None:
        if self.allowed():
            models = ["gemini-helium", "gemini-4-argon", "gemini-3.8-flash"]
            self.reply(200, {"object": "list", "data": [{"id": m} for m in models]})

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        if not self.allowed():
            return
        asked = json.loads(body["messages"][-1]["content"])
        answer: dict[str, Any] = {"ok": True}
        if "items" in asked:
            answer = {"items": [{"id": i["id"], "verdict": "wrong" if n == 0 else "correct",
                                 "reason": "Test reason.", "suggestion": ""}
                                for n, i in enumerate(asked["items"])]}  # fmt: skip
        self.reply(200, {
            "id": "c", "object": "chat.completion", "created": 1, "model": body["model"],
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": json.dumps(answer)}}],
        })  # fmt: skip


@pytest.fixture
def fake_ai(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    server = background(ThreadingHTTPServer(("127.0.0.1", 0), FakeAi))
    url = f"http://127.0.0.1:{server.server_port}/v1"
    monkeypatch.setitem(ai.PROVIDERS, "gemini", replace(ai.PROVIDERS["gemini"], base_url=url))
    yield
    server.shutdown()


@needs_database
async def test_visitors_use_their_own_key(
    site: Site, shop: ThreadingHTTPServer, fake_ai: None, caplog: pytest.LogCaptureFixture
) -> None:
    client = await site.visitor(7)
    good = {"provider": "gemini", "key": KEY}
    found = (await client.post("/api/models", json=good)).json()
    assert found == {
        "models": ["gemini-helium", "gemini-3.8-flash"],
        "suggested": ["gemini-helium"],
    }
    wrong = await client.post("/api/models", json=good | {"key": "a-wrong-key-123"})
    assert wrong.status_code == 400 and "a-wrong-key-123" not in wrong.text
    odd = await client.post("/api/models", json={"provider": ["x"], "key": KEY})
    assert odd.status_code == 422 and KEY not in odd.text
    assert (await client.post("/api/models", json=good | {"provider": "ollama"})).status_code == 400

    wanted = {
        "url": address(shop) + "cart",
        "languages": ["hi"],
        "ai": good | {"model": "gemini-helium"},
    }
    run_id = (await client.post("/api/runs", json=wanted)).json()["id"]
    run = await site.finished(run_id)
    assert run["status"] == "done", run["error"]
    page = (await client.get(f"/en/runs/{run_id}")).text
    assert "Probably wrong" in page and "Test reason." in page
    # The key is nowhere: not in memory, the database, the page or the log.
    assert not site.worker.keys and KEY not in page and KEY not in caplog.text
    assert KEY.encode() not in await everything(site.pool)


async def everything(pool: Any) -> bytes:
    import io
    import zipfile

    with zipfile.ZipFile(io.BytesIO(await db.backup(pool))) as archive:
        return b"".join(archive.read(name) for name in archive.namelist())


def test_no_key_means_no_ai(monkeypatch: pytest.MonkeyPatch) -> None:
    """The server's own keys, if it has any, must never be used for a visitor."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "server-key")
    with pytest.raises(ValueError):
        AiChoice("anthropic", "m", "").open(1)
    assert KEY not in repr(AiChoice("gemini", "m", KEY))


def test_database_addresses_from_neon() -> None:
    url = "postgresql://u:p%40w@ep-a-pooler.ap-southeast-1.aws.neon.tech/db?sslmode=require&channel_binding=require"
    assert db.address(url) == (url.replace("&channel_binding=require", ""), True)
    assert db.address("postgresql://u@localhost/db") == ("postgresql://u@localhost/db", False)


# --- The worker ----------------------------------------------------------------------


@needs_database
async def test_a_killed_worker_is_resumed(
    settings: Settings, shop: ThreadingHTTPServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    pool = await db.connect(settings.database_url)
    wanted = {"languages": ["hi", "ta"], "source": "en", "pages": 4, "ai": "gemini:x"}
    run_id = await add_run(pool, url=address(shop), settings=wanted)

    class Line:
        """The first worker's connection, which can be cut."""

        cut = False

        def __getattr__(self, name: str) -> Any:
            if self.cut:
                raise OSError("cut")
            return getattr(pool, name)

    line = Line()
    first = asyncio.create_task(Worker(line, replace(settings, concurrency=1)).forever())  # type: ignore[arg-type]
    done = 0
    while done < 6:  # Two of twelve page views in the first translated language.
        await asyncio.sleep(0.05)
        done = await pool.fetchval("SELECT done FROM runs WHERE id = $1", run_id)

    # Killed, not stopped: it gets no chance to hand the run back.
    line.cut = True
    first.cancel()
    await asyncio.gather(first, return_exceptions=True)
    assert await pool.fetchval("SELECT status FROM runs WHERE id = $1", run_id) == "running"

    second = Worker(pool, settings)
    assert await db.claim(pool, second.name) is None  # It could still be alive.
    await pool.execute("UPDATE runs SET seen_at = now() - interval '2 minutes'")
    opened: list[str] = []
    load = worker_module.run.__globals__["_load"]

    async def counted(page: Any, url: str, timeout: int) -> None:
        opened.append(url)
        await load(page, url, timeout)

    monkeypatch.setitem(worker_module.run.__globals__, "_load", counted)
    found = await db.claim(pool, second.name)
    assert found and found["attempts"] == 2
    saved = len(found["progress"]["done"])
    await second.work(found)
    run = await pool.fetchrow("SELECT * FROM runs WHERE id = $1", run_id)
    assert run["status"] == "done", run["error"]
    # Finished pages are not opened again, and the pages are not searched for again.
    assert saved >= 6 and len(opened) == 12 - saved
    assert run["report"]["pages_checked"] == 12
    assert "AI key was only in its memory" in str(run["report"]["notes"])
    await pool.close()


@needs_database
async def test_the_queue(settings: Settings) -> None:
    pool = await db.connect(settings.database_url)
    ids = [await add_run(pool) for _ in range(5)]
    taken = await asyncio.gather(*(db.claim(pool, f"w{n}") for n in range(8)))
    assert sorted(r["id"] for r in taken if r) == sorted(ids)  # Each run went to one worker.
    # A run that kills its worker every time is given up.
    await pool.execute("UPDATE runs SET seen_at = now() - interval '1 hour', attempts = 3")
    assert await db.claim(pool, "w") is None
    assert await pool.fetchval("SELECT count(*) FROM runs WHERE status = 'failed'") == 5
    await pool.close()


@needs_database
async def test_stopping_the_server_hands_the_run_back(
    settings: Settings, shop: ThreadingHTTPServer
) -> None:
    pool = await db.connect(settings.database_url)
    wanted = {"languages": ["hi"], "source": "en", "pages": 3}
    run_id = await add_run(pool, url=address(shop), settings=wanted)
    task = asyncio.create_task(Worker(pool, settings).forever())
    while not await pool.fetchval("SELECT done FROM runs WHERE id = $1", run_id):
        await asyncio.sleep(0.05)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    run = await pool.fetchrow("SELECT * FROM runs WHERE id = $1", run_id)
    assert (run["status"], run["attempts"]) == ("waiting", 0) and run["done"]
    await pool.close()


@needs_database
async def test_checks_go_on_in_turns(
    settings: Settings, shop: ThreadingHTTPServer, fake_ai: None
) -> None:
    """On hosts that only run while a request is open."""
    app = create_app(replace(settings, on_demand=True, concurrency=1))
    async with app.router.lifespan_context(app):
        site = Site(app)
        client, other = await site.visitor(7), await site.visitor(8)
        wanted = {
            "url": address(shop),
            "languages": ["hi"],
            "ai": {"provider": "gemini", "key": KEY, "model": "gemini-helium"},
        }
        answer = await client.post("/api/runs", json=wanted)
        run_id = answer.json()["id"]
        cookie = answer.headers["set-cookie"]
        assert KEY not in cookie and "HttpOnly" in cookie and f"/api/runs/{run_id}/work" in cookie
        assert not site.worker.keys and KEY.encode() not in await everything(site.pool)
        work = f"/api/runs/{run_id}/work"
        assert f'data-work="{work}"' in (await client.get(f"/en/runs/{run_id}")).text
        assert (await other.post(work)).status_code == 404

        # Nothing happens by itself, and a turn that is cut off is not lost.
        assert await site.pool.fetchval("SELECT status FROM runs") == "waiting"
        turn = asyncio.create_task(site.worker.turn(run_id, 60))
        while not await site.pool.fetchval("SELECT done FROM runs"):
            await asyncio.sleep(0.05)
        turn.cancel()
        await asyncio.gather(turn, return_exceptions=True)
        run = await site.pool.fetchrow("SELECT * FROM runs")
        assert (run["status"], run["attempts"]) == ("waiting", 0) and run["done"]

        # Two open pages do not get in each other's way.
        both = await asyncio.gather(client.post(work), client.post(work))
        assert [a.status_code for a in both] == [200, 200]
        run = await site.finished(run_id, 1)
        assert run["status"] == "done", run["error"]
        assert "Test reason." in str(run["report"]) and not site.worker.keys
        assert "ai" not in client.cookies  # The browser forgets the key too.
        assert KEY.encode() not in await everything(site.pool)

        # A check that never gets further is given up.
        stuck = await add_run(site.pool, url=address(shop), settings=run["settings"], attempts=3)
        await site.worker.turn(stuck, 60)
        assert await site.pool.fetchval("SELECT status FROM runs WHERE id = $1", stuck) == "failed"


@needs_database
async def test_the_monthly_limit(settings: Settings, shop: ThreadingHTTPServer) -> None:
    app = create_app(replace(settings, on_demand=True, limits=Limits(hours_per_month=1)))
    async with app.router.lifespan_context(app):
        site = Site(app)
        client = await site.visitor(7)
        wanted = {"url": address(shop), "languages": ["hi"]}
        run_id = (await client.post("/api/runs", json=wanted)).json()["id"]
        await client.post(f"/api/runs/{run_id}/work")
        assert (await site.finished(run_id, 1))["status"] == "done"
        # The time counts, also when the check is deleted.
        await client.post(f"/api/runs/{run_id}/delete")
        assert 0.5 < await db.hours_used(site.pool) * 3600 < 60
        waiting = (await client.post("/api/runs", json=wanted)).json()["id"]
        await site.pool.execute("INSERT INTO turns (id, seconds) VALUES ('x', 3600)")
        full = await client.post("/api/runs", json=wanted)
        assert full.status_code == 503 and "this month" in full.text
        await client.post(f"/api/runs/{waiting}/work")
        assert "this month" in (await site.finished(waiting, 1))["error"]
        # Next month it goes on.
        await site.pool.execute("UPDATE turns SET at = now() - interval '31 days'")
        assert (await client.post("/api/runs", json=wanted)).status_code == 200


@needs_database
async def test_abandoned_checks_block_nobody(settings: Settings, shop: ThreadingHTTPServer) -> None:
    app = create_app(replace(settings, on_demand=True))
    async with app.router.lifespan_context(app):
        site = Site(app)
        client, wanted = await site.visitor(7), {"url": address(shop), "languages": ["hi"]}
        for _ in range(20):
            await add_run(site.pool, user=9, host="other.example")
        assert (await client.post("/api/runs", json=wanted)).status_code == 503
        await site.pool.execute("UPDATE runs SET created_at = now() - interval '20 minutes'")
        assert (await client.post("/api/runs", json=wanted)).status_code == 200


@needs_database
async def test_backup_and_restore(settings: Settings, shop: ThreadingHTTPServer) -> None:
    pool = await db.connect(settings.database_url)
    run_id = await add_run(pool, status="done", scores={"hi": 97}, report={"a": 'हिन्दी \\ "\n\t'})
    await pool.execute("INSERT INTO images VALUES ($1, 'a.png', $2)", run_id, bytes(range(256)))
    before = [await pool.fetch(f"SELECT * FROM {t}") for t in db.TABLES]
    saved = await db.backup(pool)
    with pytest.raises(ValueError, match="already has"):
        await db.restore(pool, saved)
    # The disaster: everything is gone, tables included.
    await pool.execute("DROP TABLE tokens, users, sites, runs, images")
    await pool.close()
    pool = await db.connect(settings.database_url)
    assert await db.restore(pool, saved) == {"users": 1, "sites": 0, "runs": 1, "images": 1}
    assert [await pool.fetch(f"SELECT * FROM {t}") for t in db.TABLES] == before
    await pool.close()


@needs_database
async def test_old_reports_are_deleted(settings: Settings) -> None:
    pool = await db.connect(settings.database_url)
    run_id = await add_run(pool, status="done", scores={"hi": 97}, report={"a": 1})
    await pool.execute("INSERT INTO images VALUES ($1, 'a.png', 'x')", run_id)
    await pool.execute("UPDATE runs SET finished_at = now() - interval '31 days'")
    await db.clean_up(pool, 30)
    run = await pool.fetchrow("SELECT * FROM runs")
    assert run["report"] is None and run["scores"] == {"hi": 97}
    assert await pool.fetchval("SELECT count(*) FROM images") == 0
    await pool.close()


# --- Reports from the Action -----------------------------------------------------------


@needs_database
async def test_reports_from_github_actions(site: Site, github: str) -> None:
    now = int(time.time())
    claims = {
        "iss": github, "aud": BASE, "iat": now, "exp": now + 300, "run_id": "55",
        "repository": "user7/shop", "repository_owner_id": "7", "ref": "refs/heads/main",
    }  # fmt: skip

    def token(key: Any = GitHub.key, **changes: Any) -> dict[str, str]:
        made = jwt.encode(claims | changes, key, "RS256", headers={"kid": "k1"})
        return {"authorization": f"Bearer {made}"}

    report = view.demo()[1].model_dump_json()
    client = await site.visitor()

    async def send(headers: dict[str, str], body: str = report) -> httpx2.Response:
        return await client.post("/api/reports", content=body, headers=headers)

    assert (await send(token())).status_code == 403  # The owner has not signed in yet.
    owner = await site.visitor(7)
    fake = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    for bad in ({}, token(fake), token(aud="https://other.in"), token(exp=now - 99),
                token(iss="https://evil.in"), token(repository="a/b/../../x"),
                {"authorization": "Bearer nonsense"}):  # fmt: skip
        assert (await send(bad)).status_code == 401, bad
    assert (await send(token(), "{}")).status_code == 422
    assert (await send(token(), "x" * 3_000_001)).status_code == 413
    answer = await send(token())
    assert answer.status_code == 200, answer.text
    page = await owner.get(urlsplit(answer.json()["url"]).path)
    assert "user7/shop (main)" in page.text and "actions/runs/55" in page.text
    assert not re.search(r"<img(?! src=\"/static/icon\.svg)", page.text)


# --- The website in a real browser, and checked by BharatReady itself -------------------


@pytest.fixture
async def running(settings: Settings) -> AsyncIterator[str]:
    import socket

    import uvicorn

    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    app = create_app(replace(settings, base_url=url))
    # A closed browser can leave connections behind, so stopping has a time limit.
    server = uvicorn.Server(
        uvicorn.Config(app, port=port, log_level="warning", timeout_graceful_shutdown=2)
    )
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.05)
    yield url
    server.should_exit = True
    await task


@needs_database
async def test_using_the_website(running: str, shop: ThreadingHTTPServer, fake_ai: None) -> None:
    async with launch() as browser:
        context = await browser.new_context(viewport={"width": 360, "height": 800})
        await context.grant_permissions(["clipboard-read", "clipboard-write"])
        page = await context.new_page()
        problems: list[str] = []
        page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: problems.append(str(e)))

        await page.goto(f"{running}/en/")
        await page.get_by_role("link", name="Check my website").click()
        await page.get_by_role("link", name="Create an account").click()
        await page.get_by_label("Email address").fill("asha@example.in")
        # Every rule is ticked off while typing, and so is the repeated password.
        ticked = page.locator("#password-help .yes")
        await page.get_by_label("Password", exact=True).fill("tall mango")
        assert await ticked.count() == 2
        await page.get_by_label("Password", exact=True).fill(PASSWORD)
        assert await ticked.count() == 5
        await page.get_by_label("Type the password again").fill(PASSWORD[:-1])
        await page.get_by_text("do not match yet").wait_for()
        await page.get_by_label("Type the password again").fill(PASSWORD)
        await page.get_by_text("The passwords match.").wait_for()
        await page.get_by_role("button", name="Create an account").click()
        await page.wait_for_url("**/en/confirm")
        # The cursor is in the first of the six boxes already.
        sent = last_code("asha@example.in")
        await page.keyboard.type(f"{sent[:3]} {sent[3:]}")
        assert await page.locator(".digits span").all_inner_texts() == list(sent)
        await page.get_by_role("button", name="Confirm my email").click()
        await page.get_by_label("Website address").fill(address(shop) + "cart")
        await page.get_by_role("radio", name="Gemini").check()
        await page.get_by_label("Your key").fill("a-wrong-key-123")
        await page.get_by_role("button", name="Check my key").click()
        await page.locator("#key-state", has_text="did not accept the key").wait_for()
        # The browser writes down the refusal. Nothing else may be there.
        assert len(problems) == 1 and "400" in problems.pop()
        assert not await page.locator("#models").is_visible()
        await page.get_by_label("Your key").fill(KEY)
        await page.get_by_role("button", name="Check my key").click()
        await page.locator("#key-state.yes", has_text="Your key works.").wait_for()
        models = page.get_by_role("radiogroup", name="Model")
        await models.wait_for()
        assert await models.locator("label").all_inner_texts() == [
            "gemini-helium (recommended)", "gemini-3.8-flash",
        ]  # fmt: skip
        assert await models.get_by_role("radio").first.is_checked()
        await page.get_by_role("button", name="Start the check").click()
        await page.wait_for_url("**/runs/*")
        await page.get_by_role("heading", name="Problems by language").wait_for(timeout=60_000)
        await page.get_by_text("Probably wrong").first.wait_for()
        # Choosing problems gives one prompt for an assistant, with only those in it.
        picks, confirm = page.get_by_label("Fix this"), page.get_by_role("button", name="Confirm")
        most = await picks.count()
        assert most > 1 and await confirm.is_disabled()
        await picks.first.check()
        await page.get_by_text("1 selected").wait_for()
        await confirm.click()
        text = await page.locator("#plan-prompt").inner_text()
        assert text.startswith("Repair the problems") and text.count("\nProblem ") == 1
        await page.get_by_role("button", name="Copy the prompt").click()
        await page.locator("#plan").get_by_role("button", name="Copied").wait_for()
        copied = await page.evaluate("navigator.clipboard.readText()")
        assert copied.replace("\r", "").strip() == text.strip()
        await page.get_by_role("button", name="Close", exact=True).click()
        await page.get_by_label("Select all").check()
        await page.get_by_text(f"{most} selected").wait_for()
        await confirm.click()
        text = await page.locator("#plan-prompt").inner_text()
        assert text.count("\nProblem ") == most
        await page.keyboard.press("Escape")
        # Sharing shows the link, ready to copy, and a stranger can open it.
        assert not await page.locator("#share-link").count()
        await page.get_by_role("button", name="Share with a link").click()
        link = await page.locator("#share-link").inner_text()
        assert link == page.url
        await page.locator(".sharing .copy").click()
        await page.locator(".sharing").get_by_text("Copied").wait_for()
        assert await page.evaluate("navigator.clipboard.readText()") == link
        stranger = httpx2.AsyncClient()
        assert (await stranger.get(link)).status_code == 200
        await page.get_by_role("button", name="Make private").click()
        await page.get_by_role("button", name="Share with a link").wait_for()
        assert (await stranger.get(link)).status_code == 302
        await stranger.aclose()
        # A finished report is still: nothing on it may look like a check that is running.
        moving = (
            "document.getAnimations().filter((a) => a.effect.getTiming().iterations > 99).length"
        )
        assert await page.evaluate(moving) == 0

        # A new password, with the link from the email.
        await page.get_by_role("link", name="My account").click()
        await page.get_by_role("button", name="Email me the link").click()
        await page.get_by_text("We sent the link to asha@example.in").wait_for()
        link = re.search(r"http\S+/en/change#\S+", Brevo.mails[-1]["textContent"])
        assert link
        await page.goto(link[0])
        await page.get_by_label("New password").fill("Quite new 1!")
        await page.get_by_label("Type the password again").fill("Quite new 1!")
        await page.get_by_role("button", name="Save the new password").click()
        await page.wait_for_url("**/en/account")

        # The dashboard says what to repair first, and can check the same website again.
        await page.goto(f"{running}/en/")
        await page.wait_for_url("**/en/dashboard")
        await page.locator(".fixes a").first.click()
        await page.locator(".kind:target article").first.wait_for()
        await page.go_back()
        await page.get_by_role("button", name="Check again").click()
        assert await page.locator("#url").input_value() == address(shop) + "cart"
        await page.get_by_label("Website address").first.fill("https://b.in/{lang}/")
        await page.get_by_role("button", name="Next").click()
        assert await page.locator("#url").input_value() == "https://b.in/{lang}/"

        # The demo shows the real pages. It moves by itself, and every station can be opened.
        signed_in = await context.cookies()
        await context.clear_cookies()
        await page.goto(f"{running}/ta/")
        await page.locator('.pitch a[href="#how"]').click()
        # The page's own rules must allow the video, and the server must be able to send a part of it.
        part = await context.request.get(
            f"{running}/static/claude.mp4", headers={"range": "bytes=0-99"}
        )
        assert part.status == 206 and part.headers["content-type"] == "video/mp4"
        assert (
            "media-src 'self'"
            in (await context.request.get(f"{running}/en/")).headers["content-security-policy"]
        )
        await page.locator("#tour.moving").wait_for()
        stations = page.locator("#tour .stations button")
        await stations.nth(4).click()
        await page.locator(".scene.now .grid").wait_for()
        await stations.nth(2).click()
        assert await page.locator("#tour #url").input_value() == "https://demo-shop.example/{lang}/"
        await page.locator("#tour .stations li:nth-child(4) [aria-current]").wait_for()
        assert await page.locator(".scene.now .ride").count() == 1
        # The last stop ends with the real prompt for the two problems that were ticked.
        await stations.nth(6).click()
        await page.locator("#tour .plan[open] pre").first.wait_for()
        assert (await page.locator("#plan-prompt").inner_text()).count("\nProblem ") == 2
        await page.locator("#how .play").click()
        assert await page.locator("#tour.moving").count() == 0
        # The guide opens at the way that was chosen, and shows only that one.
        assert await page.locator("#features .platforms > li > a").count() == 4
        await page.locator('#features a[href$="#claude"]').click()
        await page.wait_for_url("**/ta/guide#claude")
        assert await page.locator("#ways > :visible").count() == 1
        assert await page.locator("#claude .copy").count() == 2
        # The conversation with Claude: the button is cut off until the fix is in.
        talk = page.locator("#talk .stations button")
        await talk.nth(2).click()
        await page.locator("#talk .shop.broken.found").wait_for()
        assert await page.locator("#talk .score").inner_text() == "87/100"
        await talk.nth(4).click()
        await page.locator("#talk .shop.good").wait_for()
        assert await page.locator("#talk .score").inner_text() == "100/100"
        assert await page.locator("#talk .shop.broken").count() == 0
        for way in ("web", "github", "computer"):
            await page.locator(f'.doors a[href="#{way}"]').click()
            await page.locator(f"#{way} .route").wait_for()
            assert await page.locator("#ways > :visible").count() == 1

        await page.goto(f"{running}/hi/demo")
        # The way back stays on the screen, also at the end of the long example.
        await page.evaluate("scrollTo(0, document.body.scrollHeight / 2)")
        close = page.get_by_role("link", name=view.STRINGS["hi"]["close_demo"])
        assert await close.evaluate("e => e.getBoundingClientRect().top") >= 0
        await close.click()
        await page.wait_for_url("**/hi/")
        await context.add_cookies(signed_in)  # type: ignore[arg-type]
        await page.goto(f"{running}/hi/demo")
        slider = page.locator(".compare input").first
        old = page.locator(".compare .old").first
        await slider.scroll_into_view_if_needed()
        before = await old.evaluate("e => getComputedStyle(e).clipPath")
        await slider.fill("90")
        assert await old.evaluate("e => getComputedStyle(e).clipPath") != before
        wide = "document.documentElement.scrollWidth > innerWidth"
        for path in (f"{ui}/{name}" for ui in view.UI for name in PLACES):
            await page.goto(f"{running}/{path}")
            assert not await page.evaluate(wide), path
        assert problems == []


@needs_database
async def test_bharatready_checks_its_own_website(running: str) -> None:
    from bharatready.runner import Options, run

    report = await run(Options(url=f"{running}/{{lang}}/", languages=[*view.UI[1:]], max_pages=6))
    assert report.pages_checked >= 5 * len(view.UI) and not report.errors
    found = {f"{i.lang} {i.kind}: {i.text} ({i.detail})" for i in report.translation_issues()}
    assert not found, "\n".join(sorted(found)[:20])


def test_problems_that_english_also_has_are_not_counted() -> None:
    board = Environment(
        loader=PackageLoader("bharatready_web"), autoescape=True, undefined=StrictUndefined
    ).get_template("board.html")
    _, report = view.demo()

    def shown() -> str:
        return board.render(
            report=report, scores=report.scores(), native=view.NATIVE, t=view.translator("en"),
            states={lang: view.state(report, lang) for lang in report.languages},
        )  # fmt: skip

    assert "Serious problems to fix" in shown()
    for issue in report.issues:
        issue.also_in_source = True
    assert "Serious problems to fix" not in shown()


def test_the_example_is_complete() -> None:
    runs, report = view.demo()
    folder = files("bharatready_web").joinpath("demo/images")
    for issue in report.issues:
        for shot in (issue.screenshot, issue.fix and issue.fix.screenshot):
            assert not shot or folder.joinpath(shot.split("/")[-1]).is_file()
    assert len(runs) == 3 and report.has_baseline
