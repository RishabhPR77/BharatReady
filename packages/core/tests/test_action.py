"""Runs the Action's own scripts against the demo shop, as a GitHub job would."""

import json
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from demo_shop.server import serve

pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the Action needs Linux"),
]
SCRIPTS = Path(__file__).parents[3] / "action"
BUG = '?bugs=[{"target":"cart.title","css":"line-height:0.9;overflow:hidden"}]'


@pytest.fixture
def base() -> Iterator[str]:
    server: ThreadingHTTPServer = serve()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/{{lang}}/cart"
    server.shutdown()


@pytest.fixture
def temp(tmp_path: Path) -> Path:
    (tmp_path / "bharatready-venv").symlink_to(sys.prefix)
    return tmp_path


def check(temp: Path, url: str, event: str, **changes: str) -> tuple[dict[str, str], str]:
    output = temp / "output"
    output.write_text("")
    env = os.environ | {
        "RUNNER_TEMP": str(temp), "GITHUB_OUTPUT": str(output), "GITHUB_EVENT_NAME": event,
        "BR_URL": url, "BR_LANGUAGES": "hi", "BR_SOURCE": "en", "BR_FAIL_ON": "breaks",
        "BR_MAX_PAGES": "1", "BR_COOKIE": "", "BR_KEEP": "", "BR_ALLOW_REQUESTS": "",
        "BR_WAIT": "5", "BR_NAME": "site",
    } | changes  # fmt: skip
    done = subprocess.run(
        ["bash", str(SCRIPTS / "check.sh")], env=env, capture_output=True, text=True, timeout=60
    )
    pairs = [line.split("=", 1) for line in output.read_text().splitlines()]
    return dict(pairs) | {"exit": str(done.returncode)}, done.stdout + done.stderr


def save_baseline(temp: Path, out: dict[str, str]) -> None:
    folder = temp / "bharatready-baseline" / "site"
    folder.mkdir(parents=True)
    (folder / "report.json").write_bytes(Path(out["json"]).read_bytes())


def test_explore_and_fix_settings(temp: Path, base: str, tmp_path: Path) -> None:
    url = base.partition("{lang}")[0] + "{lang}/widgets"
    more = {"BR_EXPLORE": "true", "BR_FIX": "true", "BR_SOURCE_DIR": str(tmp_path)}
    out, log = check(temp, url, "pull_request", **more)
    assert out["result"] == "problems" and "1 of 1 layout problems have a tested repair" in log
    assert (Path(out["json"]).parent / "fixes.css").is_file()


def test_ai_without_a_key_is_skipped(temp: Path, base: str) -> None:
    """GitHub gives no secrets to pull requests from forks. The other checks must still run."""
    out, log = check(temp, base, "pull_request", BR_AI_MODEL="openai:some-model", BR_AI_KEY="")
    assert out["result"] == "passed" and "AI review is off" in log


def test_clean_pull_request_passes(temp: Path, base: str) -> None:
    out, _ = check(temp, base, "pull_request")
    assert (out["code"], out["result"]) == ("0", "passed")
    assert Path(out["html"]).name == "bharatready-site.html"


def test_new_bug_fails_the_pull_request(temp: Path, base: str) -> None:
    clean, _ = check(temp, base, "push")
    save_baseline(temp, clean)
    out, _ = check(temp, base + BUG, "pull_request")
    assert (out["code"], out["result"]) == ("1", "problems")
    assert "data:image/png;base64," in Path(out["html"]).read_text("utf-8")


def test_existing_bug_does_not_fail_later_pull_requests(temp: Path, base: str) -> None:
    first, log = check(temp, base + BUG, "push")
    assert first["code"] == "0" and "starting point" in log
    save_baseline(temp, first)
    out, _ = check(temp, base + BUG, "pull_request")
    assert out["code"] == "0"


def test_site_that_is_down_is_incomplete(temp: Path) -> None:
    out, _ = check(temp, "http://127.0.0.1:9/{lang}/", "pull_request", BR_WAIT="1")
    assert (out["code"], out["result"]) == ("2", "incomplete")


