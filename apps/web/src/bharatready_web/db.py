"""Everything that is stored, in one Postgres database: users, runs, reports and pictures.

An AI key is never stored here. See worker.py.
"""

from __future__ import annotations

import io
import json
import zipfile
from datetime import datetime
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import asyncpg

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id bigint PRIMARY KEY,           -- GitHub's number, or a negative one for an email account
    login text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
-- Added later. In this order at the end, so that old databases look the same as new ones.
ALTER TABLE users ADD COLUMN IF NOT EXISTS email text;
ALTER TABLE users ADD COLUMN IF NOT EXISTS password text;
ALTER TABLE users ADD COLUMN IF NOT EXISTS version int NOT NULL DEFAULT 0;  -- of the sign-ins
CREATE UNIQUE INDEX IF NOT EXISTS users_by_email ON users (email);
ALTER TABLE users ADD COLUMN IF NOT EXISTS google text;  -- Google's number for this person
CREATE UNIQUE INDEX IF NOT EXISTS users_by_google ON users (google);
CREATE TABLE IF NOT EXISTS codes (
    id text PRIMARY KEY,             -- known only to the browser that asked
    kind text NOT NULL CHECK (kind IN ('register', 'reset', 'nothing')),
    page text NOT NULL,              -- what the visitor asked for
    email text NOT NULL,
    password text,
    code text NOT NULL,
    tries int NOT NULL DEFAULT 0,
    expires_at timestamptz NOT NULL
);
CREATE TABLE IF NOT EXISTS sites (
    user_id bigint NOT NULL REFERENCES users ON DELETE CASCADE,
    host text NOT NULL,
    verified_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, host)
);
CREATE TABLE IF NOT EXISTS runs (
    id text PRIMARY KEY,
    user_id bigint NOT NULL REFERENCES users ON DELETE CASCADE,
    url text NOT NULL,
    host text NOT NULL,
    label text NOT NULL DEFAULT '',  -- where an uploaded report came from
    link text NOT NULL DEFAULT '',
    settings jsonb NOT NULL DEFAULT '{}',
    status text NOT NULL DEFAULT 'waiting'
        CHECK (status IN ('waiting', 'running', 'done', 'failed')),
    error text NOT NULL DEFAULT '',
    done int NOT NULL DEFAULT 0,
    total int NOT NULL DEFAULT 0,
    progress jsonb,
    report jsonb,
    scores jsonb NOT NULL DEFAULT '{}',
    problems int NOT NULL DEFAULT 0,
    public boolean NOT NULL DEFAULT false,
    worker text,
    seen_at timestamptz,             -- the last sign of life from the worker
    attempts int NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz
);
CREATE INDEX IF NOT EXISTS runs_by_user ON runs (user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS runs_open ON runs (created_at) WHERE status IN ('waiting', 'running');
CREATE TABLE IF NOT EXISTS images (
    run_id text NOT NULL REFERENCES runs ON DELETE CASCADE,
    name text NOT NULL,
    data bytea NOT NULL,
    PRIMARY KEY (run_id, name)
);
CREATE TABLE IF NOT EXISTS tokens (  -- for AI assistants. See remote.py.
    id text PRIMARY KEY,
    user_id bigint NOT NULL REFERENCES users ON DELETE CASCADE,
    hash text NOT NULL UNIQUE,       -- the token itself is shown once and never stored
    host text NOT NULL,              -- the only website it may open
    created_at timestamptz NOT NULL DEFAULT now(),
    used_at timestamptz
);
-- Only for assistants that connected with one click. See connect.py.
ALTER TABLE tokens ADD COLUMN IF NOT EXISTS app text;
ALTER TABLE tokens ADD COLUMN IF NOT EXISTS client text;
ALTER TABLE tokens ADD COLUMN IF NOT EXISTS back text;
ALTER TABLE tokens ADD COLUMN IF NOT EXISTS challenge text;
ALTER TABLE tokens ADD COLUMN IF NOT EXISTS code text;          -- these three are fingerprints
ALTER TABLE tokens ADD COLUMN IF NOT EXISTS renew text;
ALTER TABLE tokens ADD COLUMN IF NOT EXISTS renew_before text;
ALTER TABLE tokens ADD COLUMN IF NOT EXISTS renewed_at timestamptz;
ALTER TABLE tokens ADD COLUMN IF NOT EXISTS ends_at timestamptz;  -- of the token, not of renewing
CREATE UNIQUE INDEX IF NOT EXISTS tokens_by_code ON tokens (code);
CREATE UNIQUE INDEX IF NOT EXISTS tokens_by_renew ON tokens (renew);
CREATE TABLE IF NOT EXISTS turns (   -- how long the checks took, also of deleted ones
    id text PRIMARY KEY,
    at timestamptz NOT NULL DEFAULT now(),
    seconds real NOT NULL
);
"""
# Codes and tokens are left out: after a restore, people make new ones.
TABLES = ("users", "sites", "runs", "images")
# A worker that has been silent this long is gone, and another one may take its run.
SILENT = "90 seconds"
ATTEMPTS = 3


def address(url: str) -> tuple[str, bool]:
    """The address as asyncpg needs it, and whether a connection pooler is in between."""
    parts = urlsplit(url.strip())
    # Neon adds this setting for other programs. asyncpg would send it to the server,
    # which refuses it.
    query = [(k, v) for k, v in parse_qsl(parts.query) if k != "channel_binding"]
    return urlunsplit(parts._replace(query=urlencode(query))), "-pooler." in (parts.hostname or "")


async def connect(url: str) -> asyncpg.Pool:
    url, pooled = address(url)

    async def prepare(connection: asyncpg.Connection) -> None:
        await connection.set_type_codec(
            "jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog"
        )

    # No idle connections, so a free database can go to sleep.
    pool = await asyncpg.create_pool(
        url, min_size=0, max_size=5, max_inactive_connection_lifetime=60, init=prepare,
        command_timeout=30,
        # Prepared statements belong to one connection, which a pooler may swap.
        statement_cache_size=0 if pooled else 100,
    )  # fmt: skip
    await pool.execute(SCHEMA)
    return pool


async def claim(
    pool: asyncpg.Pool, worker: str, run_id: str | None = None
) -> asyncpg.Record | None:
    """Take the oldest run that nobody is working on, or this one. No run goes to two workers."""
    await pool.execute(
        f"""UPDATE runs SET status = 'failed', progress = NULL, finished_at = now(),
                   error = 'It stopped several times and was given up.'
            WHERE attempts >= $1 AND (status = 'waiting'
                  OR (status = 'running' AND seen_at < now() - interval '{SILENT}'))""",
        ATTEMPTS,
    )
    return await pool.fetchrow(
        f"""UPDATE runs SET status = 'running', worker = $1, seen_at = now(),
                   attempts = attempts + 1
            WHERE id = (
                SELECT id FROM runs
                WHERE ($2::text IS NULL OR id = $2) AND (status = 'waiting'
                   OR (status = 'running' AND seen_at < now() - interval '{SILENT}'))
                ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED)
            RETURNING *""",
        worker,
        run_id,
    )


async def hours_used(database: Any) -> float:
    return float(await database.fetchval(
        "SELECT coalesce(sum(seconds), 0) / 3600 FROM turns WHERE at > now() - interval '30 days'"
    ))  # fmt: skip


async def clean_up(pool: asyncpg.Pool, keep_days: int) -> None:
    """Delete old reports and pictures. The scores are small and stay for a year."""
    old = "finished_at < now() - make_interval(days => $1)"
    await pool.execute(
        f"DELETE FROM images USING runs WHERE runs.id = run_id AND runs.{old}", keep_days
    )
    await pool.execute(
        f"UPDATE runs SET report = NULL WHERE report IS NOT NULL AND {old}", keep_days
    )
    await pool.execute("DELETE FROM codes WHERE expires_at < now()")
    await pool.execute(
        "DELETE FROM tokens WHERE coalesce(used_at, created_at) < now() - interval '90 days'"
    )
    await pool.execute("DELETE FROM turns WHERE at < now() - interval '31 days'")
    await pool.execute("DELETE FROM runs WHERE created_at < now() - interval '1 year'")


async def megabytes(pool: asyncpg.Pool) -> int:
    return int(await pool.fetchval("SELECT pg_database_size(current_database()) / 1000000"))


async def columns(connection: Any, table: str) -> list[str]:
    rows = await connection.fetch(
        """SELECT attname FROM pg_attribute
           WHERE attrelid = $1::regclass AND attnum > 0 AND NOT attisdropped ORDER BY attnum""",
        table,
    )
    return [row["attname"] for row in rows]


async def backup(pool: asyncpg.Pool) -> bytes:
    """All tables as one zip file, read at a single point in time."""
    out = io.BytesIO()
    async with (
        pool.acquire() as connection,
        connection.transaction(isolation="repeatable_read", readonly=True),
    ):
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
            for table in TABLES:
                data = io.BytesIO()
                await connection.copy_from_table(table, output=data)
                archive.writestr(table, data.getvalue())
                archive.writestr(f"{table}.columns", json.dumps(await columns(connection, table)))
            archive.writestr("made_at", datetime.now().astimezone().isoformat())
    return out.getvalue()


async def restore(pool: asyncpg.Pool, data: bytes) -> dict[str, int]:
    """Fill an empty database from a backup. Either everything is restored or nothing."""
    counts: dict[str, int] = {}
    async with pool.acquire() as connection, connection.transaction():
        for table in TABLES:
            if await connection.fetchval(f"SELECT EXISTS (SELECT 1 FROM {table})"):
                raise ValueError(f"The database already has {table}. Restore into an empty one.")
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for table in TABLES:
                # Backups from before email accounts do not name their columns.
                names = ["id", "login", "created_at"] if table == "users" else None
                if f"{table}.columns" in archive.namelist():
                    names = json.loads(archive.read(f"{table}.columns"))
                await connection.copy_to_table(
                    table, source=io.BytesIO(archive.read(table)), columns=names
                )
                counts[table] = await connection.fetchval(f"SELECT count(*) FROM {table}")
    return counts


def settings_of(run: Any) -> dict[str, Any]:
    return dict(run["settings"])
