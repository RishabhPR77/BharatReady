"""Offers tested repairs as a pull request, for a person to look at and merge.

It only ever adds CSS rules to stylesheets that are in the repository, on a branch of its own.
It never merges, never writes to another branch, and stops as soon as a person has worked on
its branch or has closed the same repairs before.
"""

from __future__ import annotations

import base64
import hashlib
import re
import urllib.error
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import quote

from bharatready.github import GitHub, code, marker
from bharatready.languages import get_language
from bharatready.models import Issue, Report
from bharatready.report import KIND_NAMES
from bharatready.source import SourceTree

AUTHOR = "BharatReady"
# The kind of rule fix.py writes: one element, one language, no nesting and no addresses.
_RULE = re.compile(r"[^{}@;]+:lang\([a-z]{2,3}\)\s*\{[^{}@]*\}")


class Repairs:
    def __init__(self, github: GitHub, base: str, commit: str, name: str = "site") -> None:
        self.github, self.base, self.commit = github, base, commit
        self.mark = marker(name)
        self.branch = f"bharatready/repairs-{name}"
        self.owner = github.repo.partition("/")[0]

    def offer(self, report: Report, tree: SourceTree, prefix: str = "", link: str = "") -> str:
        """Open or update the pull request. Returns what happened, for the log."""
        issues = [
            i for i in report.translation_issues()
            if i.fix and i.fix.verified and _RULE.fullmatch(i.fix.css.strip())
            and "url(" not in i.fix.css.lower()
        ]  # fmt: skip
        rules = list(dict.fromkeys(i.fix.css for i in issues if i.fix))
        texts, left = tree.repaired(rules)
        files, skipped = {}, []
        for name, text in texts.items():
            path = str(PurePosixPath(prefix) / name)
            # A stylesheet that a build made, or one with other line endings, is not the
            # file in the repository. Writing it would change more than the repairs.
            if self._committed(path) == tree.files[name]:
                files[path] = text
            else:
                skipped.append(path)
        if not files:
            return "No pull request: no tested repair has a clear place in a committed stylesheet."
        placed = [i for i in issues if i.fix and i.fix.css not in left]
        seal = hashlib.sha256("\n".join(sorted(rules)).encode()).hexdigest()[:16]
        body = self._body(placed, files, len(left), skipped, seal, link)

        head = quote(f"{self.owner}:{self.branch}", safe="")
        pulls = self.github.call("GET", f"/pulls?state=all&head={head}&per_page=100")
        ours = [p for p in pulls if (p["body"] or "").startswith(self.mark)]
        if any(p["state"] == "closed" and not p["merged_at"] and seal in p["body"] for p in ours):
            return "No pull request: a person has closed the same repairs before."
        opened = next((p for p in ours if p["state"] == "open"), None)
        if opened and seal in opened["body"]:
            return f"The pull request is up to date: {opened['html_url']}"

        tip = self._tip()
        if tip and not self._own(tip):
            return f"Nothing changed: somebody else has worked on the branch {self.branch}."
        self._write(files, exists=bool(tip))
        title = f"Repair {len(placed)} layout problem{'' if len(placed) == 1 else 's'} in "
        title += ", ".join(dict.fromkeys(get_language(i.lang).name for i in placed))
        if opened:
            self.github.call("PATCH", f"/pulls/{opened['number']}", {"title": title, "body": body})
            return f"Pull request updated: {opened['html_url']}"
        made = self.github.call(
            "POST", "/pulls",
            {"title": title, "body": body, "head": self.branch, "base": self.base},
        )  # fmt: skip
        return f"Pull request opened: {made['html_url']}"

    def _committed(self, path: str) -> str | None:
        try:
            found = self.github.call("GET", f"/contents/{quote(path)}?ref={self.commit}")
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None
            raise
        if not isinstance(found, dict) or found.get("encoding") != "base64":
            return None
        return base64.b64decode(found["content"]).decode("utf-8", "replace")

    def _tip(self) -> dict[str, Any] | None:
        """The latest commit of our branch, if there is one."""
        try:
            ref = self.github.call("GET", f"/git/ref/heads/{self.branch}")
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None
            raise
        return dict(self.github.call("GET", f"/git/commits/{ref['object']['sha']}"))

    def _own(self, commit: dict[str, Any]) -> bool:
        return bool(commit["message"].startswith(f"{AUTHOR}: "))

    def _write(self, files: dict[str, str], *, exists: bool) -> None:
        """One commit on top of the checked one. Through the API, so no checkout is touched."""
        start = self.github.call("GET", f"/git/commits/{self.commit}")
        tree = self.github.call(
            "POST", "/git/trees",
            {
                "base_tree": start["tree"]["sha"],
                "tree": [
                    {"path": path, "mode": "100644", "type": "blob", "content": text}
                    for path, text in files.items()
                ],
            },
        )  # fmt: skip
        commit = self.github.call(
            "POST", "/git/commits",
            {"message": f"{AUTHOR}: repair text that does not fit", "tree": tree["sha"],
             "parents": [self.commit]},
        )  # fmt: skip
        if exists:
            # Safe to replace: _own() has seen that the latest commit is ours.
            path = f"/git/refs/heads/{self.branch}"
            self.github.call("PATCH", path, {"sha": commit["sha"], "force": True})
        else:
            ref = {"ref": f"refs/heads/{self.branch}", "sha": commit["sha"]}
            self.github.call("POST", "/git/refs", ref)

    def _body(
        self, issues: list[Issue], files: dict[str, str], left: int, skipped: list[str],
        seal: str, link: str,
    ) -> str:  # fmt: skip
        lines = [
            f"{self.mark}<!-- {seal} -->",
            "BharatReady checked the site in a real browser at phone size. These texts did not "
            "fit, and each rule below repaired one when it was tried in the browser.",
            "",
            "| Language | Problem | Text | Tested rule |",
            "|---|---|---|---|",
        ]
        cell = {ord("|"): "\\|"}
        lines += [
            f"| {get_language(i.lang).name} | {KIND_NAMES[i.kind]} "
            f"| {code(i.text, 60).translate(cell)} | {code(i.fix.css, 200).translate(cell)} |"
            for i in issues[:30] if i.fix
        ]  # fmt: skip
        if len(issues) > 30:
            lines += ["", f"…and {len(issues) - 30} more."]
        lines += ["", "**Changed:** " + ", ".join(code(path) for path in files)]
        if skipped:
            lines += [
                "", "**Not changed,** because the file is not in the repository like this: "
                + ", ".join(code(path) for path in skipped),
            ]  # fmt: skip
        if left:
            lines += ["", f"{left} more tested repairs have no clear place in the code."]
        lines += [
            "",
            "**Before you merge:** open the page and look. The rules were tested on the running "
            "site, not yet from these files. A narrower design may prefer a shorter translation.",
            "",
            "Close this pull request to say no. The same repairs will not be offered again.",
        ]
        if link:
            lines += ["", f"[Open the report with screenshots]({link})"]
        return "\n".join(lines) + "\n"


def explain_repairs(error: urllib.error.HTTPError) -> str:
    if error.code in (401, 403, 404):
        return (
            f"GitHub refused the pull request (HTTP {error.code}). The job needs 'permissions: "
            "contents: write' and 'pull-requests: write', and the repository must allow it: "
            "Settings > Actions > General > Allow GitHub Actions to create and approve pull "
            "requests."
        )
    return f"GitHub returned HTTP {error.code}."
