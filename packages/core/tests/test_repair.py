"""Repairs as a pull request, against a small copy of GitHub's API that keeps real state."""

import base64
import json
import os
import re
import shutil
import sys
import threading
from collections.abc import Iterator
from functools import partial
from http.server import BaseHTTPRequestHandler, SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import pytest
from bharatready.cli import app
from bharatready.github import GitHub
from bharatready.models import Fix, Issue, Report
from bharatready.repair import Repairs
from bharatready.source import SourceTree
from typer.testing import CliRunner

ROOT = Path(__file__).parents[3]
MAIN = "a" * 40
CSS = ".pay { width: 90px }\n.free { color: green }\n"
RULE = ".pay:lang(ta) { white-space: normal }"


class Repo(ThreadingHTTPServer):
    """One repository. Commits are never changed, as on GitHub."""

    def __init__(self, files: dict[str, str]) -> None:
        super().__init__(("127.0.0.1", 0), _Api)
        self.trees: dict[str, dict[str, str]] = {"t0": files}
        self.commits = {MAIN: {"message": "Start", "tree": {"sha": "t0"}, "parents": []}}
        self.refs = {"heads/main": MAIN}
        self.pulls: list[dict[str, Any]] = []
        self.refuse = False
        self.changes: list[str] = []
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def client(self) -> GitHub:
        return GitHub("me/shop", "secret", f"http://127.0.0.1:{self.server_port}")

    def files(self, branch: str) -> dict[str, str]:
        return self.trees[self.commits[self.refs[f"heads/{branch}"]]["tree"]["sha"]]

    def commit(self, branch: str, message: str, files: dict[str, str]) -> str:
        """What a person pushes."""
        tree, commit = f"t{len(self.trees)}", f"{len(self.commits):040x}"
        self.trees[tree] = files
        self.commits[commit] = {"message": message, "tree": {"sha": tree}, "parents": []}
        self.refs[f"heads/{branch}"] = commit
        return commit


class _Api(BaseHTTPRequestHandler):
    server: Repo

    def log_message(self, *args: object) -> None:
        pass

    def reply(self, body: object, status: int = 200) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def handle_all(self) -> None:
        repo, parts = self.server, urlsplit(self.path)
        size = int(self.headers.get("content-length", 0))
        body = json.loads(self.rfile.read(size)) if size else {}
        path = unquote(parts.path).removeprefix("/repos/me/shop")
        assert self.headers["authorization"] == "Bearer secret"
        if self.command != "GET":
            repo.changes.append(f"{self.command} {path}")
            if repo.refuse:
                return self.reply({}, 403)
        match self.command, path.split("/")[1:]:
            case "GET", ["contents", *name]:
                ref = re.fullmatch(r"ref=([0-9a-f]{40})", parts.query)
                assert ref
                text = repo.trees[repo.commits[ref[1]]["tree"]["sha"]].get("/".join(name))
                if text is None:
                    return self.reply({}, 404)
                data = base64.encodebytes(text.encode()).decode()
                return self.reply({"encoding": "base64", "content": data})
            case "GET", ["git", "ref", *ref_name]:
                sha = repo.refs.get("/".join(ref_name))
                return self.reply({"object": {"sha": sha}}) if sha else self.reply({}, 404)
            case "GET", ["git", "commits", sha]:
                return self.reply({"sha": sha, **repo.commits[sha]})
            case "POST", ["git", "trees"]:
                files = repo.trees[body["base_tree"]] | {
                    f["path"]: f["content"] for f in body["tree"]
                }
                repo.trees[f"t{len(repo.trees)}"] = files
                return self.reply({"sha": f"t{len(repo.trees) - 1}"}, 201)
            case "POST", ["git", "commits"]:
                sha = f"{len(repo.commits):040x}"
                repo.commits[sha] = {
                    "message": body["message"], "tree": {"sha": body["tree"]},
                    "parents": body["parents"],
                }  # fmt: skip
                return self.reply({"sha": sha}, 201)
            case "POST", ["git", "refs"]:
                name = body["ref"].removeprefix("refs/")
                assert name not in repo.refs
                repo.refs[name] = body["sha"]
                return self.reply({}, 201)
            case "PATCH", ["git", "refs", *ref_name]:
                assert "/".join(ref_name) in repo.refs
                repo.refs["/".join(ref_name)] = body["sha"]
                return self.reply({})
            case "GET", ["pulls"]:
                head = re.search(r"head=([^&]+)", parts.query)
                assert head and "state=all" in parts.query
                branch = unquote(head[1]).removeprefix("me:")
                return self.reply([p for p in repo.pulls if p["head"] == branch])
            case "POST", ["pulls"]:
                number = len(repo.pulls) + 1
                repo.pulls.append(
                    {"number": number, "state": "open", "merged_at": None,
                     "html_url": f"https://github.com/me/shop/pull/{number}", **body}
                )  # fmt: skip
                return self.reply(repo.pulls[-1], 201)
            case "PATCH", ["pulls", number]:
                repo.pulls[int(number) - 1].update(body)
                return self.reply({})
        raise AssertionError(f"{self.command} {self.path}")

    do_GET = do_POST = do_PATCH = handle_all


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[Repo]:
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "site.css").write_text(CSS, "utf-8", newline="\n")
    server = Repo({"web/site.css": CSS, "README.md": "hello"})
    yield server
    server.shutdown()