@pytest.mark.parametrize(
    "changes",
    [
        {"BR_NAME": "../x"},
        {"BR_URL": "not-an-address"},
        {"BR_LANGUAGES": "xx"},
        {"BR_FAIL_ON": "all"},
    ],
)
def test_wrong_settings_stop_the_job(temp: Path, base: str, changes: dict[str, str]) -> None:
    out, log = check(temp, base, "pull_request", **changes)
    assert out["exit"] == "1" and "::error::" in log


def test_settings_cannot_run_commands(temp: Path, base: str) -> None:
    trap = temp / "trap"
    check(temp, base, "pull_request", BR_KEEP=f"$(touch {trap})", BR_COOKIE=f"`touch {trap}`")
    assert not trap.exists()


@pytest.mark.parametrize("pull", ["", "7"])
def test_publish_never_fails_the_job(temp: Path, base: str, pull: str) -> None:
    out, _ = check(temp, base, "pull_request")
    summary = temp / "summary"
    env = os.environ | {
        "RUNNER_TEMP": str(temp), "GITHUB_STEP_SUMMARY": str(summary), "BR_NAME": "site",
        "BR_JSON": out["json"], "BR_REPORT_URL": "https://github.com/r", "BR_PULL": pull,
        "GITHUB_TOKEN": "t", "GITHUB_REPOSITORY": "me/shop", "GITHUB_API_URL": "http://127.0.0.1:9",
    }  # fmt: skip
    done = subprocess.run(
        ["bash", str(SCRIPTS / "publish.sh")], env=env, capture_output=True, text=True, timeout=30
    )
    assert done.returncode == 0, done.stderr
    assert "no new problems" in summary.read_text("utf-8")
    assert ("::warning::" in done.stdout) == bool(pull)


@pytest.mark.parametrize("permitted", [True, False])
def test_results_are_sent_to_the_website(temp: Path, base: str, permitted: bool) -> None:
    seen: list[tuple[str, str, bytes]] = []

    class Fake(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            pass

        def answer(self) -> None:
            body = self.rfile.read(int(self.headers.get("content-length") or 0))
            seen.append((self.path, self.headers["authorization"], body))
            raw = json.dumps({"value": "signed", "url": "https://dash.example/en/runs/1"}).encode()
            self.send_response(200)
            self.send_header("content-length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        do_GET = do_POST = answer

    server = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    site = f"http://127.0.0.1:{server.server_port}"
    out, _ = check(temp, base, "push")
    env = os.environ | {
        "RUNNER_TEMP": str(temp), "GITHUB_STEP_SUMMARY": str(temp / "summary"), "BR_NAME": "site",
        "BR_JSON": out["json"], "BR_REPORT_URL": "", "BR_PULL": "", "BR_DASHBOARD": site + "/",
    }  # fmt: skip
    if permitted:
        env |= {"ACTIONS_ID_TOKEN_REQUEST_URL": site + "/token?v=1",
                "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "job"}  # fmt: skip
    done = subprocess.run(
        ["bash", str(SCRIPTS / "publish.sh")], env=env, capture_output=True, text=True, timeout=30
    )
    server.shutdown()
    assert done.returncode == 0, done.stderr
    if not permitted:
        assert not seen and "no id-token: write" in done.stdout
        return
    assert "Dashboard: https://dash.example/en/runs/1" in done.stdout, done.stdout + done.stderr
    assert [(p, a) for p, a, _ in seen] == [
        (f"/token?v=1&audience={site}", "bearer job"), ("/api/reports", "Bearer signed"),
    ]  # fmt: skip
    assert json.loads(seen[1][2])["pages_checked"] == 2


def test_report_is_valid_json(temp: Path, base: str) -> None:
    out, _ = check(temp, base, "pull_request")
    assert json.loads(Path(out["json"]).read_text("utf-8"))["pages_checked"] == 2
