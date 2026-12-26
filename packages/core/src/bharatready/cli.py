"""Command line: bharatready check URL --langs hi,ta"""

from __future__ import annotations

import asyncio
import os
import re
import sys
import urllib.error
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, TypeVar

import typer

from bharatready import llm as ai
from bharatready.advice import review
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
from bharatready.repair import Repairs, explain_repairs
from bharatready.report import KIND_NAMES, SEVERITY_NAMES, VERDICTS, write_report
from bharatready.runner import Options, run
from bharatready.shorten import Shortener
from bharatready.source import SourceTree

app = typer.Typer(no_args_is_help=True, add_completion=False)
ai_app = typer.Typer(no_args_is_help=True, help="Choose the AI model to use with your own key.")
app.add_typer(ai_app, name="ai")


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


def _labse(use: bool) -> Labse | None:
    try:
        return Labse() if use else None
    except MeaningUnavailable as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(2) from error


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


UseAi = Annotated[
    bool,
    typer.Option(
        "--ai",
        help='Ask your AI model about unclear cases. Set it up first with "bharatready ai setup".',
    ),
]
AiModel = Annotated[
    str | None,
    typer.Option(help="Use this AI model instead of the saved one: PROVIDER:MODEL."),
]
AiLimit = Annotated[int, typer.Option(min=1, help="Most AI requests to make in one run.")]


def _connect(use: bool, model: str | None, limit: int) -> ai.Llm | None:
    if not use and not model:
        return None
    try:
        choice = ai.parse_choice(model) if model else ai.load_choice()
    except ValueError as error:
        raise typer.BadParameter(str(error), param_hint="--ai-model") from error
    if not choice:
        typer.echo("No AI model is set up yet. Run: bharatready ai setup", err=True)
        raise typer.Exit(2)
    try:
        llm = ai.connect(choice, limit)
    except ai.AiError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(2) from error
    if choice.provider == "ollama":
        typer.echo(f"AI: {llm.label}. Your text stays on this computer.")
    else:
        typer.echo(f"AI: {llm.label}. Texts with unclear problems will be sent to this company.")
    return llm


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
    keep: Annotated[str, typer.Option(help="Words and names that should stay in English.")] = "",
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
    shorten: Annotated[
        str | None,
        typer.Option(
            help="Experiment, often wrong: with --fix, also suggest shorter wording with this "
            "model, a folder or a name on Hugging Face. Hindi, Tamil and Bengali."
        ),
    ] = None,
    fix: Annotated[
        bool, typer.Option("--fix", help="Try layout repairs and write those that work.")
    ] = False,
    source_dir: Annotated[
        Path | None, typer.Option(help="Your site's code, to say which file each problem is in.")
    ] = None,
    use_ai: UseAi = False,
    ai_model: AiModel = None,
    ai_limit: AiLimit = 20,
    ai_meaning: Annotated[
        bool,
        typer.Option("--ai-meaning", help="Let the AI model read every translation. Implies --ai."),
    ] = False,
    wait: Annotated[int, typer.Option(min=0, help="Seconds to wait for the site to start.")] = 0,
) -> None:
    """Check a site you own, or have permission to test."""
    _check_fail_on(fail_on)
    # Read files first: a broken one should fail before the slow part.
    known = _read(baseline, load_report, "--baseline")
    options = Options(
        wait_seconds=wait,
        install=True,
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
    if shorten:
        if not fix:
            raise typer.BadParameter("It needs --fix.", param_hint="--shorten")
        try:
            options.shortener = Shortener(shorten, judge=Labse())
        except MeaningUnavailable as error:
            typer.echo(str(error), err=True)
            raise typer.Exit(2) from error
    options.ai_meaning = ai_meaning
    options.llm = _connect(use_ai or ai_meaning, ai_model, ai_limit)
    try:
        report = asyncio.run(run(options))
    except ValueError as error:
        raise typer.BadParameter(str(error)) from error
    if fix:
        _write_fixes(report, options.source_tree, out)
    _finish(report, known, out, fail_on, options.llm)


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


def _finish(
    report: Report, known: Report | None, out: Path, fail_on: str, llm: ai.Llm | None
) -> None:
    """Write the report, print the new problems and set the exit code."""
    if known:
        apply_baseline(report, known)
    if llm:
        review(report, llm)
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
        if issue.opinion:
            typer.echo(f"{'':13}AI: {VERDICTS[issue.opinion.verdict]}. {issue.opinion.reason}")
        if suggestion := issue.wording or (issue.opinion and issue.opinion.suggestion):
            typer.echo(f"{'':13}AI suggestion, for a native speaker to check: {suggestion}")
    for note in report.notes:
        typer.echo(note)
    if llm:
        typer.echo(f"AI requests used: {llm.used}")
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
    async with launch(headless=False, install=True) as browser:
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
    keep: Annotated[str, typer.Option(help="Words and names that should stay in English.")] = "",
    fail_on: Annotated[str, typer.Option(help="Exit with 1 on: breaks, any, or never.")] = "breaks",
    baseline: Annotated[
        Path | None,
        typer.Option(help="An earlier report.json. Only problems missing from it count as new."),
    ] = None,
    use_ai: UseAi = False,
    ai_model: AiModel = None,
    ai_limit: AiLimit = 20,
) -> None:
    """Check translation files without opening a browser."""
    _check_fail_on(fail_on)
    known, words = (
        _read(baseline, load_report, "--baseline"),
        _read(glossary, Glossary.load, "--glossary"),
    )
    llm = _connect(use_ai, ai_model, ai_limit)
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
    _finish(report, known, out, fail_on, llm)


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