def report(*rules: str, verified: bool = True, text: str = "பணம்") -> Report:
    issues = [
        Issue(kind="cut_off", severity="breaks", lang="ta", page="http://a.in/ta/", selector=".pay",
              text=text, detail="Too wide", fix=Fix(css=rule, verified=verified))
        for rule in rules
    ]  # fmt: skip
    return Report(
        url="http://a.in/{lang}/", source_lang="en", languages=["ta"], pages_checked=2,
        started_at="", seconds=1, issues=issues,
    )  # fmt: skip


def offer(repo: Repo, folder: Path, found: Report, commit: str = MAIN) -> str:
    return Repairs(repo.client, "main", commit).offer(found, SourceTree(folder / "web"), "web")


BRANCH = "bharatready/repairs-site"


def test_it_opens_one_pull_request(repo: Repo, tmp_path: Path) -> None:
    assert offer(repo, tmp_path, report(RULE)).endswith("/pull/1")
    pull = repo.pulls[0]
    assert (pull["base"], pull["head"]) == ("main", BRANCH) and "Tamil" in pull["title"]
    assert RULE in pull["body"] and "Before you merge" in pull["body"]
    # Only the rule was added, only on the new branch, and nothing else changed.
    assert repo.files(BRANCH) == {"web/site.css": f"{CSS}\n{RULE}\n", "README.md": "hello"}
    assert repo.refs["heads/main"] == MAIN
    before = len(repo.changes)
    assert "up to date" in offer(repo, tmp_path, report(RULE))
    assert len(repo.changes) == before


def test_it_updates_its_own_pull_request(repo: Repo, tmp_path: Path) -> None:
    offer(repo, tmp_path, report(RULE))
    second = ".free:lang(ta) { line-height: 1.6 }"
    assert "updated" in offer(repo, tmp_path, report(RULE, second))
    assert len(repo.pulls) == 1 and second in repo.pulls[0]["body"]
    assert repo.files(BRANCH)["web/site.css"].count(RULE) == 1


def test_a_persons_work_is_never_overwritten(repo: Repo, tmp_path: Path) -> None:
    offer(repo, tmp_path, report(RULE))
    theirs = repo.commit(BRANCH, "Make it nicer", {"web/site.css": "mine"})
    said = offer(repo, tmp_path, report(RULE, ".free:lang(ta) { line-height: 1.6 }"))
    assert "somebody else" in said and repo.refs[f"heads/{BRANCH}"] == theirs


def test_no_means_no(repo: Repo, tmp_path: Path) -> None:
    offer(repo, tmp_path, report(RULE))
    repo.pulls[0]["state"] = "closed"
    before = len(repo.changes)
    assert "closed the same repairs" in offer(repo, tmp_path, report(RULE))
    assert len(repo.changes) == before
    # Other repairs may still be offered.
    assert "opened" in offer(repo, tmp_path, report(".free:lang(ta) { line-height: 1.6 }"))


