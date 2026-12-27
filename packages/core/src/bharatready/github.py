"""Writes the pull request comment and keeps it up to date.

Page text can come from a stranger's pull request, so it is treated as hostile:
it must not be able to add links, mention people or change the comment's layout.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlsplit

from bharatready.languages import get_language
from bharatready.models import Issue, Report
from bharatready.prompt import prompt, visible
from bharatready.report import KIND_NAMES, SEVERITY_NAMES, VERDICTS

MAX_LISTED = 10
# GitHub refuses comments above 65,536 characters.
MAX_PROMPT = 30_000
NAME = re.compile(r"[A-Za-z0-9._-]{1,60}")


def marker(name: str) -> str:
    if not NAME.fullmatch(name):
        raise ValueError(f"Use only letters, digits, dots, dashes and underscores: {name!r}")
    return f"<!-- bharatready:{name} -->"


def code(text: str, limit: int = 100) -> str:
    """Untrusted text as inline code, where GitHub does not act on its contents."""
    text = visible(text)
    text = text[: limit - 1] + "…" if len(text) > limit else text
    fence = "`" * (max((len(run) for run in re.findall(r"`+", text)), default=0) + 1)
    return f"{fence} {text or '(empty)'} {fence}"


def plain(text: str, limit: int = 240) -> str:
    """Untrusted text as a sentence: characters with a meaning on GitHub are removed."""
    text = re.sub(r"[`*_<>\[\]|\\#@~&!]", "", visible(text))
    text = re.sub(r"(?i)://|www\.", " ", text)
    return text[:limit]


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _path(url: str) -> str:
    """A web address without its host, or a file path as it is."""
    return urlsplit(url).path or "/"


def _entry(issue: Issue) -> str:
    english = f"  English: {code(issue.english)}\n" if issue.english else ""
    repair = ""
    if issue.fix and issue.fix.verified:
        repair = f"  Tested repair: {code(issue.fix.css, 300)}\n"
    if issue.source:
        repair += f"  In {code(issue.source)}\n"
    if issue.opinion:
        repair += (
            f"  AI opinion, {VERDICTS[issue.opinion.verdict]}: {plain(issue.opinion.reason)}\n"
        )
    if suggestion := issue.wording or (issue.opinion and issue.opinion.suggestion):
        repair += f"  AI suggestion, for a native speaker to check: {code(suggestion, 300)}\n"
    more = f" and {len(issue.pages) - 1} more" if len(issue.pages) > 1 else ""
    return (
        f"- **{SEVERITY_NAMES[issue.severity]}** · {KIND_NAMES[issue.kind]} · "
        f"{get_language(issue.lang).name} · {code(_path(issue.page), 80)}{more}\n"
        f"  {code(issue.text)}\n{english}{repair}"
        f"  {plain(issue.detail)}"
    )


def _for_assistant(report: Report, issues: list[Issue]) -> list[str]:
    """GitHub shows a copy button on the block, and acts on nothing inside it."""
    text = prompt(report, issues)
    if len(text) > MAX_PROMPT:
        return []
    fence = "`" * max(3, max((len(run) for run in re.findall(r"`+", text)), default=0) + 1)
    return [
        "<details><summary>Repair these with an AI assistant</summary>",
        "",
        "Copy this into your assistant, in this project. Remove the problems you want to leave.",
        "",
        f"{fence}text",
        text,
        fence,
        "",
        "</details>",
    ]


def render(report: Report, report_url: str | None = None) -> str:
    """The summary, used both for the comment and for the job page."""
    new = report.new_issues()
    known = [i for i in report.translation_issues() if not i.is_new]
    languages = ", ".join(get_language(code).name for code in report.languages)

    if report.pages_checked == 0:
        title = "BharatReady could not check this site"
    elif new:
        title = f"BharatReady found {_plural(len(new), 'new problem')}"
    else:
        title = "BharatReady found no new problems"
    lines = [f"### {title}", ""]
    lines.append(f"Checked {languages}: {_plural(report.pages_checked, report.unit)}.")
    if report.errors:
        lines += ["", f"**{_plural(len(report.errors), 'page')} did not load:**"]
        lines += [f"- {code(_path(e.page), 80)}: {plain(e.error)}" for e in report.errors[:5]]
    if new:
        lines += ["", *map(_entry, new[:MAX_LISTED])]
        if len(new) > MAX_LISTED:
            lines += ["", f"…and {len(new) - MAX_LISTED} more in the full report."]
        lines += ["", *_for_assistant(report, new[:MAX_LISTED])]

    notes = [plain(note) for note in report.notes]
    if not report.has_baseline:
        notes.append(
            "There is no earlier result from the main branch yet, so every problem counts as new."
        )
    if known:
        notes.append(f"{_plural(len(known), 'known problem')} from before this change not listed.")
    if report.fixed:
        notes.append(f"{_plural(report.fixed, 'earlier problem')} no longer found.")
    if notes:
        lines += ["", " ".join(notes)]
    if report_url:
        lines += ["", f"[Open the report with screenshots]({report_url})"]
    return "\n".join(lines) + "\n"


@dataclass
class GitHub:
    repo: str
    token: str
    api: str = "https://api.github.com"

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", self.repo):
            raise ValueError(f"Expected owner/name, got {self.repo!r}")

    def call(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        request = urllib.request.Request(
            f"{self.api}/repos/{self.repo}{path}",
            method=method,
            data=json.dumps(body).encode() if body else None,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "Content-Type": "application/json",
                "User-Agent": "bharatready",
            },
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)

    def find_pull(self, head_owner: str, head_branch: str, head_sha: str) -> int | None:
        """The open pull request whose latest commit is head_sha.

        The number is looked up here, never read from files a pull request produced,
        so a stranger cannot point the comment at another pull request.
        """
        head = quote(f"{head_owner}:{head_branch}", safe="")
        for pull in self.call("GET", f"/pulls?state=open&per_page=100&head={head}"):
            if pull["head"]["sha"] == head_sha:
                return int(pull["number"])
        return None

    def _own_comment(self, pull: int, mark: str) -> int | None:
        for page in range(1, 31):
            found = self.call("GET", f"/issues/{pull}/comments?per_page=100&page={page}")
            for comment in found:
                ours = (comment.get("user") or {}).get("type") == "Bot"
                if ours and comment["body"].startswith(mark):
                    return int(comment["id"])
            if len(found) < 100:
                break
        return None

    def publish(self, pull: int, name: str, body: str, *, important: bool) -> str:
        """Create or update the single comment. Good news alone does not start one."""
        mark = marker(name)
        body = f"{mark}\n{body}"
        if (existing := self._own_comment(pull, mark)) is not None:
            self.call("PATCH", f"/issues/comments/{existing}", {"body": body})
            return "updated"
        if not important:
            return "skipped"
        self.call("POST", f"/issues/{pull}/comments", {"body": body})
        return "created"


def explain(error: urllib.error.HTTPError) -> str:
    if error.code in (401, 403, 404):
        return (
            f"GitHub refused the comment (HTTP {error.code}). The job needs "
            "'permissions: pull-requests: write'. Pull requests from forks and from "
            "Dependabot never get it; see docs/ACTION.md for the second workflow."
        )
    return f"GitHub returned HTTP {error.code}."
