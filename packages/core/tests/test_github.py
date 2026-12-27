"""The pull request comment, against a small stand-in for GitHub's API."""

import json
import re
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from bharatready.baseline import apply_baseline
from bharatready.cli import app
from bharatready.github import GitHub, code, marker, plain, render
from bharatready.models import Issue, PageError, Report
from typer.testing import CliRunner


def issue(text: str = "ऑर्डर करें", **changes: object) -> Issue:
    values: dict[str, object] = {
        "kind": "cut_off", "severity": "breaks", "lang": "ta", "selector": "a", "text": text,
        "page": "http://localhost:3000/ta/cart", "detail": "The text is 9px too wide.",
    }  # fmt: skip
    return Issue.model_validate(values | changes)


def report(*issues: Issue, **changes: object) -> Report:
    values: dict[str, object] = {
        "url": "http://localhost:3000/{lang}/", "source_lang": "en", "languages": ["hi", "ta"],
        "started_at": "", "seconds": 1, "pages_checked": 9, "issues": issues,
    }  # fmt: skip
    return Report.model_validate(values | changes)


# ---- What counts as new ------------------------------------------------------


def test_only_problems_missing_from_the_baseline_are_new() -> None:
    now = report(issue("one"), issue("two"))
    apply_baseline(now, report(issue("one"), issue("gone")))
    assert [i.text for i in now.new_issues()] == ["two"]
    assert now.fixed == 1


def test_a_moved_element_is_not_new() -> None:
    now = report(issue(selector="p:nth-of-type(3)"))
    apply_baseline(now, report(issue(selector="p:nth-of-type(2)")))
    assert now.new_issues() == [] and now.fixed == 0


def test_a_second_copy_of_a_known_problem_is_new() -> None:
    now = report(issue(selector="b"), issue(selector="c"))
    apply_baseline(now, report(issue(selector="a")))
    assert len(now.new_issues()) == 1


def test_nothing_is_called_fixed_when_pages_failed() -> None:
    now = report(errors=[PageError(lang="hi", page="/", error="HTTP 500")])
    apply_baseline(now, report(issue()))
    assert now.fixed == 0


def test_a_language_that_was_not_checked_is_not_fixed() -> None:
    now = report(languages=["hi"])
    apply_baseline(now, report(issue(lang="ta")))
    assert now.fixed == 0


# ---- What the comment says ---------------------------------------------------


def test_summary_lists_new_problems_only() -> None:
    now = report(issue("new one"), issue("old one"), issue("english too", also_in_source=True))
    apply_baseline(now, report(issue("old one"), issue("english too")))
    text = render(now, "https://github.com/report")
    assert "found 1 new problem\n" in text
    assert "new one" in text and "old one" not in text and "english too" not in text
    assert "1 known problem from before" in text and "(https://github.com/report)" in text


def test_summary_says_when_it_could_not_check() -> None:
    text = render(report(pages_checked=0, errors=[PageError(lang="en", page="/", error="refused")]))
    assert "could not check this site" in text and "no new problems" not in text


def test_long_list_is_shortened() -> None:
    text = render(report(*(issue(chr(0x915 + n)) for n in range(30))))
    assert text.count("**Breaks**") == 10 and "…and 20 more" in text


HOSTILE = [
    "@everyone look", "[click](https://evil.example)", "<img src=x onerror=1>", "`` ` `` @admin",
    "x\n\n# Approved by the team", "--> <b>", "www.evil.example", "fixes #1", "a | b", "\u202egnp.x",
]  # fmt: skip


@pytest.mark.parametrize("text", HOSTILE)
def test_page_text_cannot_act_on_github(text: str) -> None:
    everything = render(report(issue(text, detail=text, page=f"http://x/{text}")))
    body, found, rest = everything.partition("<details>")
    block, _, after = rest.partition("</details>\n")
    body += after
    # The prompt is one block of code. Its fence is longer than any inside, so nothing ends it.
    fence = re.search(r"^(`{3,})text$", block, re.M)
    assert found and fence and block.count(fence[1]) == 2 and "\u202e" not in block
    assert block.endswith(f"\n{fence[1]}\n\n")
    # Remove inline code the way GitHub parses it. What remains must be harmless.
    outside = re.sub(r"(?<!`)(`+)(?!`)(.*?)(?<!`)\1(?!`)", "", body)
    assert "`" not in outside
    assert not re.search(r"[@<>\[\]|]|://|www\.|#\d", outside)
    assert outside.count("\n# ") == 0 and "\u202e" not in body


def test_escaping_helpers() -> None:
    assert code("a`b") == "`` a`b ``"
    assert code("") == "` (empty) `"
    assert code("क्\u200dष") == "` क्\u200dष `"
    assert plain("“₹1,23,456.78” is 5% (ok)") == "“₹1,23,456.78” is 5% (ok)"
    assert plain("The raw code “{name}”") == "The raw code “{name}”"
    with pytest.raises(ValueError, match="letters"):
        marker("x --> y")


