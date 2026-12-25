"""Sign-in with GitHub, and proof that an uploaded report comes from a GitHub Action.

Both only identify the account. The app asks for no access to anyone's code, and it does
not keep GitHub's token.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from urllib.parse import urlencode

import httpx2
import jwt

from bharatready_web.config import Settings


class SignInError(Exception):
    pass


def sign_in_url(settings: Settings, state: str) -> str:
    query = {
        "client_id": settings.github_id,
        "redirect_uri": f"{settings.base_url}/auth/callback",
        "state": state,
    }
    return f"{settings.github_url}/login/oauth/authorize?{urlencode(query)}"


async def account(settings: Settings, code: str) -> tuple[int, str]:
    """GitHub's number and name for the person who just signed in."""
    async with httpx2.AsyncClient(timeout=20, headers={"Accept": "application/json"}) as client:
        try:
            answer = await client.post(
                f"{settings.github_url}/login/oauth/access_token",
                data={
                    "client_id": settings.github_id,
                    "client_secret": settings.github_secret,
                    "code": code,
                    "redirect_uri": f"{settings.base_url}/auth/callback",
                },
            )
            token = answer.json()["access_token"]
            user = await client.get(
                f"{settings.github_api}/user", headers={"Authorization": f"Bearer {token}"}
            )
            user.raise_for_status()
            return int(user.json()["id"]), str(user.json()["login"])
        except (httpx2.HTTPError, KeyError, ValueError) as error:
            raise SignInError("GitHub did not confirm the sign-in.") from error


@dataclass(frozen=True)
class Upload:
    owner: int
    label: str
    link: str


class ActionTokens:
    """Checks the short-lived tokens that GitHub signs for each Action run.

    So a repository needs no password for this site that could leak.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.keys = jwt.PyJWKClient(f"{settings.github_tokens}/.well-known/jwks", timeout=15)

    async def check(self, token: str) -> Upload:
        try:
            key = await asyncio.to_thread(self.keys.get_signing_key_from_jwt, token)
            claims = jwt.decode(
                token,
                key.key,
                algorithms=["RS256"],
                # Tokens made for another service do not work here.
                audience=self.settings.base_url,
                issuer=self.settings.github_tokens,
                options={"require": ["exp", "iat", "aud", "iss", "repository_owner_id"]},
            )
            repository, run = str(claims["repository"]), int(claims["run_id"])
            if not re.fullmatch(r"[\w.-]+/[\w.-]+", repository):
                raise ValueError("bad repository name")
            ref = re.sub(r"^refs/(heads|tags|pull)/", "", str(claims.get("ref", "")))[:80]
            return Upload(
                int(claims["repository_owner_id"]),
                f"{repository} ({ref})",
                f"https://github.com/{repository}/actions/runs/{run}",
            )
        except (jwt.PyJWTError, KeyError, ValueError) as error:
            raise SignInError("This token is not valid here.") from error
