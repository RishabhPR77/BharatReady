"""Keeps the hosted browser on the public internet.

Visitors choose which address the server opens. Without this, they could make it read
private machines next to it. Checking the address first is not enough: a name can point
to a public address during the check and to a private one a second later. So all traffic
goes through this small proxy, which looks up the name once, checks the result and
connects to exactly that address. Redirects and every image pass through it too.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import re
import socket
from urllib.parse import urlsplit

PORTS = frozenset({80, 443})
# The browser sends local addresses to the proxy as well, and no traffic goes around it.
BROWSER_ARGS = (
    "--proxy-bypass-list=<-loopback>",
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
)
_HEAD_LIMIT = 64 * 1024


class NotAllowed(Exception):
    pass


def public_ip(ip: str) -> bool:
    address = ipaddress.ip_address(ip)
    return address.version == 4 and address.is_global and not address.is_multicast


async def resolve(host: str, port: int, allow: frozenset[str] = frozenset()) -> str:
    """The checked IP address to connect to. Only IPv4, which every public site has."""
    if port not in PORTS and f"{host}:{port}" not in allow:
        raise NotAllowed(f"Port {port} is not allowed.")
    try:
        found = await asyncio.get_running_loop().getaddrinfo(
            host, port, family=socket.AF_INET, type=socket.SOCK_STREAM
        )
    except (OSError, UnicodeError) as error:
        raise NotAllowed(f"There is no site at {host}.") from error
    ips = [str(entry[4][0]) for entry in found]
    # One private answer among public ones is a trick, so all of them must be public.
    if not ips or (f"{host}:{port}" not in allow and not all(map(public_ip, ips))):
        raise NotAllowed(f"{host} is not on the public internet.")
    return ips[0]


class GuardProxy:
    """A proxy on this computer for one run, with a limit on how much it may download."""

    def __init__(self, megabytes: int, allow: frozenset[str] = frozenset()) -> None:
        self.left = megabytes * 1_000_000
        self.allow = allow
        self.refused: set[str] = set()
        self._tasks: set[asyncio.Task[None]] = set()

    async def __aenter__(self) -> GuardProxy:
        self._server = await asyncio.start_server(self._accept, "127.0.0.1", 0, limit=_HEAD_LIMIT)
        self.url = f"http://127.0.0.1:{self._server.sockets[0].getsockname()[1]}"
        return self

    async def __aexit__(self, *_: object) -> None:
        self._server.close()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task
        self._tasks.add(task)
        try:
            await self._handle(reader, writer)
        except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError):
            pass
        finally:
            self._tasks.discard(task)
            writer.close()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 30)
        first, _, rest = head.partition(b"\r\n")
        host = ""
        try:
            method, target, version = first.decode("ascii").split(" ")
            tunnel = method == "CONNECT"
            parts = urlsplit(f"//{target}" if tunnel else target)
            if not tunnel and parts.scheme not in ("http", "ws"):
                raise NotAllowed("Only web addresses are allowed.")
            host, port = parts.hostname or "", parts.port or (443 if tunnel else 80)
            if self.left <= 0:
                raise NotAllowed("This check has downloaded too much.")
            ip = await resolve(host, port, self.allow)
        except (ValueError, NotAllowed) as error:
            self.refused.add(host)
            body = str(error).encode()
            writer.write(
                b"HTTP/1.1 403 Forbidden\r\nContent-Type: text/plain\r\nConnection: close\r\n"
                b"Content-Length: %d\r\n\r\n%s" % (len(body), body)
            )
            await writer.drain()
            return
        out_reader, out_writer = await asyncio.wait_for(asyncio.open_connection(ip, port), 15)
        try:
            if tunnel:
                writer.write(b"HTTP/1.1 200 OK\r\n\r\n")
            else:
                path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
                # One request per connection, because the next one may be for another host.
                kept = re.sub(rb"(?im)^(?:proxy-)?connection:.*\r\n", b"", rest)
                upgrade = b"Upgrade" if re.search(rb"(?im)^upgrade:", rest) else b"close"
                out_writer.write(
                    f"{method} {path} {version}\r\n".encode()
                    + b"Connection: " + upgrade + b"\r\n" + kept
                )  # fmt: skip
            copies = [
                asyncio.create_task(self._copy(reader, out_writer, False)),
                asyncio.create_task(self._copy(out_reader, writer, True)),
            ]
            try:
                await copies[1]
            finally:
                for copy in copies:
                    copy.cancel()
                await asyncio.gather(*copies, return_exceptions=True)
        finally:
            out_writer.close()

    async def _copy(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, count: bool
    ) -> None:
        while data := await asyncio.wait_for(reader.read(65536), 60):
            if count:
                self.left -= len(data)
                if self.left <= 0:
                    return
            writer.write(data)
            await writer.drain()
        with contextlib.suppress(OSError, RuntimeError):
            if writer.can_write_eof() and not count:
                writer.write_eof()