@app.command("pull-request")
def pull_request(
    report: Annotated[Path, typer.Argument(help="A report.json file made with --fix.")],
    base: Annotated[str, typer.Option(help="Branch the repairs are for, such as main.")],
    commit: Annotated[str, typer.Option(help="The commit that was checked.")],
    source_dir: Annotated[Path, typer.Option(help="Your site's code, at that commit.")] = Path("."),
    root: Annotated[Path, typer.Option(help="The top folder of the repository.")] = Path("."),
    name: Annotated[str, typer.Option(help="Tells apart several checks.")] = "site",
    report_url: Annotated[str | None, typer.Option(help="Where the full report is.")] = None,
) -> None:
    """Offer tested repairs as a pull request. Reads GITHUB_TOKEN and GITHUB_REPOSITORY."""
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise typer.BadParameter("Give the full commit id.", param_hint="--commit")
    try:
        prefix = source_dir.resolve().relative_to(root.resolve()).as_posix()
        github = GitHub(
            repo=os.environ.get("GITHUB_REPOSITORY", ""),
            token=os.environ.get("GITHUB_TOKEN", ""),
            api=os.environ.get("GITHUB_API_URL", "https://api.github.com"),
        )
        repairs = Repairs(github, base, commit, name)
        tree = SourceTree(source_dir)
        typer.echo(repairs.offer(load_report(report), tree, prefix, report_url or ""))
    except urllib.error.HTTPError as error:
        typer.echo(explain_repairs(error), err=True)
        raise typer.Exit(3) from error
    except (OSError, ValueError) as error:
        typer.echo(f"Could not offer the repairs: {error}", err=True)
        raise typer.Exit(3) from error


def _pick(question: str, options: list[str], free_text: bool = False) -> int | str:
    """Ask for a number from a list, or also for text that is not on it."""
    for n, option in enumerate(options, 1):
        typer.echo(f"  {n:>2}. {option}")
    while True:
        answer = typer.prompt(question).strip()
        if answer.isdigit() and 1 <= int(answer) <= len(options):
            return int(answer) - 1
        if free_text and answer and not answer.isdigit():
            return str(answer)
        typer.echo(f"Type a number from 1 to {len(options)}.")


