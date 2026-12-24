"""Command line: bharatready check URL --langs hi,ta"""

from __future__ import annotations

import asyncio
import os
import sys
import urllib.error
from pathlib import Path
from typing import Annotated

import typer

from bharatready.baseline import apply_baseline, load_report
from bharatready.github import GitHub, explain, render
from bharatready.languages import LANGUAGES
from bharatready.report import KIND_NAMES, SEVERITY_NAMES, write_report
from bharatready.runner import Options, run

app = typer.Typer(no_args_is_help=True, add_completion=False)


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
    wait: Annotated[int, typer.Option(min=0, help="Seconds to wait for the site to start.")] = 0,
) -> None:
    """Check a site you own, or have permission to test."""
    if fail_on not in ("breaks", "any", "never"):
        raise typer.BadParameter("Choose breaks, any or never.", param_hint="--fail-on")
    # Read it first: a broken file should fail before the slow part.
    try:
        known = load_report(baseline) if baseline else None
    except (OSError, ValueError) as error:
        raise typer.BadParameter(f"Cannot read it: {error}", param_hint="--baseline") from error
    options = Options(
        wait_seconds=wait,
        url=url,
        languages=[code.strip() for code in langs.split(",") if code.strip()],
        source=source,
        max_pages=max_pages,
        cookie=cookie,
        keep=frozenset(w.strip().lower() for w in keep.split(",") if w.strip()),
        allow_requests=allow_request or [],
        out=out,
    )
    try:
        report = asyncio.run(run(options))
    except ValueError as error:
        raise typer.BadParameter(str(error)) from error
    if known:
        apply_baseline(report, known)
    path = write_report(report, out)

    new = report.new_issues()
    for issue in new:
        typer.echo(
            f"{SEVERITY_NAMES[issue.severity]:<13}{issue.lang}  {KIND_NAMES[issue.kind]:<16}"
            f"{issue.text[:60]}\n{'':13}{issue.detail}\n{'':13}{issue.page}"
        )
    typer.echo(
        f"\n{len(new)} {'new ' if known else ''}issues, {report.pages_checked} page views, "
        f"{len(report.errors)} load errors, {report.seconds}s\nReport: {path}"
    )
    # Nothing checked is a failure, not a clean result.
    if report.pages_checked == 0 or report.errors:
        raise typer.Exit(2)
    failing = [i for i in new if fail_on == "any" or i.severity == "breaks"]
    if fail_on != "never" and failing:
        raise typer.Exit(1)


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
