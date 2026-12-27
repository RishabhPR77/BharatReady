"""Connecting an AI assistant with one click: OAuth 2.1 with PKCE, for the server at /mcp.

The assistant sends its user to /oauth/authorize. The user signs in here, names one website and
allows it. The assistant gets a code through the user's browser and exchanges it, with a secret
that only the assistant knows, for a token. The token lasts an hour and is renewed each time
with a new secret. A connection is one row in the tokens table, next to the tokens that people
make by hand, so both are listed, limited and deleted in the same way.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

from itsdangerous import BadSignature, URLSafeSerializer

from bharatready_web.remote import digest, new_token

TOKEN_SECONDS = 3600
CODE_MINUTES = 5
# Two parts of one assistant may renew at the same moment. Only a later use of an old secret
# means that somebody has copied it.
GRACE = "60 seconds"
LONGEST_REQUEST = 2200  # It waits in the sign-in cookie, and browsers allow 4096 for that.
LOCAL = ("localhost", "127.0.0.1", "::1")
# Editors that open themselves with an address of their own.
EDITORS = ("cursor", "vscode", "vscode-insiders")
_ADDRESS = re.compile(r"[a-z][a-z0-9+.-]*://[\w\-.~:/?\[\]!$&'()*+,;=%]+", re.ASCII)
_SECRET = re.compile(r"[\w\-.~]{43,128}", re.ASCII)


class Refused(Exception):
    """An error with a name from the OAuth standard, for the assistant."""

    def __init__(self, name: str, text: str) -> None:
        super().__init__(text)
        self.name, self.text = name, text


class NotValid(Exception):
    """A request that must not be answered with a redirect, because its address is not proven."""


@dataclass(frozen=True)
class Request:
    """A checked wish to connect."""

    client: str
    name: str  # what the assistant calls itself, which proves nothing
    back: str
    state: str
    challenge: str
    issuer: str

    @property
    def local(self) -> bool:
        return urlsplit(self.back).hostname in LOCAL

    @property
    def place(self) -> str:
        """Where the answer goes. This is what the user has to recognize."""
        parts = urlsplit(self.back)
        return parts.hostname or "" if parts.scheme in ("http", "https") else parts.scheme

    def answer(self, **values: str) -> str:
        values |= {"state": self.state} if self.state else {}
        joint = "&" if urlsplit(self.back).query else "?"
        return f"{self.back}{joint}{urlencode(values | {'iss': self.issuer})}"

    @property
    def cancel(self) -> str:
        return self.answer(error="access_denied")


def good_address(address: object) -> bool:
    if not isinstance(address, str) or len(address) > 300 or not _ADDRESS.fullmatch(address):
        return False
    try:
        parts = urlsplit(address)
        _ = parts.port
    except ValueError:
        return False
    if parts.scheme == "http":
        return parts.hostname in LOCAL
    return bool(parts.hostname) and parts.scheme in ("https", *EDITORS)


def same_address(known: str, given: str) -> bool:
    """Exactly the same, except that a program on the user's computer may take any free port."""
    if known == given:
        return True
    a, b = urlsplit(known), urlsplit(given)
    return (
        a.scheme == b.scheme == "http" and a.hostname in LOCAL
        and (a.hostname, a.path, a.query) == (b.hostname, b.path, b.query)
    )  # fmt: skip


def about_us(base_url: str) -> dict[str, dict[str, Any]]:
    """The two documents that tell an assistant how to connect."""
    return {
        "resource": {
            "resource": f"{base_url}/mcp",
            "resource_name": "BharatReady",
            "authorization_servers": [base_url],
            "bearer_methods_supported": ["header"],
        },
        "server": {
            "issuer": base_url,
            "authorization_endpoint": f"{base_url}/oauth/authorize",
            "token_endpoint": f"{base_url}/oauth/token",
            "registration_endpoint": f"{base_url}/oauth/register",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none"],
            "authorization_response_iss_parameter_supported": True,
        },
    }