@ai_app.command("setup")
def ai_setup() -> None:
    """Choose a provider, give your key and pick one of the models it can use today."""
    every = list(ai.PROVIDERS.values())
    provider = every[int(_pick("Provider", ai.names(every)))]
    key = ai.find_key(provider)
    typed = False
    if key:
        typer.echo("Using the key that is already on this computer.")
    elif provider.needs_key:
        typer.echo(f"Create a key at {provider.key_page}")
        extra = (
            ', or leave empty if you used "ant auth login"' if provider.id == "anthropic" else ""
        )
        key = typer.prompt(
            f"Paste the key (it stays hidden{extra})", hide_input=True, default="",
            show_default=False,
        ).strip() or None  # fmt: skip
        typed = bool(key)
        if not key and provider.id != "anthropic":
            raise typer.Exit(2)
    try:
        llm = ai.Llm(provider, key=key)
        offered = llm.models()
        if not offered:
            typer.echo(f"{provider.name} lists no usable models. {provider.key_page}", err=True)
            raise typer.Exit(2)
        first = sum(name in provider.suggested for name in offered)
        shown = offered[: max(first, 0) + 12]
        typer.echo(f"{len(offered)} models are available to you now. Recommended ones come first.")
        picked = _pick("Number, or the name of any other model", shown, free_text=True)
        llm.model = picked if isinstance(picked, str) else shown[picked]
        typer.echo(f"Testing {llm.model} with one very small request...")
        ai.try_out(llm)
    except ai.AiError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(2) from error
    # Saved only now, when it is known to work.
    ai.save_choice(ai.Choice(provider=provider.id, model=llm.model))
    typer.echo(f"It works. {llm.label} is now used with --ai.")
    if typed and key:
        if ai.save_key(provider, key):
            typer.echo("The key is in this computer's password store.")
        else:
            typer.echo(
                f"This computer has no password store, so the key was not saved. "
                f"Set {provider.key_env} instead."
            )


@ai_app.command("models")
def ai_models(
    provider: Annotated[str, typer.Argument(help=", ".join(ai.PROVIDERS))],
) -> None:
    """List the models your key can use right now."""
    if not (chosen := ai.PROVIDERS.get(provider)):
        raise typer.BadParameter(f"Choose one of: {', '.join(ai.PROVIDERS)}.")
    try:
        for name in ai.Llm(chosen, key=ai.find_key(chosen)).models():
            typer.echo(f"{name}{'  (recommended)' if name in chosen.suggested else ''}")
    except ai.AiError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(2) from error


@ai_app.command("forget")
def ai_forget(
    provider: Annotated[str, typer.Argument(help=", ".join(ai.PROVIDERS))],
) -> None:
    """Delete a saved key from this computer."""
    if not (chosen := ai.PROVIDERS.get(provider)):
        raise typer.BadParameter(f"Choose one of: {', '.join(ai.PROVIDERS)}.")
    typer.echo("Deleted." if ai.forget_key(chosen) else "There was no saved key.")


@app.command()
def mcp(
    allow_site: Annotated[
        list[str] | None,
        typer.Option(
            help="A host the assistant may open besides this computer, such as staging.shop.in. "
            "Repeatable."
        ),
    ] = None,
    glossary: Annotated[Path | None, typer.Option(help="CSV file of approved words.")] = None,
    source_dir: Annotated[
        Path | None, typer.Option(help="Your site's code, to say which file each problem is in.")
    ] = None,
    meaning: Meaning = False,
    keep: Annotated[str, typer.Option(help="Words and names that should stay in English.")] = "",
) -> None:
    """Let an AI assistant use the checks. The assistant starts this command itself."""
    try:
        from bharatready import mcp_server
    except ImportError as error:
        typer.echo("This needs an extra package. Install bharatready[mcp].", err=True)
        raise typer.Exit(2) from error
    sites = {site.strip().lower() for site in allow_site or []}
    if wrong := [s for s in sites if not s or "/" in s or "*" in s]:
        raise typer.BadParameter(
            f"Give only the host, such as shop.in or shop.in:8080, not {wrong[0]!r}.",
            param_hint="--allow-site",
        )
    mcp_server.build(
        sites=mcp_server.LOCAL | sites,
        glossary=_read(glossary, Glossary.load, "--glossary"),
        model=_labse(meaning),
        source_tree=_read(source_dir, SourceTree, "--source-dir"),
        keep=_words(keep),
    ).run("stdio")


@app.command()
def languages() -> None:
    """List the supported languages."""
    for lang in LANGUAGES.values():
        typer.echo(f"{lang.code}  {lang.name} ({lang.script})")


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    app()
