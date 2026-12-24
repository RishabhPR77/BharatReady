"""Command line: bharatready check URL --langs hi,ta"""

from __future__ import annotations

import asyncio
import os
import sys
import urllib.error
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, TypeVar

import typer

from bharatready.backtranslate import BackTranslator
from bharatready.baseline import apply_baseline, load_report
from bharatready.browser import launch
from bharatready.checks.pairs import MeaningModel
from bharatready.files import check_files
from bharatready.fix import LAYOUT_KINDS
from bharatready.github import GitHub, explain, render
from bharatready.glossary import Glossary
from bharatready.languages import LANGUAGES
from bharatready.meaning import Labse, MeaningUnavailable
from bharatready.models import Report
from bharatready.report import KIND_NAMES, SEVERITY_NAMES, write_report
from bharatready.runner import Options, run
from bharatready.source import SourceTree

app = typer.Typer(no_args_is_help=True, add_completion=False)


T = TypeVar("T")


def _split(value: str) -> list[str]:
    return [part.strip() for part in value.split(",") if part.strip()]


def _words(value: str) -> frozenset[str]:
    return frozenset(word.lower() for word in _split(value))


def _read(path: Path | None, load: Callable[[Path], T], option: str) -> T | None:
    try:
        return load(path) if path else None
    except (OSError, ValueError) as error:
        raise typer.BadParameter(f"Cannot read it: {error}", param_hint=option) from error


def _load_model(meaning: bool, back_translate: bool) -> MeaningModel | None:
    if not meaning and not back_translate:
        return None
    try:
        return BackTranslator(Labse()) if back_translate else Labse()
    except MeaningUnavailable as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(2) from error


Meaning = Annotated[
    bool,
    typer.Option("--meaning", help="Also compare meanings. Downloads a 0.5 GB model once."),
]


BackTranslate = Annotated[
    bool,
    typer.Option(
        "--back-translate",
        help="Like --meaning, but also translates back to English. Slower and more accurate.",
    ),
]


def _check_fail_on(value: str) -> None:
    if value not in ("breaks", "any", "never"):
        raise typer.BadParameter("Choose breaks, any or never.", param_hint="--fail-on")


@app.command()
def check(
    url: Annotated[str, typer.Argument(help="Site address. Put {lang} where the language goes.")],
    langs: Annotated[str, typer.Option(help="Languages to check, separated by commas.")] = "hi,ta",
    source: Annotated[str, typer.Option(help="The site's original language.")] = "en",
    out: Annotated[Path, typer.Option(help="Folder for the report.")] = Path("bharatready-report"),
    max_pages: Annotated[int, typer.Option(min=1, help="Most pages to check per language.")] = 50,
    cookie: Annotated[
        str | None, typer.Option(help="Name of the cookie that stores the language.")
    ] = None,
    keep: Annotated[str, typer.Option(help="Words that should stay in English.")] = "",
    allow_request: Annotated[
        list[str] | None,
        typer.Option(help="Pattern of a POST address that is safe to call. Repeatable."),
    ] = None,
    fail_on: Annotated[str, typer.Option(help="Exit with 1 on: breaks, any, or never.")] = "breaks",
    baseline: Annotated[
        Path | None,
        typer.Option(help="An earlier report.json. Only problems missing from it count as new."),
    ] = None,
    glossary: Annotated[
        Path | None, typer.Option(help="CSV file of approved words: term, lang, approved, avoid.")
    ] = None,
    meaning: Meaning = False,
    back_translate: BackTranslate = False,
    explore: Annotated[
        bool, typer.Option("--explore", help="Also open menus, tabs and dialogs by clicking.")
    ] = False,
    max_views: Annotated[
        int, typer.Option(min=1, help="Most menus, tabs and dialogs to open with --explore.")
    ] = 40,
    session: Annotated[
        Path | None, typer.Option(help='A signed-in session saved by "bharatready login".')
    ] = None,
    fix: Annotated[
        bool, typer.Option("--fix", help="Try layout repairs and write those that work.")
    ] = False,
    source_dir: Annotated[
        Path | None, typer.Option(help="Your site's code, to say which file each problem is in.")
    ] = None,
    wait: Annotated[int, typer.Option(min=0, help="Seconds to wait for the site to start.")] = 0,
) -> None:
    """Check a site you own, or have permission to test."""
    _check_fail_on(fail_on)
    # Read files first: a broken one should fail before the slow part.
    known = _read(baseline, load_report, "--baseline")
    options = Options(
        wait_seconds=wait,
        glossary=_read(glossary, Glossary.load, "--glossary"),
        model=_load_model(meaning, back_translate),
        url=url,
        languages=_split(langs),
        source=source,
        max_pages=max_pages,
        cookie=cookie,
        keep=_words(keep),
        allow_requests=allow_request or [],
        out=out,
        explore=max_views if explore else 0,
        session=session,
        fix=fix,
        source_tree=_read(source_dir, SourceTree, "--source-dir"),
    )
    if session and not session.is_file():
        raise typer.BadParameter(f"There is no file {session}.", param_hint="--session")
    try:
        report = asyncio.run(run(options))
    except ValueError as error:
        raise typer.BadParameter(str(error)) from error
    if fix:
        _write_fixes(report, options.source_tree, out)
    _finish(report, known, out, fail_on)