class Connector:
    def __init__(self, secret: str, base_url: str) -> None:
        self.base_url = base_url
        self.sign = URLSafeSerializer(secret, salt="assistant")

    def register(self, data: bytes) -> dict[str, Any]:
        """An assistant introduces itself. Nothing is stored: its number holds what it said,
        signed, so that nobody can fill the database with made-up assistants."""
        try:
            given = json.loads(data)
            name, addresses = given.get("client_name") or "", given["redirect_uris"]
        except (ValueError, KeyError, AttributeError, RecursionError):
            raise Refused("invalid_client_metadata", "redirect_uris is missing.") from None
        if not isinstance(name, str):
            raise Refused("invalid_client_metadata", "client_name must be a text.")
        if (
            not isinstance(addresses, list) or not 1 <= len(addresses) <= 10
            or not all(good_address(a) for a in addresses) or len("".join(addresses)) > 800
        ):  # fmt: skip
            raise Refused("invalid_redirect_uri", "Use https, or http on this computer.")
        name = " ".join("".join(c if c.isprintable() else " " for c in name).split())[:50]
        return {
            "client_id": self.sign.dumps([name, addresses]),
            "client_name": name,
            "redirect_uris": addresses,
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        }

    def read(self, query: str) -> Request:
        """Check a wish to connect. It comes from the open internet each time."""
        pairs = parse_qsl(query[: LONGEST_REQUEST + 1], keep_blank_values=True)
        given = dict(pairs)
        if len(query) > LONGEST_REQUEST or len(given) != len(pairs):
            raise NotValid
        try:
            name, known = self.sign.loads(given.get("client_id", ""))
        except BadSignature:
            raise NotValid from None
        back = given.get("redirect_uri", known[0] if len(known) == 1 else "")
        if not good_address(back) or not any(same_address(k, back) for k in known):
            raise NotValid
        wish = Request(
            client=digest(given["client_id"]), name=name, back=back, state=given.get("state", ""),
            challenge=given.get("code_challenge", ""), issuer=self.base_url,
        )  # fmt: skip
        error = None
        if given.get("response_type") != "code":
            error = "unsupported_response_type"
        elif given.get("code_challenge_method") != "S256" or not _SECRET.fullmatch(wish.challenge):
            error = "invalid_request"
        elif not self.ours(given):
            error = "invalid_target"
        if error:
            raise Refused(error, wish.answer(error=error))
        return wish

    def ours(self, given: dict[str, str]) -> bool:
        """A token for another server must not come from here."""
        return given.get("resource", "").rstrip("/") in ("", self.base_url, f"{self.base_url}/mcp")

    async def allow(self, pool: Any, wish: Request, user: int, host: str, most: int) -> str | None:
        """The address with the code, or None if this user has too many connections."""
        await pool.execute(
            f"""DELETE FROM tokens WHERE user_id = $1 AND code IS NOT NULL AND renew IS NULL
                AND created_at < now() - interval '{CODE_MINUTES} minutes'""",
            user,
        )
        code = secrets.token_urlsafe(32)
        made = await pool.fetchval(
            """INSERT INTO tokens (id, user_id, hash, host, app, client, back, challenge, code)
               SELECT $1, $2::bigint, $3, $4, $5, $6, $7, $8, $9
               WHERE (SELECT count(*) FROM tokens WHERE user_id = $2::bigint) < $10 RETURNING 1""",
            secrets.token_urlsafe(9), user, digest(new_token()), host, wish.name or wish.place,
            wish.client, wish.back, wish.challenge, digest(code), most,
        )  # fmt: skip
        return wish.answer(code=code) if made else None

    async def token(self, pool: Any, data: bytes) -> dict[str, Any]:
        """Exchange a code, or renew a token."""
        try:
            pairs = parse_qsl(data.decode(), keep_blank_values=True, max_num_fields=30)
        except ValueError:
            raise Refused("invalid_request", "This is not a form.") from None
        given = dict(pairs)
        if len(given) != len(pairs):
            raise Refused("invalid_request", "A field is there twice.")
        if not self.ours(given):
            raise Refused("invalid_target", "This server gives tokens only for itself.")
        client = digest(given.get("client_id", ""))
        access, renew = new_token(), f"brr_{secrets.token_urlsafe(32)}"
        fresh = f"""hash = $1, renew = $2, ends_at = now() + interval '{TOKEN_SECONDS} seconds',
                    renewed_at = now()"""
        kind = given.get("grant_type")
        if kind == "authorization_code":
            code, secret = digest(given.get("code", "")), given.get("code_verifier", "")
            made = base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest())
            row = await pool.fetchval(
                f"""UPDATE tokens SET {fresh}
                    WHERE code = $3 AND renew IS NULL AND client = $4 AND challenge = $5
                      AND back = coalesce($6, back)
                      AND created_at > now() - interval '{CODE_MINUTES} minutes' RETURNING 1""",
                digest(access), digest(renew), code, client, made.decode().rstrip("="),
                given.get("redirect_uri"),
            )  # fmt: skip
            if not row:
                # Used twice, or by somebody who does not know the secret: end the connection.
                await pool.execute("DELETE FROM tokens WHERE code = $1", code)
        elif kind == "refresh_token":
            old = digest(given.get("refresh_token", ""))
            row = await pool.fetchval(
                f"""UPDATE tokens SET {fresh}, renew_before = renew
                    WHERE renew = $3 AND client = $4 RETURNING 1""",
                digest(access), digest(renew), old, client,
            )  # fmt: skip
            if not row:
                await pool.execute(
                    f"""DELETE FROM tokens WHERE renew_before = $1
                        AND renewed_at < now() - interval '{GRACE}'""",
                    old,
                )
        else:
            raise Refused("unsupported_grant_type", "Use a code or a refresh token.")
        if not row:
            raise Refused("invalid_grant", "This connection has ended. Please connect again.")
        return {
            "access_token": access,
            "token_type": "Bearer",
            "expires_in": TOKEN_SECONDS,
            "refresh_token": renew,
        }
