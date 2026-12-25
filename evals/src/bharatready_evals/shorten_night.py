"""Makes the shortening model from start to finish: data, training, then the comparison.

It takes several hours, so it keeps the computer awake and goes on after an interruption with
the next unfinished step. Everything it prints is also in training/night.txt.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from bharatready_evals.shorten_data import FOLDER

LARGE = (
    "ggml-org/gemma-4-E2B-it-GGUF", "gemma-4-E2B-it-Q4_0.gguf",
    "2a8538c2e2d4687953a86c422c7c623cfd022880",
)  # fmt: skip
IMAGE, NAME, PORT = "ghcr.io/ggml-org/llama.cpp:server", "bharatready-large", 8099


def on_battery() -> bool:
    """Only known on Windows, where this is most likely to be a laptop."""
    if sys.platform != "win32":
        return False
    status = (ctypes.c_ubyte * 12)()
    ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status))
    return status[0] == 0


def stay_awake(on: bool) -> None:
    if sys.platform == "win32":
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000001 if on else 0x80000000)


def fetch_large(tries: int = 60) -> Path | None:
    """Every try goes on where the last one stopped."""
    from huggingface_hub import hf_hub_download

    for _ in range(tries):
        try:
            found = hf_hub_download(LARGE[0], LARGE[1], revision=LARGE[2], token=False)
            return Path(found).resolve()
        except Exception as error:
            print(f"Download interrupted ({type(error).__name__}), trying again", flush=True)
            time.sleep(5)
    return None


class Night:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.log = folder / "night.txt"

    def say(self, text: str) -> None:
        print(text, flush=True)
        with self.log.open("a", encoding="utf8") as file:
            file.write(text + "\n")

    def step(self, name: str, *args: str) -> bool:
        """Run one step once. A finished step is not repeated."""
        mark = self.folder / f"{name}.done"
        if mark.exists():
            self.say(f"{name}: already done")
            return True
        self.say(f"\n== {name}, {time.strftime('%H:%M')}")
        command = [sys.executable, "-X", "utf8", "-m", *args, "--folder", str(self.folder)]
        with subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf8"
        ) as run:
            assert run.stdout
            for line in run.stdout:
                self.say(line.rstrip())
        if run.returncode:
            self.say(f"{name} failed with code {run.returncode}")
            return False
        mark.touch()
        return True

    def large(self, score: list[str]) -> None:
        """Score a general model about ten times the size, if Docker is running."""
        docker = shutil.which("docker")
        if not docker or subprocess.run([docker, "info"], capture_output=True).returncode:
            self.say("\nDocker is not running, so the large model was not compared.")
            return
        path = fetch_large()
        if not path:
            self.say("\nThe large model could not be downloaded, so it was not compared.")
            return
        subprocess.run([docker, "rm", "-f", NAME], capture_output=True)
        started = subprocess.run(
            [docker, "run", "-d", "--rm", "--name", NAME, "-p", f"127.0.0.1:{PORT}:8080",
             "-v", f"{path}:/model.gguf:ro", IMAGE, "-m", "/model.gguf", "-c", "4096",
             "--reasoning-budget", "0", "--temp", "0"],
            capture_output=True, encoding="utf8",
        )  # fmt: skip
        if started.returncode:
            self.say(f"The large model did not start: {started.stderr[-300:]}")
            return
        try:
            for _ in range(120):
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=5) as a:
                        if json.load(a).get("status") == "ok":
                            break
                except OSError:
                    pass
                time.sleep(3)
            else:
                self.say("The large model did not get ready.")
                return
            for split in ("test", "shop"):
                self.step(f"large-{split}", *score, "--split", split,
                          "--ways", f"large=http://127.0.0.1:{PORT}/v1")  # fmt: skip
        finally:
            subprocess.run([docker, "rm", "-f", NAME], capture_output=True)


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, default=FOLDER)
    parser.add_argument("--minutes", type=float, default=120, help="training time")
    parser.add_argument("--each", type=int, default=60, help="test texts per language")
    parser.add_argument("--sample", type=int, help="fewer training texts, for a trial")
    parser.add_argument("--base", help="start from another model, for a trial")
    args = parser.parse_args()
    if on_battery():
        raise SystemExit("Plug in the charger first. This takes several hours.")
    args.folder.mkdir(parents=True, exist_ok=True)
    night = Night(args.folder)
    few = ["--sample", str(args.sample)] if args.sample else []
    base = ["--base", args.base] if args.base else []
    score = ["bharatready_evals.shorten_score", "--each", str(args.each)]
    stay_awake(True)
    try:
        ready = night.step("data", "bharatready_evals.shorten_data", *few) and night.step(
            "train", "bharatready_evals.shorten_train", "--minutes", str(args.minutes), *base
        )
        if ready:
            for split in ("test", "shop"):
                night.step(f"score-{split}", *score, *base, "--split", split, "--ways", "base,ours")
            night.large(score)
        night.say(f"\nFinished at {time.strftime('%H:%M')}. The results are in {night.log}.")
    finally:
        stay_awake(False)


if __name__ == "__main__":
    main()
