"""Finds where a problem lives in the site's own files, and writes repairs as a patch.

Files are only read. The patch is for a person to look at and apply.
"""

from __future__ import annotations

import difflib
import json
import os
import re
from collections.abc import Iterator
from pathlib import Path

from bharatready.models import Issue

_SKIP = {"node_modules", "dist", "build", "out", "target", "vendor", "coverage", "__pycache__"}
_STYLES = {".css", ".scss", ".less", ".html", ".vue", ".svelte", ".jsx", ".tsx", ".astro", ".erb"}
_MAX_BYTES = 1_000_000


class SourceTree:
    def __init__(self, root: Path) -> None:
        if not root.is_dir():
            raise ValueError(f"There is no folder {root}.")
        self.root = root
        self.files: dict[str, str] = {}
        for path in self._walk():
            try:
                self.files[path.relative_to(root).as_posix()] = path.read_text("utf-8")
            except (OSError, UnicodeDecodeError):
                continue

    def _walk(self) -> Iterator[Path]:
        for folder, folders, names in os.walk(self.root):
            # Hidden folders and symbolic links could lead outside the project.
            folders[:] = [f for f in folders if f not in _SKIP and not f.startswith(".")]
            for name in names:
                path = Path(folder, name)
                if path.suffix not in _STYLES | {".json"} or path.is_symlink():
                    continue
                if path.stat().st_size <= _MAX_BYTES:
                    yield path

    def _places(self, pattern: re.Pattern[str], suffixes: set[str]) -> list[tuple[str, int]]:
        return [
            (name, m.end())
            for name, text in self.files.items()
            if Path(name).suffix in suffixes
            for m in pattern.finditer(text)
        ]

    def _where(self, place: tuple[str, int]) -> str:
        name, offset = place
        return f"{name}:{self.files[name].count(chr(10), 0, offset) + 1}"

    def rule(self, selector: str) -> tuple[str, int] | None:
        """The one place that defines this selector, or None if there is no clear answer."""
        pattern = re.compile(rf"(?:^|[}}{{,;/>])\s*{re.escape(selector)}(?=\s*[{{,])", re.MULTILINE)
        places = self._places(pattern, _STYLES)
        return places[0] if len(places) == 1 else None

    def text(self, value: str, lang: str) -> str | None:
        """The line of a translation file that holds this text."""
        wanted = {json.dumps(value, ensure_ascii=ascii) for ascii in (True, False)}
        pattern = re.compile(r":\s*(?:" + "|".join(map(re.escape, wanted)) + ")")
        in_path = re.compile(rf"(?:^|[/._-]){re.escape(lang)}(?:[/._-]|$)", re.IGNORECASE)
        places = [p for p in self._places(pattern, {".json"}) if in_path.search(p[0])]
        return self._where(places[0]) if len(places) == 1 else None

    def locate(self, issue: Issue) -> str | None:
        if issue.fix:
            selector = issue.fix.css.partition(":lang(")[0]
            place = self.rule(selector)
            return self._where(place) if place else None
        return self.text(issue.text, issue.lang)

    def patch(self, rules: list[str]) -> tuple[str, list[str]]:
        """A patch that adds each rule after the site's own, and the rules with no clear place."""
        changed, left = self.repaired(rules)
        parts = []
        for name, text in changed.items():
            diff = difflib.unified_diff(
                self.files[name].splitlines(keepends=True), text.splitlines(keepends=True),
                f"a/{name}", f"b/{name}",
            )  # fmt: skip
            for line in diff:
                parts.append(
                    line if line.endswith("\n") else f"{line}\n\\ No newline at end of file\n"
                )
        return "".join(parts), left

    def repaired(self, rules: list[str]) -> tuple[dict[str, str], list[str]]:
        """The new text of each stylesheet that changes, and the rules with no clear place."""
        changed: dict[str, str] = {}
        left = []
        for rule in rules:
            place = self.rule(rule.partition(":lang(")[0])
            if not place or Path(place[0]).suffix not in {".css", ".scss", ".less"}:
                left.append(rule)
                continue
            name = place[0]
            text = changed.get(name, self.files[name])
            # Adding at the end keeps clear of nested rules and media queries, and wins ties.
            changed[name] = f"{text.rstrip()}\n\n{rule}\n"
        return changed, left
