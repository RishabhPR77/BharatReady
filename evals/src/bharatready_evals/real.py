"""Checks real open-source software that ships Hindi, Tamil and Bengali.

Django's admin, Sphinx and Material for MkDocs run on this computer, with nothing in them but
their own interface texts. No website of anyone else is opened.

Who decides whether a report is right? For "not translated" it is the project itself: the text is
in its list of texts to translate. What that cannot decide is listed for a person to look at.
The opposite is counted too: English that is on the page but was not reported.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import subprocess
import sys
import threading
import time
import urllib.request
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version
from importlib.util import find_spec
from pathlib import Path

from bharatready.browser import collect, launch, open_context
from bharatready.languages import get_language
from bharatready.models import Report
from bharatready.report import KIND_NAMES, write_report
from bharatready.runner import Options, run

LANGUAGES = ["hi", "ta", "bn"]
NAMES = frozenset({"setu", "sphinx", "alabaster", "material for mkdocs", "valueerror", "api",
                   "ravi", "django", "mkdocs"})  # fmt: skip


def folder_of(package: str) -> Path:
    spec = find_spec(package)
    assert spec and spec.origin, f"{package} is not installed"
    return Path(spec.origin).parent


def patterns(files: list[Path]) -> list[re.Pattern[str]]:
    """The texts a project wants translated. A value such as %(name)s can be anything."""
    found = set()
    for file in files:
        text = file.read_text("utf8")
        for entry in re.findall(r'^msgid(?:_plural)? ((?:".*"\n)+)', text, re.M):
            message = "".join(json.loads(line) for line in entry.splitlines())
            message = " ".join(re.sub(r"<[^>]+>", " ", message).split()).rstrip(" :.")
            if message:
                parts = re.split(r"%\(\w+\)[sd]|%[sd]|\{\w*\}", message)
                if len("".join(parts)) >= 2:
                    found.add(".*".join(map(re.escape, parts)))
    return [re.compile(p, re.I | re.S) for p in found]


@contextmanager
def django_admin(folder: Path) -> Iterator[tuple[str, Path]]:
    port = 8811
    with (folder / "django.log").open("w") as log:
        server = subprocess.Popen(
            [sys.executable, str(Path(__file__).with_name("real_django.py")), str(folder), str(port)],  # noqa: E501
            stdout=log, stderr=log,
        )  # fmt: skip
    try:
        for _ in range(60):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/admin/login/", timeout=2)
                break
            except OSError:
                time.sleep(0.5)
        yield f"http://127.0.0.1:{port}/admin/", folder / "session.json"
    finally:
        server.terminate()
        server.wait()


def build_docs(folder: Path) -> None:
    """The same small document in every language. Its own text is only names and numbers."""
    sphinx, material = folder / "sphinx", folder / "material"
    (material / "docs").mkdir(parents=True, exist_ok=True)
    sphinx.mkdir(exist_ok=True)
    (sphinx / "conf.py").write_text('project = author = "Setu"\nhtml_theme = "alabaster"\n')
    notes = "".join(f".. {n}:: 1\n\n" for n in ("note", "warning", "tip", "important", "seealso"))
    (sphinx / "index.rst").write_text(
        f"Setu\n====\n\n.. toctree::\n\n   api\n\n{notes}"
        ".. versionadded:: 1.0\n\n.. versionchanged:: 1.0\n\n.. deprecated:: 1.0\n"
    )
    (sphinx / "api.rst").write_text(
        "API\n===\n\n.. py:function:: setu(a)\n\n"
        "   :param a: 1\n   :returns: 1\n   :raises ValueError: 1\n"
    )
    (material / "docs" / "index.md").write_text("# Setu\n\n```\n1\n```\n\n## API\n\n1\n")
    (material / "docs" / "api.md").write_text("# API\n\n1\n")
    for lang in ("en", *LANGUAGES):
        (material / "mkdocs.yml").write_text(
            f"site_name: Setu\ntheme:\n  name: material\n  language: {lang}\n  font: false\n"
            "  features: [content.code.copy, navigation.footer, navigation.top]\n"
            "plugins: [search]\n"
        )
        for command in (
            ["sphinx", "-q", "-b", "html", "-D", f"language={lang}", str(sphinx),
             str(folder / "web" / "sphinx" / lang)],
            ["mkdocs", "-q", "build", "-f", str(material / "mkdocs.yml"),
             "-d", str(folder / "web" / "material" / lang)],
        ):  # fmt: skip
            subprocess.run([sys.executable, "-m", *command], check=True, capture_output=True)


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        pass


async def missed(report: Report, url: str, session: Path | None) -> set[tuple[str, str]]:
    """Texts that are the same English on the English and the translated page, unreported."""
    told = {(i.lang, i.text) for i in report.issues}
    pages = {re.sub(r"/(?:hi|ta|bn)/", "/{lang}/", p) for i in report.issues for p in i.pages}
    found = set()
    async with launch() as browser:
        for lang in LANGUAGES:
            texts: dict[str, list[set[str]]] = {}
            for code in ("en", lang):
                async with open_context(browser, get_language(code), session=session) as context:
                    page = await context.new_page()
                    for address in sorted(pages | {url}):
                        await page.goto(address.replace("{lang}", code))
                        texts.setdefault(address, []).append({t.text for t in await collect(page)})
            for english, translated in texts.values():
                for text in english & translated:
                    words = re.findall(r"[a-z]+", text.lower())
                    known = re.search(r"@|\b(?:" + "|".join(NAMES) + r")\b", text.lower())
                    if max(map(len, words), default=0) >= 2 and not known:
                        found.add((lang, text))
    return found - told


async def check(
    name: str, url: str, wanted: list[re.Pattern[str]], out: Path, session: Path | None = None
) -> None:
    report = await run(
        Options(url=url, languages=LANGUAGES, max_pages=25, keep=NAMES, session=session,
                fix=True, out=out / name)
    )  # fmt: skip
    write_report(report, out / name)
    issues = report.translation_issues()
    kinds = Counter(i.kind for i in issues)
    print(f"\n## {name}: {report.pages_checked} page views, {len(report.errors)} not loaded")
    sure, look = 0, []
    for issue in issues:
        text = issue.text.strip(" ›✖").rstrip(" :.")
        if issue.kind == "untranslated" and any(p.fullmatch(text) for p in wanted):
            sure += 1
        else:
            look.append(issue)
    lost = await missed(report, url, session)
    print("Reported:", ", ".join(f"{KIND_NAMES[k]} {n}" for k, n in kinds.items()) or "nothing")
    print(f"The project itself lists the text for translation: {sure} of {kinds['untranslated']}")
    print(f"Different texts: {len({(i.lang, i.kind, i.text) for i in issues})}")
    print(f"To look at by hand: {len(look)}")
    for i in look:
        print(f"  {i.lang} | {KIND_NAMES[i.kind]} | {i.text[:90]} | {i.detail[:90]}")
    print(f"English on the page that was not reported: {len(lost)}")
    for lang, text in sorted(lost):
        print(f"  {lang} | {text[:90]}")


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("evals/runs/real"))
    out = parser.parse_args().out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    print("Django", version("django"), "| Sphinx", version("sphinx"), "| Material for MkDocs",
          version("mkdocs-material"))  # fmt: skip
    django = folder_of("django")
    wanted = patterns([*django.glob("contrib/*/locale/en/LC_MESSAGES/*.po"),
                       django / "conf/locale/en/LC_MESSAGES/django.po"])  # fmt: skip
    with django_admin(out) as (url, session):
        asyncio.run(check("django-admin", url, wanted, out, session))

    build_docs(out)
    serve = partial(Quiet, directory=str(out / "web"))
    server = ThreadingHTTPServer(("127.0.0.1", 0), serve)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    home = f"http://127.0.0.1:{server.server_port}"
    # Sphinx ships its list in a language that is complete.
    sphinx = patterns([*folder_of("sphinx").glob("locale/hi/LC_MESSAGES/sphinx.po")])
    asyncio.run(check("sphinx", f"{home}/sphinx/{{lang}}/index.html", sphinx, out))
    # Material keeps its texts in templates, so a person has to look at these.
    asyncio.run(check("material", f"{home}/material/{{lang}}/", [], out))
    server.shutdown()
    print("\nDONE")


if __name__ == "__main__":
    main()
