"""Commands: start the website, make a backup, restore one."""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Annotated

import typer

from bharatready_web import db
from bharatready_web.config import from_environment

app = typer.Typer(no_args_is_help=True, add_completion=False)
File = Annotated[Path, typer.Argument(help="The backup file.")]


@app.command()
def serve(
    host: str = "127.0.0.1", port: int = typer.Option(int(os.environ.get("PORT", "8000")))
) -> None:
    """Start the website and its worker."""
    import uvicorn

    from bharatready_web.app import create_app

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    # Request addresses are not logged, because sign-in codes are in some of them.
    uvicorn.run(
        create_app(from_environment()), host=host, port=port, access_log=False,
        proxy_headers=False, server_header=False, timeout_graceful_shutdown=10,
    )  # fmt: skip


@app.command()
def backup(file: File) -> None:
    """Save everything in the database to a file. It holds private reports, so keep it safe."""

    async def go() -> bytes:
        pool = await db.connect(from_environment().database_url)
        try:
            return await db.backup(pool)
        finally:
            await pool.close()

    file.write_bytes(asyncio.run(go()))
    typer.echo(f"Saved {file} ({file.stat().st_size / 1e6:.1f} MB).")


@app.command()
def restore(file: File) -> None:
    """Fill an empty database from a backup file."""

    async def go() -> dict[str, int]:
        pool = await db.connect(from_environment().database_url)
        try:
            return await db.restore(pool, file.read_bytes())
        finally:
            await pool.close()

    try:
        counts = asyncio.run(go())
    except ValueError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(2) from error
    typer.echo("Restored " + ", ".join(f"{n} {table}" for table, n in counts.items()) + ".")
