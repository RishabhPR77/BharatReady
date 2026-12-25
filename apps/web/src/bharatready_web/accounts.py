"""Accounts with an email address: password hashes, confirmation codes and the emails.

A code belongs to the browser that asked for it. So nobody can register somebody else's
address and wait for them to confirm it: the owner's code only works in the other browser.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import re
import secrets
import unicodedata

import httpx2

from bharatready_web.config import Settings

SHORTEST, LONGEST = 10, 128
TRIES = 5
MINUTES = 15
_COST = {"n": 2**14, "r": 8, "p": 5, "dklen": 32}
# One at a time: each needs 16 MB, and the free server has little memory.
_one_at_a_time = asyncio.Semaphore(1)
_log = logging.getLogger("bharatready")


class MailError(Exception):
    pass


def clean_email(text: str) -> str | None:
    """The address in one spelling, or None if it cannot be one."""
    email = text.strip().lower()
    good = re.fullmatch(
        r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@(?:[a-z0-9-]{1,63}\.)+[a-z]{2,63}", email
    )
    return email if good and len(email) <= 254 else None


def strong(password: str) -> bool:
    """A capital letter, a small letter, a number and a special character. As in app.js."""
    kinds = {unicodedata.category(letter) for letter in password}
    return {"Lu", "Ll", "Nd"} <= kinds and any(kind[0] in "PS" for kind in kinds)


def _digest(password: str, salt: bytes) -> bytes:
    # The same letters can be typed as different characters, for example in Hindi.
    text = unicodedata.normalize("NFKC", password).encode()
    return hashlib.scrypt(text, salt=salt, **_COST)


async def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    async with _one_at_a_time:
        return f"{salt.hex()}:{(await asyncio.to_thread(_digest, password, salt)).hex()}"


async def password_fits(password: str, stored: str | None) -> bool:
    """Takes as long for an unknown account, so that the time does not give it away."""
    salt, _, digest = (stored or f"{'00' * 16}:").partition(":")
    async with _one_at_a_time:
        made = await asyncio.to_thread(_digest, password, bytes.fromhex(salt))
    return hmac.compare_digest(made.hex(), digest)


def new_code() -> str:
    return f"{secrets.randbelow(10**6):06}"


def seal(settings: Settings, request_id: str, code: str) -> str:
    """What is stored instead of the code."""
    text = f"code:{request_id}:{code}".encode()
    return hmac.new(settings.secret.encode(), text, hashlib.sha256).hexdigest()


async def send(settings: Settings, to: str, subject: str, text: str, html: str) -> None:
    """Send one email through Brevo."""
    message = {
        "sender": {"name": "BharatReady", "email": settings.mail_from},
        "to": [{"email": to}],
        "subject": subject,
        "textContent": text,
        "htmlContent": html,
    }
    try:
        # Only connecting is tried again, so nobody gets the same email twice.
        transport = httpx2.AsyncHTTPTransport(retries=3)
        async with httpx2.AsyncClient(timeout=20, transport=transport) as client:
            answer = await client.post(
                f"{settings.brevo_url}/v3/smtp/email",
                json=message,
                headers={"api-key": settings.brevo_key},
            )
    except httpx2.HTTPError as error:
        _log.warning("Brevo could not be reached: %s", type(error).__name__)
        raise MailError from None
    if answer.status_code not in (200, 201, 202):
        # Without the address and the key.
        _log.warning("Brevo refused an email: %s %s", answer.status_code, _reason(answer))
        raise MailError


def _reason(answer: httpx2.Response) -> str:
    try:
        return str(answer.json().get("code", ""))[:60]
    except (ValueError, AttributeError):
        return ""