def _write_fixes(report: Report, tree: SourceTree | None, out: Path) -> None:
    fixes = [i.fix for i in report.translation_issues() if i.fix]
    rules = list(dict.fromkeys(f.css for f in fixes if f.verified))
    # An old file must not look like the result of this run.
    for name in ("fixes.css", "fixes.patch"):
        (out / name).unlink(missing_ok=True)
    layout = sum(i.kind in LAYOUT_KINDS for i in report.translation_issues())
    typer.echo(
        f"{sum(f.verified for f in fixes)} of {layout} layout problems have a tested repair."
    )
    if not rules:
        return
    out.mkdir(parents=True, exist_ok=True)
    (out / "fixes.css").write_text("\n\n".join(rules) + "\n", "utf-8")
    typer.echo(f"Repairs: {out / 'fixes.css'}")
    if tree:
        patch, left = tree.patch(rules)
        if patch:
            (out / "fixes.patch").write_text(patch, "utf-8", newline="\n")
            typer.echo(f"Patch for your code: {out / 'fixes.patch'} (check it, then git apply)")
        if left:
            typer.echo(f"{len(left)} repairs have no clear place in your code. See fixes.css.")


def _finish(report: Report, known: Report | None, out: Path, fail_on: str) -> None:
    """Write the report, print the new problems and set the exit code."""
    if known:
        apply_baseline(report, known)
    path = write_report(report, out)

    new = report.new_issues()
    for issue in new:
        typer.echo(
            f"{SEVERITY_NAMES[issue.severity]:<13}{issue.lang}  {KIND_NAMES[issue.kind]:<16}"
            f"{issue.text[:60]}\n{'':13}{issue.detail}\n{'':13}{issue.page}"
        )
        if issue.steps:
            typer.echo(f"{'':13}After clicking: {' > '.join(issue.steps)}")
        if issue.source:
            typer.echo(f"{'':13}In {issue.source}")
    typer.echo(
        f"\n{len(new)} {'new ' if known else ''}issues, {report.pages_checked} {report.unit}s, "
        f"{len(report.errors)} load errors, {report.seconds}s\nReport: {path}"
    )
    # Nothing checked is a failure, not a clean result.
    if report.pages_checked == 0 or report.errors:
        raise typer.Exit(2)
    failing = [i for i in new if fail_on == "any" or i.severity == "breaks"]
    if fail_on != "never" and failing:
        raise typer.Exit(1)


@app.command()
def login(
    url: Annotated[str, typer.Argument(help="Address of the sign-in page.")],
    save: Annotated[Path, typer.Option(help="Where to keep the session.")] = Path(
        "bharatready-session.json"
    ),
) -> None:
    """Sign in yourself in a normal window, including any one-time code, and keep the session.

    BharatReady never sees your password. The saved file lets anyone act as you on that
    site, so use a test account, and do not commit or share the file.
    """
    asyncio.run(_login(url, save))
    typer.echo(f"Saved to {save}. Use it with --session, and delete it when you are done.")


