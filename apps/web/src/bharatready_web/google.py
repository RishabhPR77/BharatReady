"""Sign-in with Google. It only asks who somebody is, and keeps none of Google's tokens."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlencode

import httpx2
import jwt

from bharatready_web.accounts import clean_email
from bharatready_web.config import Settings
from bharatready_web.github import SignInError


@dataclass(frozen=True)
class Person:
    id: str
    email: str
    # Google runs this mailbox. For other addresses it only knows that they were confirmed
    # once, and an address can get a new owner.
    sure: bool


def _back(settings: Settings) -> str:
    return f"{settings.base_url}/auth/google"


def sign_in_url(settings: Settings, state: str) -> str:
    query = {
        "client_id": settings.google_id,
        "redirect_uri": _back(settings),
        "response_type": "code",
        "scope": "openid email",
        "state": state,
        "prompt": "select_account",
    }
    return f"{settings.google_url}/o/oauth2/v2/auth?{urlencode(query)}"


async def person(settings: Settings, code: str) -> Person:
    """The person who just signed in at Google."""
    try:
        async with httpx2.AsyncClient(timeout=20) as client:
            answer = await client.post(
                f"{settings.google_tokens}/token",
                data={
                    "client_id": settings.google_id,
                    "client_secret": settings.google_secret,
                    "code": code,
                    "redirect_uri": _back(settings),
                    "grant_type": "authorization_code",
                },
            )
        # It comes straight from Google over HTTPS, so its signature proves nothing more.
        claims = jwt.decode(
            answer.json()["id_token"],
            options={
                "verify_signature": False, "verify_aud": True, "verify_exp": True,
                "verify_iss": True, "require": ["sub", "aud", "exp", "iss"],
            },
            audience=settings.google_id,
            issuer=["https://accounts.google.com", "accounts.google.com"],
            leeway=60,
        )  # fmt: skip
        email = clean_email(str(claims["email"]))
        if not email or claims.get("email_verified") is not True:
            raise ValueError("no confirmed email address")
        sure = email.endswith("@gmail.com") or bool(claims.get("hd"))
        return Person(str(claims["sub"]), email, sure)
    except (httpx2.HTTPError, jwt.PyJWTError, KeyError, ValueError, TypeError) as error:
        raise SignInError("Google did not confirm the sign-in.") from error
