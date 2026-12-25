"""Settings, all from the environment, so nothing secret is in the code."""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Limits:
    # For sites the user has not proven to own.
    pages: int = 3
    languages: int = 3
    # For sites they have.
    owner_pages: int = 25
    owner_languages: int = 6
    runs_per_day: int = 10
    # Checks per day of one address by everybody, unless its owner starts them.
    host_per_day: int = 5
    # Work for everybody together in 30 days. Vercel allows 4 hours of processor time and
    # pauses all sites of the account after that, so stop well before. 0 means no limit.
    hours_per_month: float = 0
    waiting: int = 20
    uploads_per_day: int = 50
    ai_requests: int = 20
    megabytes: int = 100
    minutes: int = 40
    # Reports and pictures are deleted after this. The scores stay for the trend.
    keep_days: int = 30
    database_megabytes: int = 800


@dataclass(frozen=True)
class Settings:
    database_url: str
    base_url: str = "http://localhost:8000"
    secret: str = field(default_factory=lambda: secrets.token_urlsafe(32), repr=False)
    github_id: str = ""
    github_secret: str = field(default="", repr=False)
    github_url: str = "https://github.com"
    github_api: str = "https://api.github.com"
    github_tokens: str = "https://token.actions.githubusercontent.com"
    # Both are needed.
    google_id: str = ""
    google_secret: str = field(default="", repr=False)
    google_url: str = "https://accounts.google.com"
    google_tokens: str = "https://oauth2.googleapis.com"
    # Accounts with an email address. Both are needed.
    brevo_key: str = field(default="", repr=False)
    mail_from: str = ""
    brevo_url: str = "https://api.brevo.com"
    # Page views open at once. One fits in 512 MB of memory.
    concurrency: int = 1
    # "host:port" values that may be checked although they are private. For development.
    allow_private: frozenset[str] = frozenset()
    # The host only runs this program while it answers a request, as Vercel does. The page
    # that shows the progress then keeps asking until the check is finished.
    on_demand: bool = False
    limits: Limits = Limits()

    @property
    def can_mail(self) -> bool:
        return bool(self.brevo_key and self.mail_from)

    @property
    def with_google(self) -> bool:
        return bool(self.google_id and self.google_secret)

    @property
    def can_sign_in(self) -> bool:
        return bool(self.github_id or self.with_google or self.can_mail)

    @property
    def https(self) -> bool:
        return self.base_url.startswith("https://")


def from_environment() -> Settings:
    env = os.environ.get
    on_demand = bool(env("VERCEL"))
    vercel = env("VERCEL_PROJECT_PRODUCTION_URL")
    base = (
        env("BHARATREADY_BASE_URL")
        or (vercel and f"https://{vercel}")
        or env("RENDER_EXTERNAL_URL")
        or "http://localhost:8000"
    )
    secret = env("BHARATREADY_SECRET", "")
    if base.startswith("https://") and len(secret) < 32:
        raise SystemExit("Set BHARATREADY_SECRET to at least 32 random characters.")
    database = env("DATABASE_URL", "")
    if not database:
        raise SystemExit("Set DATABASE_URL to the address of a Postgres database.")
    return Settings(
        database_url=database,
        base_url=base.rstrip("/"),
        secret=secret or secrets.token_urlsafe(32),
        github_id=env("GITHUB_CLIENT_ID", ""),
        github_secret=env("GITHUB_CLIENT_SECRET", ""),
        google_id=env("GOOGLE_CLIENT_ID", "").strip(),
        google_secret=env("GOOGLE_CLIENT_SECRET", "").strip(),
        brevo_key=env("BREVO_API_KEY", "").strip(),
        mail_from=env("MAIL_FROM", "").strip(),
        concurrency=int(env("BHARATREADY_CONCURRENCY", "2" if on_demand else "1")),
        on_demand=on_demand,
        limits=Limits(
            hours_per_month=float(env("BHARATREADY_HOURS_PER_MONTH", "3" if on_demand else "0"))
        ),
        allow_private=frozenset(filter(None, env("BHARATREADY_ALLOW_PRIVATE", "").split(","))),
    )
