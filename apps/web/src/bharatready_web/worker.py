"""Does the waiting runs one after another, in the same process as the website.

Progress is saved after every page. If the server stops, the next one goes on from there.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import asyncpg
from bharatready.advice import review
from bharatready.baseline import apply_baseline
from bharatready.llm import PROVIDERS, Llm
from bharatready.models import Issue, Report
from bharatready.runner import Options, Progress, run

from bharatready_web import db
from bharatready_web.config import Settings
from bharatready_web.guard import BROWSER_ARGS, GuardProxy

log = logging.getLogger("bharatready.worker")
USED_UP = "This free website has done all its checks for this month."
IMAGES_PER_RUN = 150
IMAGE_BYTES = 400_000


class Gone(Exception):
    """The run was deleted, or another worker has it now."""


@dataclass(frozen=True)
class AiChoice:
    provider: str
    model: str
    key: str = field(repr=False)

    def open(self, limit: int) -> Llm:
        # Never without a key: the SDK would then look for one that belongs to the server.
        if not self.key or self.provider == "ollama":
            raise ValueError("A key is needed.")
        return Llm(PROVIDERS[self.provider], self.model, self.key, limit)


class Worker:
    def __init__(self, pool: asyncpg.Pool, settings: Settings) -> None:
        self.pool, self.settings = pool, settings
        self.name = secrets.token_hex(8)
        self.wake = asyncio.Event()
        self.one = asyncio.Lock()
        # Visitors' AI keys live only here, in memory, until their run ends.
        self.keys: dict[str, AiChoice] = {}

    async def forever(self) -> None:
        while True:
            self.wake.clear()
            try:
                found = await db.claim(self.pool, self.name)
                if found:
                    await self.work(found)
                    continue
                # Look again later only if a run may still be freed, so that an unused
                # site does not keep the database awake.
                waiting = await self.pool.fetchval(
                    "SELECT EXISTS (SELECT 1 FROM runs WHERE status IN ('waiting', 'running'))"
                )
            except (OSError, asyncpg.PostgresError, asyncpg.InterfaceError, TimeoutError):
                log.exception("The database did not answer")
                waiting = True
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.wake.wait(), 30 if waiting else None)

    async def turn(self, run_id: str, seconds: float) -> None:
        """Work on this run for a while. What is not finished goes on with the next turn."""
        clock = asyncio.get_running_loop().time
        end, most = clock() + seconds, self.settings.limits.hours_per_month
        async with self.one:
            # A short rest is not worth starting a browser for.
            if (left := end - clock()) < seconds / 4:
                return
            if not (found := await db.claim(self.pool, self.name, run_id)):
                return
            if most and await db.hours_used(self.pool) >= most:
                return await self.fail(run_id, USED_UP)
            # Count all of it first, in case this program is killed.
            turn, began = secrets.token_hex(12), clock()
            await self.pool.execute("INSERT INTO turns (id, seconds) VALUES ($1, $2)", turn, left)
            task = asyncio.create_task(self.work(found))
            try:
                await asyncio.wait({task}, timeout=left)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                await self.pool.execute(
                    "UPDATE turns SET seconds = $2 WHERE id = $1", turn, clock() - began
                )

    async def work(self, found: asyncpg.Record) -> None:
        run_id = found["id"]
        task = asyncio.create_task(self.check(found))
        beat = asyncio.create_task(self.heartbeat(run_id, task))
        try:
            async with asyncio.timeout(self.settings.limits.minutes * 60):
                await task
        except Gone:
            log.info("Run %s is gone", run_id)
        except asyncio.CancelledError:
            if beat.done() and not beat.cancelled():
                return  # Stopped by the heartbeat, because the run was deleted.
            # The server is shutting down, or the turn is over. Let the next one start at once.
            # Without a new page this counts as a try, or it could go on forever.
            with contextlib.suppress(Exception):
                await self.pool.execute(
                    """UPDATE runs SET status = 'waiting', worker = NULL,
                       attempts = attempts - CASE WHEN done > $3 THEN 1 ELSE 0 END
                       WHERE id = $1 AND worker = $2""",
                    run_id, self.name, found["done"],
                )  # fmt: skip
            raise
        except TimeoutError:
            await self.fail(run_id, "It took too long.")
        except Exception as error:
            log.exception("Run %s failed", run_id)
            await self.fail(run_id, str(error).splitlines()[0][:300] if str(error) else "Failed.")
        finally:
            beat.cancel()
            self.keys.pop(run_id, None)

    async def fail(self, run_id: str, error: str) -> None:
        await self.pool.execute(
            """UPDATE runs SET status = 'failed', error = $3, progress = NULL, finished_at = now()
               WHERE id = $1 AND worker = $2""",
            run_id, self.name, error,
        )  # fmt: skip

    async def heartbeat(self, run_id: str, task: asyncio.Task[None]) -> None:
        while True:
            await asyncio.sleep(15)
            with contextlib.suppress(OSError, asyncpg.PostgresError, TimeoutError):
                if not await self.pool.fetchval(
                    "UPDATE runs SET seen_at = now() WHERE id = $1 AND worker = $2 RETURNING 1",
                    run_id, self.name,
                ):  # fmt: skip
                    task.cancel()
                    return

    async def check(self, found: asyncpg.Record) -> None:
        run_id, wanted = found["id"], db.settings_of(found)
        limits = self.settings.limits
        choice = self.keys.get(run_id)
        llm = choice.open(limits.ai_requests) if choice else None
        stored = {
            r["name"]
            for r in await self.pool.fetch("SELECT name FROM images WHERE run_id = $1", run_id)
        }
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:

            async def store_images(issues: list[Issue]) -> None:
                for issue in issues:
                    for shot in (issue.screenshot, issue.fix and issue.fix.screenshot):
                        path = Path(folder, shot) if shot else None
                        if not path or path.name in stored or not path.is_file():
                            continue
                        if len(stored) < IMAGES_PER_RUN and path.stat().st_size <= IMAGE_BYTES:
                            await self.pool.execute(
                                "INSERT INTO images VALUES ($1, $2, $3) ON CONFLICT DO NOTHING",
                                run_id, path.name, path.read_bytes(),
                            )  # fmt: skip
                            stored.add(path.name)

            async def save(progress: Progress) -> None:
                await store_images(progress.found)
                if not await self.pool.fetchval(
                    """UPDATE runs SET progress = $3, done = $4, total = $5, seen_at = now()
                       WHERE id = $1 AND worker = $2 RETURNING 1""",
                    run_id, self.name, progress.model_dump(mode="json"), len(progress.done),
                    progress.total,
                ):  # fmt: skip
                    raise Gone

            # An assistant's token is for one website, so a page may not lead it to another.
            only = wanted.get("only")

            def may_open(url: str) -> bool:
                return not only or urlsplit(url).hostname == only

            async with GuardProxy(limits.megabytes, self.settings.allow_private) as proxy:
                report = await run(
                    Options(
                        url=found["url"], languages=wanted["languages"], source=wanted["source"],
                        max_pages=wanted["pages"], explore=20 if wanted.get("explore") else 0,
                        concurrency=self.settings.concurrency, fix=True, out=Path(folder),
                        keep=frozenset(wanted.get("keep", [])), llm=llm, ai_meaning=bool(llm),
                        proxy=proxy.url, browser_args=BROWSER_ARGS, timeout_ms=60_000, save=save,
                        may_open=may_open,
                        resume=Progress.model_validate(found["progress"])
                        if found["progress"] else None,
                    )
                )  # fmt: skip
            if proxy.left <= 0:
                report.notes.append(f"The check stopped loading after {limits.megabytes} MB.")
            if wanted.get("ai") and not llm:
                report.notes.append(
                    "The server restarted and your AI key was only in its memory, so the AI "
                    "part was not finished. Start the check again to repeat it."
                )
            if not report.pages_checked and not report.errors:
                report.notes.append("No page could be opened.")
            previous = await self.pool.fetchval(
                """SELECT report FROM runs WHERE user_id = $1 AND url = $2 AND status = 'done'
                   AND label = '' AND report IS NOT NULL AND id <> $3
                   ORDER BY created_at DESC LIMIT 1""",
                found["user_id"], found["url"], run_id,
            )  # fmt: skip
            if previous:
                apply_baseline(report, Report.model_validate(previous))
            if llm:
                await asyncio.to_thread(review, report, llm)
            await store_images(report.issues)
            for issue in report.issues:
                # Pictures that were too big or too many are left out, not shown as broken.
                if issue.screenshot and Path(issue.screenshot).name not in stored:
                    issue.screenshot = None
                fixed = issue.fix and issue.fix.screenshot
                if issue.fix and fixed and Path(fixed).name not in stored:
                    issue.fix.screenshot = None
        await finish(self.pool, run_id, report, self.name)
        await db.clean_up(self.pool, limits.keep_days)


async def finish(pool: asyncpg.Pool, run_id: str, report: Report, worker: str) -> None:
    failed = report.pages_checked == 0
    error = report.errors[0].error if failed and report.errors else ""
    await pool.execute(
        """UPDATE runs SET status = $3, error = $4, report = $5, scores = $6, problems = $7,
           progress = NULL, finished_at = now() WHERE id = $1 AND worker = $2""",
        run_id, worker, "failed" if failed else "done", error, report.model_dump(mode="json"),
        report.scores(), len(report.translation_issues()),
    )  # fmt: skip
