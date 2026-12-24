"""Separates the problems a change introduces from those that were already there."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

from bharatready.models import Issue, Report


def _loose(issue: Issue) -> tuple[str, str, str]:
    """Matches an issue whose element moved, so its selector changed."""
    return issue.kind, issue.lang, re.sub(r"\d+", "0", " ".join(issue.text.split()))


def apply_baseline(report: Report, baseline: Report) -> None:
    """Mark each issue in report as new or already known."""
    old = {i.fingerprint: i for i in baseline.issues}
    current = {i.fingerprint for i in report.issues}
    moved = Counter(_loose(i) for key, i in old.items() if key not in current)
    for issue in report.issues:
        issue.is_new = issue.fingerprint not in old
        # Adding a paragraph shifts the elements after it. Their old issues are
        # not new. Each old issue can explain only one moved issue.
        if issue.is_new and moved[_loose(issue)] > 0:
            moved[_loose(issue)] -= 1
            issue.is_new = False
    report.has_baseline = True
    # A page that failed to load is not a page that was fixed.
    checked = set(report.languages)
    report.fixed = 0 if report.errors else sum(
        n for (_, lang, _), n in moved.items() if lang in checked
    )  # fmt: skip


def load_report(path: Path) -> Report:
    return Report.model_validate_json(path.read_text("utf-8"))
