"""Writes the JSON and HTML reports."""

from __future__ import annotations

import base64
from pathlib import Path

from jinja2 import Environment, PackageLoader

from bharatready.languages import get_language
from bharatready.models import Report

KIND_NAMES = {
    "cut_off": "Cut-off text",
    "clipped": "Clipped letters",
    "tofu": "Missing font",
    "untranslated": "Not translated",
    "format": "Wrong format",
    "placeholder": "Raw placeholder",
    "meaning": "Meaning",
    "glossary": "Glossary",
}
SEVERITY_NAMES = {"breaks": "Breaks", "warning": "Warning", "needs_review": "Needs review"}


VERDICTS = {"correct": "probably fine", "wrong": "probably wrong", "unsure": "not sure"}


def write_report(report: Report, folder: Path) -> Path:
    from bharatready.prompt import explain, opening  # It needs the names above.

    folder.mkdir(parents=True, exist_ok=True)
    (folder / "report.json").write_text(report.model_dump_json(indent=2), "utf-8")
    env = Environment(loader=PackageLoader("bharatready"), autoescape=True)

    def image(name: str) -> str:
        """Screenshots go inside the page, so the report can be shared as one file."""
        return "data:image/png;base64," + base64.b64encode((folder / name).read_bytes()).decode()

    html = env.get_template("report.html").render(
        report=report,
        new=report.new_issues(),
        known=[i for i in report.translation_issues() if not i.is_new],
        image=image,
        opening=opening(report),
        task=explain,
        old=[i for i in report.issues if i.also_in_source],
        kinds=KIND_NAMES,
        severities=SEVERITY_NAMES,
        verdicts=VERDICTS,
        name=lambda code: get_language(code).name,
    )
    path = folder / "index.html"
    path.write_text(html, "utf-8")
    return path