async def _login(url: str, save: Path) -> None:
    async with launch(headless=False) as browser:
        context = await browser.new_context(no_viewport=True)
        page = await context.new_page()
        await page.goto(url)
        await asyncio.to_thread(
            typer.prompt, "Sign in, then press Enter here", default="", show_default=False
        )
        # Created first with private permissions, because it works like a password.
        save.touch(mode=0o600)
        await context.storage_state(path=save)


@app.command()
def files(
    path: Annotated[str, typer.Argument(help="JSON files, such as locales/{lang}.json.")],
    langs: Annotated[str, typer.Option(help="Languages to check, separated by commas.")] = "hi,ta",
    source: Annotated[str, typer.Option(help="The original language.")] = "en",
    out: Annotated[Path, typer.Option(help="Folder for the report.")] = Path("bharatready-report"),
    glossary: Annotated[Path | None, typer.Option(help="CSV file of approved words.")] = None,
    meaning: Meaning = False,
    back_translate: BackTranslate = False,
    keep: Annotated[str, typer.Option(help="Words that should stay in English.")] = "",
    fail_on: Annotated[str, typer.Option(help="Exit with 1 on: breaks, any, or never.")] = "breaks",
    baseline: Annotated[
        Path | None,
        typer.Option(help="An earlier report.json. Only problems missing from it count as new."),
    ] = None,
) -> None:
    """Check translation files without opening a browser."""
    _check_fail_on(fail_on)
    known, words = (
        _read(baseline, load_report, "--baseline"),
        _read(glossary, Glossary.load, "--glossary"),
    )
    try:
        report = check_files(
            path,
            _split(langs),
            source,
            keep=_words(keep),
            glossary=words,
            model=_load_model(meaning, back_translate),
        )
    except ValueError as error:
        raise typer.BadParameter(str(error)) from error
    _finish(report, known, out, fail_on)


@app.command()
def summary(
    report: Annotated[Path, typer.Argument(help="A report.json file.")],
    report_url: Annotated[str | None, typer.Option(help="Where the full report is.")] = None,
) -> None:
    """Print a report as Markdown."""
    typer.echo(render(load_report(report), report_url or None))


@app.command()
def comment(
    report: Annotated[Path, typer.Argument(help="A report.json file.")],
    name: Annotated[str, typer.Option(help="Tells apart several checks on one PR.")] = "site",
    report_url: Annotated[str | None, typer.Option(help="Where the full report is.")] = None,
    pull: Annotated[int | None, typer.Option(help="Pull request number.")] = None,
    head: Annotated[
        str | None, typer.Option(help="Find the pull request instead: OWNER:BRANCH.")
    ] = None,
    head_sha: Annotated[str | None, typer.Option(help="Latest commit, used with --head.")] = None,
) -> None:
    """Create or update the pull request comment. Reads GITHUB_TOKEN and GITHUB_REPOSITORY."""
    try:
        github = GitHub(
            repo=os.environ.get("GITHUB_REPOSITORY", ""),
            token=os.environ.get("GITHUB_TOKEN", ""),
            api=os.environ.get("GITHUB_API_URL", "https://api.github.com"),
        )
        result = load_report(report)
        body = render(result, report_url or None)
        if pull is None:
            if not head or ":" not in head or not head_sha:
                raise typer.BadParameter("Give --pull, or both --head and --head-sha.")
            owner, _, branch = head.partition(":")
            pull = github.find_pull(owner, branch, head_sha)
            if pull is None:
                typer.echo("No open pull request ends at this commit. Nothing to comment on.")
                return
        important = bool(result.new_issues() or result.errors or result.pages_checked == 0)
        typer.echo(f"Comment {github.publish(pull, name, body, important=important)}.")
    except urllib.error.HTTPError as error:
        typer.echo(explain(error), err=True)
        raise typer.Exit(3) from error
    except (OSError, ValueError) as error:
        typer.echo(f"Could not comment: {error}", err=True)
        raise typer.Exit(3) from error


@app.command()
def languages() -> None:
    """List the supported languages."""
    for lang in LANGUAGES.values():
        typer.echo(f"{lang.code}  {lang.name} ({lang.script})")


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    app()