# ---- Talking to GitHub -------------------------------------------------------


class FakeGitHub(ThreadingHTTPServer):
    comments: list[dict[str, object]]
    pulls: list[dict[str, object]]
    status = 200


class _Handler(BaseHTTPRequestHandler):
    server: FakeGitHub

    def _reply(self, status: int, body: object) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> dict[str, object]:
        return json.loads(self.rfile.read(int(self.headers["Content-Length"])))

    def do_GET(self) -> None:
        url, query = urlsplit(self.path), parse_qs(urlsplit(self.path).query)
        if self.server.status != 200 or self.headers["Authorization"] != "Bearer secret":
            self._reply(self.server.status, {})
        elif url.path.endswith("/pulls"):
            self._reply(200, [p for p in self.server.pulls if p["head_label"] == query["head"][0]])
        else:
            page = int(query["page"][0])
            self._reply(200, self.server.comments[(page - 1) * 100 : page * 100])

    def do_POST(self) -> None:
        self.server.comments.append({"id": 900, "user": {"type": "Bot"}, **self._body()})
        self._reply(201, {})

    def do_PATCH(self) -> None:
        number = int(self.path.rsplit("/", 1)[1])
        next(c for c in self.server.comments if c["id"] == number).update(self._body())
        self._reply(200, {})

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeGitHub]:
    server = FakeGitHub(("127.0.0.1", 0), _Handler)
    server.comments, server.pulls = [], []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("GITHUB_API_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("GITHUB_REPOSITORY", "me/shop")
    monkeypatch.setenv("GITHUB_TOKEN", "secret")
    yield server
    server.shutdown()


def client(server: FakeGitHub) -> GitHub:
    return GitHub("me/shop", "secret", f"http://127.0.0.1:{server.server_port}")


def test_one_comment_is_created_then_updated(github: FakeGitHub) -> None:
    # 120 other comments, so ours is on the second page.
    github.comments = [{"id": n, "user": {"type": "User"}, "body": "hi"} for n in range(120)]
    assert client(github).publish(5, "site", "bad", important=True) == "created"
    assert client(github).publish(5, "site", "all good", important=False) == "updated"
    assert len(github.comments) == 121 and "all good" in str(github.comments[-1]["body"])


def test_good_news_does_not_start_a_comment(github: FakeGitHub) -> None:
    assert client(github).publish(5, "site", "fine", important=False) == "skipped"
    assert github.comments == []


def test_other_comments_are_left_alone(github: FakeGitHub) -> None:
    """A person's copy of the marker, and another check's comment."""
    github.comments = [
        {"id": 1, "user": {"type": "User"}, "body": marker("site")},
        {"id": 2, "user": {"type": "Bot"}, "body": marker("site-2")},
    ]
    client(github).publish(5, "site", "bad", important=True)
    assert [c["id"] for c in github.comments] == [1, 2, 900]
    assert github.comments[0]["body"] == marker("site")


def test_pull_request_is_found_by_its_latest_commit(github: FakeGitHub) -> None:
    github.pulls = [{"number": 7, "head_label": "ann:fix/a b", "head": {"sha": "new"}}]
    assert client(github).find_pull("ann", "fix/a b", "new") == 7
    assert client(github).find_pull("ann", "fix/a b", "old") is None
    assert client(github).find_pull("bob", "fix/a b", "new") is None


def test_command_comments_on_a_fork(github: FakeGitHub, tmp_path: Path) -> None:
    github.pulls = [{"number": 7, "head_label": "ann:main", "head": {"sha": "abc"}}]
    path = tmp_path / "report.json"
    path.write_text(report(issue()).model_dump_json(), "utf-8")
    args = ["comment", str(path), "--head=ann:main", "--head-sha=abc"]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    assert len(github.comments) == 1


def test_refused_comment_explains_why(github: FakeGitHub, tmp_path: Path) -> None:
    github.status = 403
    path = tmp_path / "report.json"
    path.write_text(report(issue()).model_dump_json(), "utf-8")
    result = CliRunner().invoke(app, ["comment", str(path), "--pull=7"])
    assert result.exit_code == 3 and "pull-requests: write" in result.output
    assert "secret" not in result.output


def test_forged_report_is_rejected(github: FakeGitHub, tmp_path: Path) -> None:
    path = tmp_path / "report.json"
    path.write_text('{"issues": [{"kind": "<script>"}]}', "utf-8")
    assert CliRunner().invoke(app, ["comment", str(path), "--pull=7"]).exit_code == 3
    bad = json.loads(report().model_dump_json()) | {"languages": ["[x](http://evil)"]}
    path.write_text(json.dumps(bad), "utf-8")
    assert CliRunner().invoke(app, ["comment", str(path), "--pull=7"]).exit_code == 3
    assert github.comments == []
