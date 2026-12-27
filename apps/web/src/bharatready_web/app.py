"""The website: pages for people, and a small API used by those pages and the Action."""

import asyncio
import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from collections import defaultdict, deque
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from functools import partial
from importlib.resources import files
from pathlib import Path
from typing import Annotated, Any, TypeVar
from urllib.parse import urlsplit

import httpx2
from bharatready.languages import LANGUAGES
from bharatready.llm import PROVIDERS, AiError, try_out
from bharatready.models import Report
from bharatready.prompt import explain, opening
from bharatready.urls import SiteUrls
from cryptography.fernet import Fernet, InvalidToken
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, PackageLoader, StrictUndefined
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field, ValidationError
from starlette.exceptions import HTTPException
from starlette.middleware.sessions import SessionMiddleware
from starlette.routing import Route

from bharatready_web import accounts, connect, db, found, google, remote, view
from bharatready_web.config import Settings
from bharatready_web.github import ActionTokens, SignInError, account, sign_in_url
from bharatready_web.guard import GuardProxy, NotAllowed, resolve
from bharatready_web.worker import USED_UP, AiChoice, Worker, finish

ONLINE = {p.id: p for p in PROVIDERS.values() if p.needs_key}
HEADERS = {
    # Nothing from other sites, and no scripts or styles inside the page itself, so text
    # from a checked website cannot run here even if escaping failed somewhere.
    "Content-Security-Policy": (
        "default-src 'none'; img-src 'self'; media-src 'self'; font-src 'self'; "
        "style-src 'self'; script-src 'self'; "
        "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}
BODY_LIMIT = 20_000
REPORT_LIMIT = 3_000_000
# Vercel stops a request after 300 seconds. The browser needs some of that to close.
TURN = 240
# Many AI assistants give up on an answer after a minute.
ASSISTANT_TURN = 50


T = TypeVar("T", bound=BaseModel)


class Problem(Exception):
    """Something to tell the visitor."""

    def __init__(self, message: str, status: int = 400) -> None:
        self.message, self.status = message, status


class AiFields(BaseModel):
    provider: str = Field(max_length=30)
    model: str = Field(default="", max_length=200)
    key: str = Field(min_length=8, max_length=500, repr=False)


class NewRun(BaseModel):
    url: str = Field(max_length=500)
    languages: list[str] = Field(min_length=1, max_length=len(LANGUAGES))
    explore: bool = False
    ai: AiFields | None = None


class Host(BaseModel):
    host: str = Field(max_length=253)


class Allow(Host):
    ui: str = Field(max_length=5)
    request: str = Field(max_length=connect.LONGEST_REQUEST)


class SignIn(BaseModel):
    ui: str = Field(max_length=5)
    email: str = Field(max_length=300)
    password: str = Field(max_length=1000, repr=False)


class Register(SignIn):
    again: str = Field(max_length=1000, repr=False)


class Forgot(BaseModel):
    ui: str = Field(max_length=5)
    email: str = Field(max_length=300)


class Code(BaseModel):
    ui: str = Field(max_length=5)
    code: str = Field(max_length=20, repr=False)


class Reset(Code):
    password: str = Field(max_length=1000, repr=False)
    again: str = Field(max_length=1000, repr=False)


class Change(BaseModel):
    ui: str = Field(max_length=5)
    key: str = Field(max_length=100, repr=False)
    password: str = Field(max_length=1000, repr=False)
    again: str = Field(max_length=1000, repr=False)


class Again(BaseModel):
    ui: str = Field(max_length=5)


class Sharing(BaseModel):
    public: bool


class Often:
    """Limits how often one person may do something. In memory, which is enough here."""

    def __init__(self, times: int, seconds: float) -> None:
        self.times, self.seconds = times, seconds
        self.seen: dict[object, deque[float]] = defaultdict(deque)

    def check(self, user: object) -> None:
        now = time.monotonic()
        if len(self.seen) > 5000:  # Forget people who have not been here for a while.
            for old in [k for k, v in self.seen.items() if not v or v[-1] < now - self.seconds]:
                del self.seen[old]
        seen = self.seen[user]
        while seen and seen[0] < now - self.seconds:
            seen.popleft()
        if len(seen) >= self.times:
            raise Problem("That was too often. Please wait a few minutes.", 429)
        seen.append(now)


def ai_choice(fields: AiFields) -> AiChoice:
    if fields.provider not in ONLINE:
        raise Problem("Choose one of the listed AI companies.")
    key = fields.key.strip()
    if not re.fullmatch(r"[\x21-\x7e]+", key):
        raise Problem("That does not look like a key. Copy it again without spaces.")
    return AiChoice(fields.provider, fields.model, key)


def site_of(url: str) -> tuple[str, int]:
    """The host and port of an address, if it is one that may be checked."""
    try:
        parts = urlsplit(SiteUrls(url).start("en"))
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError as error:
        raise Problem("Write a full address, such as https://example.in/{lang}/") from error
    if not parts.hostname or parts.username is not None or parts.password is not None:
        raise Problem("Write a full address, such as https://example.in/{lang}/")
    return parts.hostname.lower(), port


def create_app(settings: Settings) -> FastAPI:
    limits = settings.limits
    pages = Environment(
        loader=PackageLoader("bharatready_web"), autoescape=True, undefined=StrictUndefined,
        trim_blocks=True, lstrip_blocks=True,
    )  # fmt: skip
    pages.filters["india"] = view.india
    tokens = ActionTokens(settings)
    model_lists, confirmations = Often(20, 600), Often(10, 600)
    guesses, all_guesses = Often(10, 900), Often(60, 60)
    # Brevo's free plan sends 300 emails a day.
    mails, mails_from, all_mails = Often(4, 3600), Often(10, 3600), Often(250, 86400)
    assistants, new_tokens = Often(60, 60), Often(20, 3600)
    connector = connect.Connector(settings.secret, settings.base_url)
    demo_runs, demo_report = view.demo()
    # Locks a visitor's AI key before their own browser keeps it for one check.
    lock = hashlib.sha256(f"ai:{settings.secret}".encode()).digest()
    locked = Fernet(base64.urlsafe_b64encode(lock))
    demo_images = Path(str(files("bharatready_web").joinpath("demo/images")))

    @asynccontextmanager
    async def life(app: FastAPI) -> AsyncIterator[None]:
        app.state.pool = await db.connect(settings.database_url)
        app.state.worker = Worker(app.state.pool, settings)
        await db.clean_up(app.state.pool, limits.keep_days)
        task = None if settings.on_demand else asyncio.create_task(app.state.worker.forever())
        app.state.remote = remote.Remote(
            app.state.pool, settings.base_url, assistant_begins, assistant_waits,
            assistants.check,
        )  # fmt: skip
        async with app.state.remote.running():
            yield
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await app.state.pool.close()

    app = FastAPI(lifespan=life, docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(packages=[("bharatready_web", "static")]))

    @app.get("/favicon.ico")
    async def favicon() -> Response:
        return RedirectResponse("/static/logo.png", 308)

    @app.middleware("http")
    async def protect(
        request: Request, following: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response: Response
        # Other sites cannot make a signed-in visitor's browser change anything here.
        # Uploaded reports come from GitHub Actions and carry their own proof instead. So do
        # AI assistants, which are not browsers and name no origin. Nobody's sign-in matters
        # where an assistant introduces itself and exchanges its code.
        own_proof = request.url.path in ("/api/reports", "/oauth/register", "/oauth/token") or (
            request.url.path == "/mcp" and "origin" not in request.headers
        )
        if (
            request.method not in ("GET", "HEAD")
            and not own_proof
            and request.headers.get("origin") != settings.base_url
        ):
            response = JSONResponse({"error": "This request came from another site."}, 403)
        else:
            response = await following(request)
        response.headers.update(HEADERS)
        if settings.https:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        if request.url.path.startswith("/runs/"):
            response.headers["X-Robots-Tag"] = "noindex"  # Pictures of a shared report.
        if not request.url.path.startswith(("/static/", "/demo/", *found.FILES)):
            response.headers["Cache-Control"] = "private, no-store"
        elif response.status_code == 200:
            # Vercel's network keeps a copy until the next version is published.
            response.headers["Cache-Control"] = "public, max-age=300, s-maxage=86400"
        return response

    app.add_middleware(
        SessionMiddleware, secret_key=settings.secret, session_cookie="bharatready",
        max_age=14 * 86400, same_site="lax", https_only=settings.https,
    )  # fmt: skip

    # --- Helpers -------------------------------------------------------------------

    async def visitor(request: Request) -> Any:
        """The signed-in user, or None."""
        if not (user := request.session.get("user")):
            return None
        # A new password ends all earlier sign-ins.
        return await request.app.state.pool.fetchrow(
            "SELECT * FROM users WHERE id = $1 AND version = $2",
            user, request.session.get("version", 0),
        )  # fmt: skip

    async def member(user: Annotated[Any, Depends(visitor)]) -> Any:
        if not user:
            raise Problem("Please sign in first.", 401)
        return user

    Visitor = Annotated[Any, Depends(visitor)]
    Member = Annotated[Any, Depends(member)]

    async def body(request: Request, limit: int) -> bytes:
        data = b""
        async for part in request.stream():
            data += part
            if len(data) > limit:
                raise Problem("That is too much data.", 413)
        return data

    async def fields(request: Request, shape: type[T]) -> T:
        try:
            return shape.model_validate_json(await body(request, BODY_LIMIT))
        except ValidationError as error:
            # Only the name of the field. The value could be a key.
            where = ".".join(str(p) for p in error.errors()[0]["loc"]) or "request"
            raise Problem(f"Please check this field: {where}", 422) from None

    def page(ui: str, name: str, user: Any, status: int = 200, **values: Any) -> HTMLResponse:
        html = pages.get_template(name).render(
            t=view.translator(ui), said=partial(view.message, ui),
            ui=ui, user=user, native=view.NATIVE,
            signs=view.SIGNS, limits=limits, on_demand=settings.on_demand,
            can_sign_in=settings.can_sign_in, with_google=settings.with_google,
            with_github=bool(settings.github_id), with_email=settings.can_mail,
            path=values.pop("path", ""), listed=values.pop("listed", False),
            base_url=settings.base_url, **values,
        )  # fmt: skip
        return HTMLResponse(html, status)

    def language(ui: str) -> str:
        if ui not in view.UI:
            raise HTTPException(404)
        return ui

    Ui = Annotated[str, Depends(language)]

    def browser_language(request: Request) -> str:
        wanted = request.headers.get("accept-language", "").lower().split(",")
        codes = [part.strip().split(";")[0].split("-")[0] for part in wanted]
        return next((c for c in codes if c in view.UI), "en")

    async def confirmed(pool: Any, user: int, host: str) -> bool:
        return bool(
            await pool.fetchval(
                """SELECT 1 FROM sites WHERE user_id = $1 AND host = $2
                   AND verified_at > now() - interval '90 days'""",
                user, host,
            )
        )  # fmt: skip

    async def readable(request: Request, run_id: str, user: Any) -> Any:
        run = await request.app.state.pool.fetchrow("SELECT * FROM runs WHERE id = $1", run_id)
        # The same answer for "missing" and "not yours", so addresses cannot be guessed.
        if not run or not (run["public"] or (user and run["user_id"] == user["id"])):
            raise HTTPException(404)
        return run

    # --- Errors --------------------------------------------------------------------

    def failure(request: Request, message: str | None, status: int) -> Response:
        first = request.url.path.split("/")[1]
        wanted = (first, request.headers.get("x-language"), getattr(request.state, "ui", None))
        ui = next((code for code in wanted if code in view.UI), "en")
        text, lang = view.message(ui, message or "")
        if first in ("api", "static"):
            return JSONResponse({"error": text or "Not found."}, status)
        return page(ui, "error.html", None, status, message=text, message_lang=lang)

    @app.exception_handler(Problem)
    async def on_problem(request: Request, error: Problem) -> Response:
        return failure(request, error.message, error.status)

    @app.exception_handler(HTTPException)
    async def on_http(request: Request, error: HTTPException) -> Response:
        return failure(request, None if error.status_code == 404 else error.detail,
                       error.status_code)  # fmt: skip

    @app.exception_handler(RequestValidationError)
    async def on_invalid(request: Request, error: RequestValidationError) -> Response:
        return failure(request, "This request is not valid.", 422)

    # --- Pages ---------------------------------------------------------------------

    @app.get("/health")
    async def health() -> dict[str, str]:
        # Without the database, so that uptime checks do not keep it awake.
        return {"status": "ok"}

    async def for_machines(request: Request) -> Response:
        kind, write = found.FILES[request.url.path]
        return Response(write(settings.base_url), media_type=kind)

    for path in found.FILES:
        app.add_api_route(path, for_machines, methods=["GET", "HEAD"])

    @app.get("/")
    async def root(request: Request) -> Response:
        return RedirectResponse(f"/{browser_language(request)}/", 302)

    # Before the pages, because /{ui}/runs/... would match this address too.
    @app.get("/api/runs/{run_id}")
    async def status(request: Request, run_id: str, user: Visitor) -> dict[str, Any]:
        run = await readable(request, run_id, user)
        return {key: run[key] for key in ("status", "done", "total", "error")}

    @app.get("/{ui}/")
    async def home(request: Request, ui: Ui, user: Visitor) -> Response:
        if user:
            # Every way to sign in leads here. Somebody may be on the way to connect an assistant,
            # or to a report.
            run_id, since = request.session.pop("report", ["", 0])
            waiting = "connect" if waiting_wish(request) else "dashboard"
            if waiting == "dashboard" and since > time.time() - 1800:
                waiting = f"runs/{run_id}"
            return RedirectResponse(f"/{ui}/{waiting}", 302)
        return page(
            ui, "home.html", None, languages=[*LANGUAGES][1:],
            report=demo_report, images="/demo/images", **report_values(demo_report),
            # The demo there shows the sign-in page, the form and a report.
            providers=ONLINE, longest=accounts.LONGEST, listed=True,
            product=partial(found.product, settings.base_url),
        )  # fmt: skip

    @app.get("/{ui}/guide")
    async def guide(ui: Ui, user: Visitor) -> Response:
        return page(ui, "guide.html", user, path="guide", listed=True)

    @app.get("/{ui}/privacy")
    async def privacy(ui: Ui, user: Visitor) -> Response:
        return page(ui, "privacy.html", user, path="privacy", listed=True)

    @app.get("/{ui}/demo")
    async def demo(ui: Ui, user: Visitor) -> Response:
        return page(
            ui, "report.html", user, path="demo", demo=True, run=None, report=demo_report,
            images="/demo/images", owner=False, **report_values(demo_report),
            trends=view.trends(demo_runs), runs=demo_runs, listed=True,
        )  # fmt: skip

    @app.get("/demo/images/{name}")
    async def demo_image(name: str) -> Response:
        if not re.fullmatch(r"[\w-]+\.png", name) or not (demo_images / name).is_file():
            raise HTTPException(404)
        return Response((demo_images / name).read_bytes(), media_type="image/png")

    def report_values(report: Report) -> dict[str, Any]:
        return {
            "scores": report.scores(), "grid": view.grid(report),
            "groups": view.by_language(report),
            "states": {lang: view.state(report, lang) for lang in report.languages},
            "opening": opening(report), "task": explain,
        }  # fmt: skip

    async def checked(pool: Any, user: int) -> dict[str, list[Any]]:
        """This visitor's checks for each website, newest first."""
        rows = await pool.fetch(
            """SELECT id, url, host, label, settings, status, done, total, scores, problems,
                      created_at
               FROM runs WHERE user_id = $1 ORDER BY created_at DESC LIMIT 200""",
            user,
        )
        sites: dict[str, list[Any]] = {}
        for row in rows:
            sites.setdefault(row["label"].split(" (")[0] or row["url"], []).append(row)
        return sites

    @app.get("/{ui}/dashboard")
    async def dashboard(request: Request, ui: Ui, user: Visitor) -> Response:
        if not user:
            return RedirectResponse(f"/{ui}/", 302)
        sites = await checked(request.app.state.pool, user["id"])
        # The latest finished check of each website, or else the latest one.
        latest = [
            (name, next((r for r in found if r["status"] == "done"), found[0]))
            for name, found in sites.items()
        ][:6]
        reports = await request.app.state.pool.fetch(
            "SELECT id, report FROM runs WHERE id = ANY($1) AND report IS NOT NULL",
            [run["id"] for _, run in latest],
        )
        names = {run["id"]: name for name, run in latest}
        everything = sorted(
            (r for found in sites.values() for r in found),
            key=lambda r: r["created_at"], reverse=True,
        )  # fmt: skip
        return page(
            ui, "dashboard.html", user, path="dashboard", sites=latest, recent=everything[:5],
            finished=bool(reports),
            fixes=view.fix_first(
                [(r["id"], names[r["id"]], Report.model_validate(r["report"])) for r in reports]
            ),
            providers=ONLINE, languages=[*LANGUAGES][1:],
        )  # fmt: skip

    @app.get("/{ui}/runs")
    async def runs(request: Request, ui: Ui, user: Visitor) -> Response:
        if not user:
            return RedirectResponse(f"/{ui}/", 302)
        sites = await checked(request.app.state.pool, user["id"])
        return page(
            ui, "runs.html", user, path="runs",
            sites=[(name, found, view.trends(found[::-1])) for name, found in sites.items()],
        )  # fmt: skip

    @app.get("/{ui}/runs/{run_id}")
    async def one_run(request: Request, ui: Ui, run_id: str, user: Visitor) -> Response:
        try:
            run = await readable(request, run_id, user)
        except HTTPException:
            if user or not settings.can_sign_in or not re.fullmatch(r"[\w-]{1,40}", run_id, re.A):
                raise
            # An assistant gives this link to its user, who may not be signed in here. A report
            # that does not exist gets the same answer, so addresses cannot be guessed.
            request.session["report"] = [run_id, int(time.time())]
            return RedirectResponse(f"/{ui}/sign-in", 302)
        report = Report.model_validate(run["report"]) if run["report"] else None
        values = report_values(report) if report else {}
        return page(
            ui, "report.html" if report else "progress.html", user, path=f"runs/{run_id}",
            demo=False, run=run, report=report, images=f"/runs/{run_id}/images",
            owner=bool(user and run["user_id"] == user["id"]), trends=[], runs=[], **values,
        )  # fmt: skip

    @app.get("/runs/{run_id}/images/{name}")
    async def image(request: Request, run_id: str, name: str, user: Visitor) -> Response:
        await readable(request, run_id, user)
        data = await request.app.state.pool.fetchval(
            "SELECT data FROM images WHERE run_id = $1 AND name = $2", run_id, name
        )
        if data is None:
            raise HTTPException(404)
        return Response(bytes(data), media_type="image/png")

    def proof(user: int) -> str:
        """The text that shows a site belongs to this user. Different for everyone."""
        made = hmac.new(settings.secret.encode(), f"site:{user}".encode(), hashlib.sha256)
        return f"bharatready-{made.hexdigest()[:32]}"

    @app.get("/{ui}/sites")
    async def sites(request: Request, ui: Ui, user: Visitor) -> Response:
        if not user:
            return RedirectResponse(f"/{ui}/", 302)
        found = await request.app.state.pool.fetch(
            "SELECT host, verified_at FROM sites WHERE user_id = $1 ORDER BY host", user["id"]
        )
        return page(ui, "sites.html", user, path="sites", sites=found, proof=proof(user["id"]))

    @app.get("/{ui}/account")
    async def my_account(request: Request, ui: Ui, user: Visitor) -> Response:
        if not user:
            return RedirectResponse(f"/{ui}/", 302)
        found = await request.app.state.pool.fetch(
            """SELECT id, host, used_at, app FROM tokens
               WHERE user_id = $1 AND (code IS NULL OR renew IS NOT NULL) ORDER BY created_at""",
            user["id"],
        )
        return page(ui, "me.html", user, path="account", tokens=found)

    # --- Sign-in -------------------------------------------------------------------

    @app.get("/login")
    async def login(request: Request, ui: str = "en") -> Response:
        if not settings.github_id:
            raise Problem("Sign-in is not set up on this server.", 503)
        state = secrets.token_urlsafe(24)
        request.session["sign_in"] = [state, ui if ui in view.UI else "en"]
        return RedirectResponse(sign_in_url(settings, state), 302)

    @app.get("/auth/callback")
    async def callback(
        request: Request, code: str = "", state: str = "", error: str = ""
    ) -> Response:
        expected, ui = request.session.pop("sign_in", ["", "en"])
        request.state.ui = ui
        # Without this check, someone could sign a visitor in to the wrong account.
        if not expected or not hmac.compare_digest(expected.encode(), state.encode()):
            raise Problem("This sign-in has expired. Please try again.")
        if error:  # They changed their mind.
            return RedirectResponse(f"/{ui}/sign-in", 302)
        try:
            user, name = await account(settings, code)
        except SignInError as problem:
            raise Problem(str(problem), 502) from problem
        await request.app.state.pool.execute(
            """INSERT INTO users (id, login) VALUES ($1, $2)
               ON CONFLICT (id) DO UPDATE SET login = excluded.login""",
            user, name,
        )  # fmt: skip
        await enter(request, user)
        return RedirectResponse(f"/{ui}/", 302)

    @app.get("/login/google")
    async def google_login(request: Request, ui: str = "en") -> Response:
        if not settings.with_google:
            raise Problem("Sign-in is not set up on this server.", 503)
        state = secrets.token_urlsafe(24)
        request.session["google"] = [state, ui if ui in view.UI else "en"]
        return RedirectResponse(google.sign_in_url(settings, state), 302)

    @app.get("/auth/google")
    async def google_callback(
        request: Request, code: str = "", state: str = "", error: str = ""
    ) -> Response:
        expected, ui = request.session.pop("google", ["", "en"])
        request.state.ui = ui
        if not expected or not hmac.compare_digest(expected.encode(), state.encode()):
            raise Problem("This sign-in has expired. Please try again.")
        if error:
            return RedirectResponse(f"/{ui}/sign-in", 302)
        try:
            person = await google.person(settings, code)
        except SignInError as problem:
            raise Problem(str(problem), 502) from problem
        user = await google_user(request.app.state.pool, person)
        if user is None:
            # Only the password proves that this account is theirs.
            return RedirectResponse(elsewhere(request, ui, "sign-in", person.email)["go"], 302)
        await enter(request, user)
        return RedirectResponse(f"/{ui}/", 302)

    async def google_user(pool: Any, person: google.Person) -> int | None:
        """Their account: known already, the one with the same email address, or a new one."""
        known = await pool.fetchval("SELECT id FROM users WHERE google = $1", person.id)
        if known is None and person.sure:
            known = await pool.fetchval(
                "UPDATE users SET google = $1 WHERE email = $2 AND google IS NULL RETURNING id",
                person.id, person.email,
            )  # fmt: skip
        if known is None:
            known = await pool.fetchval(
                """INSERT INTO users (id, login, email, google) VALUES ($1, $2, $2, $3)
                   ON CONFLICT DO NOTHING RETURNING id""",
                new_number(), person.email, person.id,
            )  # fmt: skip
        return known if known is None else int(known)

    def new_number() -> int:
        """Negative, so that it can never be the number of a GitHub account."""
        return -1 - secrets.randbits(62)

    async def enter(request: Request, user: int) -> None:
        # Only where the visitor was going stays.
        kept: dict[str, Any] = {
            k: request.session[k] for k in ("connect", "report") if k in request.session
        }
        request.session.clear()
        request.session.update(kept)
        request.session["user"] = user
        request.session["version"] = await request.app.state.pool.fetchval(
            "SELECT version FROM users WHERE id = $1", user
        )

    # --- Connecting an assistant with one click. See connect.py. ---------------------

    documents = connect.about_us(settings.base_url)

    @app.get("/.well-known/oauth-protected-resource")
    @app.get("/.well-known/oauth-protected-resource/mcp")
    async def about_resource() -> dict[str, Any]:
        return documents["resource"]

    @app.get("/.well-known/oauth-authorization-server")
    async def about_server() -> dict[str, Any]:
        return documents["server"]

    async def for_program(answer: Awaitable[dict[str, Any]], status: int = 200) -> Response:
        try:
            return JSONResponse(await answer, status)
        except connect.Refused as error:
            told = {"error": error.name, "error_description": error.text}
            return JSONResponse(told, 400)
        except Problem as error:
            told = {"error": "invalid_request", "error_description": error.message}
            return JSONResponse(told, error.status)

    @app.post("/oauth/register")
    async def register_assistant(request: Request) -> Response:
        async def answer() -> dict[str, Any]:
            return connector.register(await body(request, BODY_LIMIT))

        return await for_program(answer(), 201)

    @app.post("/oauth/token")
    async def exchange(request: Request) -> Response:
        async def answer() -> dict[str, Any]:
            return await connector.token(request.app.state.pool, await body(request, BODY_LIMIT))

        return await for_program(answer())

    def wish_of(query: str, ui: str) -> connect.Request:
        try:
            return connector.read(query)
        except (connect.NotValid, connect.Refused):
            raise says(ui, "con_over") from None

    def waiting_wish(request: Request) -> str:
        """The wish that brought this visitor here, unless that was long ago."""
        query, since = request.session.get("connect", ["", 0])
        return str(query) if since > time.time() - 1800 else ""

    @app.get("/oauth/authorize")
    async def authorize(request: Request, user: Visitor) -> Response:
        ui = request.state.ui = browser_language(request)
        try:
            connector.read(request.url.query)
        except connect.Refused as error:
            return RedirectResponse(error.text, 302)
        except connect.NotValid:
            raise says(ui, "con_over") from None
        if not (user or settings.can_sign_in):
            raise Problem("Sign-in is not set up on this server.", 503)
        request.session["connect"] = [request.url.query, int(time.time())]
        return RedirectResponse(f"/{ui}/{'connect' if user else 'sign-in'}", 302)

    @app.get("/{ui}/connect")
    async def connect_page(request: Request, ui: Ui, user: Visitor) -> Response:
        if not (query := waiting_wish(request)):
            raise says(ui, "con_over")
        if not user:
            return RedirectResponse(f"/{ui}/sign-in", 302)
        host = await request.app.state.pool.fetchval(
            "SELECT host FROM runs WHERE user_id = $1 ORDER BY created_at DESC LIMIT 1", user["id"]
        )
        return page(ui, "connect.html", user, path="connect", wish=wish_of(query, ui),
                    query=query, host=host or "")  # fmt: skip

    @app.post("/api/connect")
    async def allow(request: Request, user: Member) -> dict[str, str]:
        wanted = await fields(request, Allow)
        new_tokens.check(user["id"])
        # From the page and not from the cookie: another tab may have started a newer wish,
        # and the user has to get exactly what this page showed.
        wish = wish_of(wanted.request, wanted.ui)
        host = await allowed_host(wanted.host)
        go = await connector.allow(
            request.app.state.pool, wish, user["id"], host, remote.MOST_TOKENS
        )  # fmt: skip
        if not go:
            raise too_many_tokens()
        request.session.pop("connect", None)
        return {"go": go}

    def too_many_tokens() -> Problem:
        return Problem(f"You can have {remote.MOST_TOKENS} tokens. Delete one first.")

    async def allowed_host(name: str) -> str:
        """The one website of a new token."""
        name = name.strip()
        host, port = site_of(name if "://" in name else f"https://{name}")
        try:
            await resolve(host, port, settings.allow_private)
        except NotAllowed as error:
            raise Problem(str(error)) from error
        return host

    @app.get("/{ui}/{name}")
    async def account_page(request: Request, ui: Ui, name: str, user: Visitor) -> Response:
        """Sign in, register, and the two pages that ask for the code from the email."""
        if name not in ("sign-in", "register", "forgot", "confirm", "reset", "change"):
            raise HTTPException(404)
        if name == "change" and settings.can_mail:
            pass  # Its link also works for somebody who is signed in, or on another device.
        elif user or not (settings.can_mail or (settings.can_sign_in and name == "sign-in")):
            return RedirectResponse(f"/{ui}/", 302)
        email, note = "", "con_note" if waiting_wish(request) else ""
        if name in ("sign-in", "register") and (about := request.session.get("about")):
            # They came here because this address has an account already, or has none yet.
            if about[0] == name:
                email, note = about[1], "known_account" if name == "sign-in" else "no_account"
            del request.session["about"]
        if name in ("confirm", "reset"):
            email = await request.app.state.pool.fetchval(
                "SELECT email FROM codes WHERE id = $1 AND page = $2 AND expires_at > now()",
                request.session.get("code", ""), name,
            )  # fmt: skip
            if not email:
                return RedirectResponse(
                    f"/{ui}/{'register' if name == 'confirm' else 'forgot'}", 302
                )
        return page(ui, "account.html", user, path=name, email=email, note=note,
                    minutes=accounts.MINUTES, shortest=accounts.SHORTEST,
                    longest=accounts.LONGEST)  # fmt: skip

    def says(ui: str, key: str, status: int = 400, **values: object) -> Problem:
        return Problem(view.translator(ui if ui in view.UI else "en")(key, **values), status)

    def address(wanted: Forgot | SignIn) -> str:
        if not settings.can_mail:
            raise HTTPException(404)
        if email := accounts.clean_email(wanted.email):
            return email
        raise says(wanted.ui, "bad_email")

    async def new_password(wanted: Register | Reset | Change, email: str) -> str:
        if not accounts.SHORTEST <= len(wanted.password) <= accounts.LONGEST:
            raise says(wanted.ui, "bad_password", shortest=accounts.SHORTEST,
                       longest=accounts.LONGEST)  # fmt: skip
        if not accounts.strong(wanted.password):
            raise says(wanted.ui, "password_rules")
        if wanted.password.lower() == email:
            raise says(wanted.ui, "weak_password")
        if wanted.password != wanted.again:
            raise says(wanted.ui, "not_the_same")
        all_guesses.check(0)
        return await accounts.hash_password(wanted.password)

    def may_mail(request: Request, email: str) -> None:
        mails.check(email)
        # Set by the network in front of this server, which replaces what a visitor sends.
        network = "x-vercel-forwarded-for" if settings.on_demand else "cf-connecting-ip"
        if visitor_ip := request.headers.get(network):
            mails_from.check(visitor_ip)
        all_mails.check(0)

    async def mail(ui: str, to: str, code: str = "", link: str = "") -> None:
        """An email with a code to type, or with a link to a page for a new password."""
        t = view.translator(ui)
        minutes = accounts.MINUTES
        if code:
            subject, heading = t("mail_subject", code=code), t("mail_heading")
            first, rest = t("mail_use"), [t("mail_expires", minutes=minutes), t("mail_ignore")]
            text = "\n\n".join([t("mail_code", code=code), first, *rest])
        else:
            subject = heading = t("mail_change_subject")
            first, rest = t("mail_change"), [t("mail_link", minutes=minutes), t("mail_ignore")]
            text = "\n\n".join([first, link, *rest])
        html = pages.get_template("mail.html").render(
            ui=ui, subject=subject, heading=heading, first=first, rest=rest, code=code, link=link,
            button=t("reset_title"), home=f"{settings.base_url}/{ui}/",
            logo=f"{settings.base_url}/static/logo.png",
            sign=view.SIGNS["hi" if ui == "en" else ui],
        )  # fmt: skip
        try:
            await accounts.send(settings, to, subject, text, html)
        except accounts.MailError:
            raise says(ui, "mail_failed", 502) from None

    async def remember(
        pool: Any, request_id: str, kind: str, where: str, email: str, password: str | None,
        code: str,
    ) -> None:  # fmt: skip
        await pool.execute(
            """INSERT INTO codes (id, kind, page, email, password, code, expires_at)
               VALUES ($1, $2, $3, $4, $5, $6, now() + make_interval(mins => $7))""",
            request_id, kind, where, email, password, code, accounts.MINUTES,
        )  # fmt: skip

    async def ask_code(
        request: Request, ui: str, kind: str, where: str, email: str, password: str | None = None
    ) -> dict[str, str]:
        ui = ui if ui in view.UI else "en"
        request_id, code = secrets.token_urlsafe(24), accounts.new_code()
        sealed = accounts.seal(settings, request_id, code)
        await remember(request.app.state.pool, request_id, kind, where, email, password, sealed)
        await mail(ui, email, code=code)
        request.session["code"] = request_id
        return {"go": f"/{ui}/{where}"}

    async def use_code(request: Request, wanted: Code, where: str) -> Any:
        """The request this code belongs to. Each code works once and allows a few tries."""
        pool, request_id = request.app.state.pool, request.session.get("code", "")
        row = await pool.fetchrow(
            """UPDATE codes SET tries = tries + 1
               WHERE id = $1 AND page = $2 AND tries < $3 AND expires_at > now() RETURNING *""",
            request_id, where, accounts.TRIES,
        )  # fmt: skip
        if not row:
            raise says(wanted.ui, "code_over")
        made = accounts.seal(settings, request_id, re.sub(r"\s", "", wanted.code))
        if not hmac.compare_digest(made, row["code"]):
            raise says(wanted.ui, "code_wrong")
        return row

    async def finish_code(connection: Any, wanted: Code, row: Any) -> None:
        if not await connection.fetchval("DELETE FROM codes WHERE id = $1 RETURNING 1", row["id"]):
            raise says(wanted.ui, "code_over")

    @app.post("/api/register")
    async def register(request: Request) -> dict[str, str]:
        wanted = await fields(request, Register)
        email = address(wanted)
        password = await new_password(wanted, email)
        may_mail(request, email)
        if await has_account(request, email):
            return elsewhere(request, wanted.ui, "sign-in", email)
        return await ask_code(request, wanted.ui, "register", "confirm", email, password)

    async def has_account(request: Request, email: str) -> bool:
        return bool(
            await request.app.state.pool.fetchval("SELECT 1 FROM users WHERE email = $1", email)
        )

    def elsewhere(request: Request, ui: str, name: str, email: str) -> dict[str, str]:
        """To the page that fits this address. It explains why, with the address filled in.

        This tells who has an account. That was chosen because it is what people expect. The
        limits for emails also apply here, so nobody can try many addresses.
        """
        request.session["about"] = [name, email]
        return {"go": f"/{ui if ui in view.UI else 'en'}/{name}"}

    @app.post("/api/forgot")
    async def forgot(request: Request) -> dict[str, str]:
        wanted = await fields(request, Forgot)
        email = address(wanted)
        may_mail(request, email)
        if not await has_account(request, email):
            return elsewhere(request, wanted.ui, "register", email)
        return await ask_code(request, wanted.ui, "reset", "reset", email)

    @app.post("/api/password-link")
    async def password_link(request: Request, user: Member) -> dict[str, str]:
        """Emails the signed-in owner of an account a link to choose a new password."""
        wanted = await fields(request, Again)
        if not (settings.can_mail and user["email"]):
            raise HTTPException(404)
        may_mail(request, user["email"])
        ui, key = wanted.ui if wanted.ui in view.UI else "en", secrets.token_urlsafe(24)
        # Only the seal is stored. The key is behind a # so that no server log contains it.
        sealed = accounts.seal(settings, "link", key)
        await remember(
            request.app.state.pool, sealed, "reset", "change", user["email"], None, ""
        )  # fmt: skip
        await mail(ui, user["email"], link=f"{settings.base_url}/{ui}/change#{key}")
        t = view.translator(ui)
        return {"text": t("change_sent", email=user["email"], minutes=accounts.MINUTES)}

    @app.post("/api/change")
    async def change_password(request: Request) -> dict[str, str]:
        wanted = await fields(request, Change)
        pool, sealed = request.app.state.pool, accounts.seal(settings, "link", wanted.key)
        email = await pool.fetchval(
            "SELECT email FROM codes WHERE id = $1 AND page = 'change' AND expires_at > now()",
            sealed,
        )
        if not email:
            raise says(wanted.ui, "link_over")
        password = await new_password(wanted, email)
        async with pool.acquire() as connection, connection.transaction():
            # Every open link and code of this account ends here.
            used = await connection.fetch("DELETE FROM codes WHERE email = $1 RETURNING id", email)
            if sealed not in [row["id"] for row in used]:
                raise says(wanted.ui, "link_over")
            user = await connection.fetchval(
                """UPDATE users SET password = $2, version = version + 1
                   WHERE email = $1 RETURNING id""",
                email, password,
            )  # fmt: skip
            await connection.execute("DELETE FROM tokens WHERE user_id = $1", user)
        if user is None:
            raise says(wanted.ui, "link_over")
        await enter(request, user)
        return {"go": f"/{wanted.ui if wanted.ui in view.UI else 'en'}/account"}

    @app.post("/api/code-again")
    async def code_again(request: Request) -> dict[str, str]:
        wanted = await fields(request, Again)
        old = await request.app.state.pool.fetchrow(
            "SELECT * FROM codes WHERE id = $1 AND expires_at > now()",
            request.session.get("code", ""),
        )
        if not old:
            raise says(wanted.ui, "code_over")
        may_mail(request, old["email"])
        done = await ask_code(
            request, wanted.ui, old["kind"], old["page"], old["email"], old["password"]
        )
        await request.app.state.pool.execute("DELETE FROM codes WHERE id = $1", old["id"])
        return done

    @app.post("/api/confirm")
    async def confirm(request: Request) -> dict[str, str]:
        wanted = await fields(request, Code)
        row = await use_code(request, wanted, "confirm")
        user = new_number()
        async with request.app.state.pool.acquire() as connection, connection.transaction():
            await finish_code(connection, wanted, row)
            made = await connection.fetchval(
                """INSERT INTO users (id, login, email, password) VALUES ($1, $2, $2, $3)
                   ON CONFLICT (email) DO NOTHING RETURNING 1""",
                user, row["email"], row["password"],
            )  # fmt: skip
        if not made:
            raise says(wanted.ui, "code_over")
        await enter(request, user)
        return {"go": f"/{wanted.ui if wanted.ui in view.UI else 'en'}/"}

    @app.post("/api/reset")
    async def reset(request: Request) -> dict[str, str]:
        wanted = await fields(request, Reset)
        pool = request.app.state.pool
        email = await pool.fetchval(
            "SELECT email FROM codes WHERE id = $1", request.session.get("code", "")
        )
        # Before the code is used up, so that a typing mistake does not cost a try.
        password = await new_password(wanted, email or "")
        row = await use_code(request, wanted, "reset")
        async with pool.acquire() as connection, connection.transaction():
            await finish_code(connection, wanted, row)
            user = await connection.fetchval(
                """UPDATE users SET password = $2, version = version + 1
                   WHERE email = $1 RETURNING id""",
                row["email"], password,
            )  # fmt: skip
            await connection.execute("DELETE FROM tokens WHERE user_id = $1", user)
        if user is None:
            raise says(wanted.ui, "code_over")
        await enter(request, user)
        return {"go": f"/{wanted.ui if wanted.ui in view.UI else 'en'}/"}

    @app.post("/api/sign-in")
    async def sign_in(request: Request) -> dict[str, str]:
        wanted = await fields(request, SignIn)
        email = address(wanted)
        guesses.check(email)
        all_guesses.check(0)
        user = await request.app.state.pool.fetchrow(
            "SELECT id, password FROM users WHERE email = $1", email
        )
        if not await accounts.password_fits(wanted.password, user and user["password"]):
            raise says(wanted.ui, "sign_in_wrong", 401)
        await enter(request, user["id"])
        return {"go": f"/{wanted.ui if wanted.ui in view.UI else 'en'}/"}

    @app.post("/api/sign-out")
    async def sign_out(request: Request) -> dict[str, str]:
        request.session.clear()
        return {"go": "/"}

    # --- Checks --------------------------------------------------------------------

    @app.post("/api/models")
    async def models(request: Request, user: Member) -> dict[str, Any]:
        """The models this key can use today, straight from the AI company."""
        model_lists.check(user["id"])
        choice = ai_choice(await fields(request, AiFields))
        try:
            found = await asyncio.to_thread(lambda: choice.open(1).models())
        except AiError as error:
            raise Problem(str(error)) from None
        suggested = ONLINE[choice.provider].suggested
        return {"models": found, "suggested": [m for m in found if m in suggested]}

    async def begin(
        user: int, url: str, wanted: list[str], *, pages: int | None = None, explore: bool = False,
        choice: AiChoice | None = None, only: str = "",
    ) -> str:  # fmt: skip
        """Put a check in the queue, within all limits. "only" is the one host it may open."""
        pool = app.state.pool
        host, port = site_of(url)
        languages = list(dict.fromkeys(wanted))
        if not set(languages) <= set(LANGUAGES) - {"en"}:
            raise Problem("Choose languages from the list.")
        own = await confirmed(pool, user, host)
        allowed = limits.owner_languages if own else limits.languages
        if len(languages) > allowed:
            raise Problem(f"Choose at most {allowed} languages for this website.")
        try:
            await resolve(host, port, settings.allow_private)
        except NotAllowed as error:
            raise Problem(str(error)) from error
        if await db.megabytes(pool) > limits.database_megabytes:
            raise Problem("The storage is full at the moment. Please try again later.", 503)
        if choice:
            model_lists.check(user)
            try:
                await asyncio.to_thread(lambda: try_out(choice.open(2)))
            except AiError as error:
                raise Problem(str(error)) from None
        most_pages = limits.owner_pages if own else limits.pages
        run_id = secrets.token_urlsafe(12)
        async with pool.acquire() as connection, connection.transaction():
            # One at a time, so that quick clicks cannot get around the limits.
            await connection.execute("SELECT pg_advisory_xact_lock(7201)")
            counts = await connection.fetchrow(
                """SELECT count(*) FILTER (WHERE user_id = $1 AND label = '') AS mine,
                          count(*) FILTER (WHERE host = $2 AND label = '') AS site,
                          count(*) FILTER (WHERE status IN ('waiting', 'running')
                              AND (NOT $3 OR coalesce(seen_at, created_at)
                                  > now() - interval '15 minutes')) AS open
                   FROM runs WHERE created_at > now() - interval '1 day'""",
                user, host, settings.on_demand,  # Nobody works on a page that was closed.
            )  # fmt: skip
            if counts["mine"] >= limits.runs_per_day:
                raise Problem(f"You can start {limits.runs_per_day} checks a day.", 429)
            if not own and counts["site"] >= limits.host_per_day:
                raise Problem("This website was already checked often today.", 429)
            if counts["open"] >= limits.waiting:
                raise Problem("Many checks are waiting. Please try again later.", 503)
            if (most := limits.hours_per_month) and await db.hours_used(connection) >= most:
                raise Problem(USED_UP, 503)
            await connection.execute(
                "INSERT INTO runs (id, user_id, url, host, settings) VALUES ($1, $2, $3, $4, $5)",
                run_id, user, url, host,
                {
                    "languages": languages, "source": "en",
                    "pages": min(pages or most_pages, most_pages),
                    "explore": own and explore,
                    "ai": f"{choice.provider}:{choice.model}" if choice else "", "only": only,
                },
            )  # fmt: skip
            if choice and not settings.on_demand:
                app.state.worker.keys[run_id] = choice
        app.state.worker.wake.set()
        return run_id

    @app.post("/api/runs")
    async def start(request: Request, response: Response, user: Member) -> dict[str, str]:
        wanted = await fields(request, NewRun)
        choice = ai_choice(wanted.ai) if wanted.ai else None
        run_id = await begin(
            user["id"], wanted.url, wanted.languages, explore=wanted.explore, choice=choice
        )
        if choice and settings.on_demand:
            # The next request may reach another copy of this program, so the key cannot wait
            # in memory. It goes back to the visitor's browser, which cannot read it.
            text = json.dumps([choice.provider, choice.model, choice.key]).encode()
            response.set_cookie(
                "ai", locked.encrypt(text).decode(), max_age=3600, path=f"/api/runs/{run_id}/work",
                secure=settings.https, httponly=True, samesite="strict",
            )  # fmt: skip
        return {"id": run_id}

    # --- AI assistants over the internet. See remote.py. ----------------------------

    async def assistant_begins(
        who: remote.Assistant, url: str, languages: list[str], pages: int
    ) -> str:
        try:
            if site_of(url)[0] != who.host:
                raise Problem(
                    f"This token is only for {who.host}. The user can make another one under "
                    "My account."
                )
            return await begin(who.user, url, languages, pages=pages, only=who.host)
        except Problem as error:
            raise ToolError(str(error)) from error

    async def assistant_waits(run_id: str) -> None:
        if settings.on_demand:
            return await app.state.worker.turn(run_id, ASSISTANT_TURN)  # type: ignore[no-any-return]
        for _ in range(ASSISTANT_TURN * 2):
            status = await app.state.pool.fetchval("SELECT status FROM runs WHERE id = $1", run_id)
            if status not in ("waiting", "running"):
                return
            await asyncio.sleep(0.5)

    class ForAssistants:
        async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
            await app.state.remote(scope, receive, send)

    app.router.routes.append(Route("/mcp", ForAssistants(), methods=["GET", "POST", "DELETE"]))

    @app.post("/api/tokens")
    async def new_token(request: Request, user: Member) -> dict[str, str]:
        new_tokens.check(user["id"])
        host = await allowed_host((await fields(request, Host)).host)
        token = remote.new_token()
        if not await request.app.state.pool.fetchval(
            """INSERT INTO tokens (id, user_id, hash, host) SELECT $1, $2::bigint, $3, $4
               WHERE (SELECT count(*) FROM tokens WHERE user_id = $2::bigint) < $5 RETURNING 1""",
            secrets.token_urlsafe(9), user["id"], remote.digest(token), host, remote.MOST_TOKENS,
        ):  # fmt: skip
            raise too_many_tokens()
        return {
            "token": token,
            "command": "claude mcp add --transport http bharatready "
            f'{settings.base_url}/mcp --header "Authorization: Bearer {token}"',
        }

    @app.post("/api/tokens/{token_id}/delete")
    async def delete_token(request: Request, token_id: str, user: Member) -> dict[str, str]:
        await request.app.state.pool.execute(
            "DELETE FROM tokens WHERE id = $1 AND user_id = $2", token_id, user["id"]
        )
        return {}

    @app.post("/api/runs/{run_id}/work")
    async def work(
        request: Request, response: Response, run_id: str, user: Member
    ) -> dict[str, str]:
        """Lets the check go on for as long as one request may take."""
        run = await readable(request, run_id, user)
        if not settings.on_demand or run["user_id"] != user["id"]:
            raise HTTPException(404)
        worker = request.app.state.worker
        with suppress(InvalidToken, ValueError):
            text = locked.decrypt(request.cookies.get("ai", "").encode(), ttl=3600)
            worker.keys[run_id] = AiChoice(*json.loads(text))
        try:
            await worker.turn(run_id, TURN)
        finally:
            worker.keys.pop(run_id, None)
        status = await worker.pool.fetchval("SELECT status FROM runs WHERE id = $1", run_id)
        if status not in ("waiting", "running"):
            response.delete_cookie(
                "ai", path=request.url.path, secure=settings.https, httponly=True, samesite="strict"
            )
        return {}

    async def change(request: Request, user: Any, run_id: str, sql: str, *values: Any) -> None:
        if not await request.app.state.pool.fetchval(
            f"{sql} WHERE id = $1 AND user_id = $2 RETURNING 1", run_id, user["id"], *values
        ):
            raise HTTPException(404)

    @app.post("/api/runs/{run_id}/share")
    async def share(request: Request, run_id: str, user: Member) -> dict[str, str]:
        wanted = await fields(request, Sharing)
        await change(request, user, run_id, "UPDATE runs SET public = $3", wanted.public)
        return {}

    @app.post("/api/runs/{run_id}/delete")
    async def delete(request: Request, run_id: str, user: Member) -> dict[str, str]:
        await change(request, user, run_id, "DELETE FROM runs")
        request.app.state.worker.keys.pop(run_id, None)
        return {"go": "/en/runs"}

    @app.post("/api/account/delete")
    async def delete_account(request: Request, user: Member) -> dict[str, str]:
        await request.app.state.pool.execute("DELETE FROM users WHERE id = $1", user["id"])
        request.session.clear()
        return {"go": "/"}

    @app.post("/api/sites")
    async def confirm_site(request: Request, user: Member) -> dict[str, str]:
        confirmations.check(user["id"])
        host = (await fields(request, Host)).host.strip().lower()
        if not re.fullmatch(r"[a-z0-9.-]+(:\d+)?", host):
            raise Problem("Write only the name, such as example.in")
        scheme = "http" if host in settings.allow_private else "https"
        text = b""
        async with GuardProxy(1, settings.allow_private) as proxy:
            try:
                async with (
                    httpx2.AsyncClient(proxy=proxy.url, timeout=20, trust_env=False) as client,
                    # No redirects: the file has to be on this very site.
                    client.stream(
                        "GET", f"{scheme}://{host}/.well-known/bharatready.txt"
                    ) as answer,
                ):
                    if answer.status_code == 200:
                        async for part in answer.aiter_bytes():
                            text += part
                            if len(text) > 1000:
                                break
            except (httpx2.HTTPError, httpx2.InvalidURL) as error:
                raise Problem(f"{host} could not be opened.") from error
        if text.decode("utf-8", "replace").strip() != proof(user["id"]):
            raise Problem("The file was not found there, or it has another text in it.")
        await request.app.state.pool.execute(
            """INSERT INTO sites (user_id, host) VALUES ($1, $2)
               ON CONFLICT (user_id, host) DO UPDATE SET verified_at = now()""",
            user["id"], host.split(":")[0],
        )  # fmt: skip
        return {}

    # --- Reports from the GitHub Action ----------------------------------------------

    @app.post("/api/reports")
    async def upload(request: Request) -> dict[str, str]:
        pool = request.app.state.pool
        token = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        try:
            sender = await tokens.check(token)
        except SignInError as error:
            raise Problem(str(error), 401) from error
        if not await pool.fetchval("SELECT 1 FROM users WHERE id = $1", sender.owner):
            raise Problem("The owner of this repository has not signed in here yet.", 403)
        today = await pool.fetchval(
            """SELECT count(*) FROM runs WHERE user_id = $1 AND label <> ''
               AND created_at > now() - interval '1 day'""",
            sender.owner,
        )
        if today >= limits.uploads_per_day:
            raise Problem("Too many reports today.", 429)
        if await db.megabytes(pool) > limits.database_megabytes:
            raise Problem("The storage is full at the moment.", 503)
        try:
            report = Report.model_validate(json.loads(await body(request, REPORT_LIMIT)))
        except ValueError:
            raise Problem("This is not a BharatReady report.", 422) from None
        for issue in report.issues:
            # The pictures stay with the Action's own report.
            issue.screenshot = None
            if issue.fix:
                issue.fix.screenshot = None
        run_id = secrets.token_urlsafe(12)
        await pool.execute(
            """INSERT INTO runs (id, user_id, url, host, label, link, status, worker)
               VALUES ($1, $2, $3, $4, $5, $6, 'running', 'upload')""",
            run_id, sender.owner, report.url[:500], (urlsplit(report.url).hostname or "")[:253],
            sender.label, sender.link,
        )  # fmt: skip
        await finish(pool, run_id, report, "upload")
        return {"url": f"{settings.base_url}/en/runs/{run_id}"}

    return app