@pytest.mark.parametrize(
    "found",
    [
        report(),
        report(RULE, verified=False),
        report(".unknown:lang(ta) { white-space: normal }"),
        # Rules that this program would never write itself.
        report(".pay { display: none }"),
        report(".pay:lang(ta) { background: url(https://evil.in/x) }"),
        report(".pay:lang(ta) { color: red } body { display: none }"),
        report("@import 'https://evil.in/x.css'; .pay:lang(ta) { color: red }"),
    ],
)
def test_nothing_to_offer(repo: Repo, tmp_path: Path, found: Report) -> None:
    assert "No pull request" in offer(repo, tmp_path, found) and repo.changes == []


def test_files_that_a_build_made_are_left_alone(repo: Repo, tmp_path: Path) -> None:
    (tmp_path / "web" / "site.css").write_text(CSS + ".new {}\n", "utf-8")
    assert "No pull request" in offer(repo, tmp_path, report(RULE)) and repo.changes == []


def test_page_text_cannot_act_on_github(repo: Repo, tmp_path: Path) -> None:
    offer(repo, tmp_path, report(RULE, text="` @everyone | [x](http://evil.in) <!-- \n# big"))
    row = next(line for line in repo.pulls[0]["body"].splitlines() if "everyone" in line)
    assert "`` ` @everyone \\| [x](http://evil.in) <!-- # big ``" in row


def test_refusal_says_what_to_change(
    repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo.refuse = True
    file = tmp_path / "report.json"
    file.write_text(report(RULE).model_dump_json(), "utf-8")
    result = run_command(repo, monkeypatch, file, tmp_path / "web", tmp_path)
    assert result.exit_code == 3 and "Allow GitHub Actions to create" in result.output
    assert "secret" not in result.output


def run_command(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, file: Path, source: Path, root: Path
) -> Any:
    monkeypatch.setenv("GITHUB_API_URL", repo.client.api)
    monkeypatch.setenv("GITHUB_REPOSITORY", "me/shop")
    monkeypatch.setenv("GITHUB_TOKEN", "secret")
    return CliRunner().invoke(
        app, ["pull-request", str(file), "--base=main", f"--commit={MAIN}",
              f"--source-dir={source}", f"--root={root}"],
    )  # fmt: skip


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        pass


@pytest.mark.browser
def test_from_a_cut_off_button_to_a_repaired_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The example in the repository, checked again with the file from the pull request."""
    shop = tmp_path / "examples" / "shop"
    shutil.copytree(ROOT / "examples" / "shop", shop)
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(shop)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    repo = Repo({"examples/shop/style.css": (shop / "style.css").read_text("utf-8")})

    def check() -> dict[str, Any]:
        out = tmp_path / "out"
        url = f"http://127.0.0.1:{server.server_port}/{{lang}}/cart/"
        CliRunner().invoke(
            app, ["check", url, "--langs=ta", "--fix", "--max-pages=1", f"--out={out}"]
        )
        return dict(json.loads((out / "report.json").read_text("utf-8")))

    try:
        assert [i["kind"] for i in check()["issues"]] == ["cut_off"]
        result = run_command(repo, monkeypatch, tmp_path / "out" / "report.json", shop, tmp_path)
        assert result.exit_code == 0 and "opened" in result.output, result.output
        new = repo.files(BRANCH)["examples/shop/style.css"]
        assert ":lang(ta)" in new
        (shop / "style.css").write_text(new, "utf-8")
        assert check()["issues"] == []
    finally:
        server.shutdown()
        repo.shutdown()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the Action needs Linux")
def test_the_action_never_hides_the_result(tmp_path: Path) -> None:
    import subprocess

    (tmp_path / "bharatready-venv").symlink_to(sys.prefix)
    env = os.environ | {
        "RUNNER_TEMP": str(tmp_path), "BR_JSON": "missing.json", "BR_BASE": "main",
        "GITHUB_SHA": MAIN, "GITHUB_WORKSPACE": str(tmp_path), "BR_SOURCE_DIR": str(tmp_path),
        "BR_NAME": "site", "BR_REPORT_URL": "", "GITHUB_REPOSITORY": "me/shop", "GITHUB_TOKEN": "x",
    }  # fmt: skip
    done = subprocess.run(
        ["bash", str(ROOT / "action" / "repair.sh")], env=env, capture_output=True, text=True
    )
    assert done.returncode == 0 and "::warning::" in done.stdout
