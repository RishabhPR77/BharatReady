"""Makes the example report from real checks of the demo shop with planted mistakes.

Run it in the Docker image, so that fonts and browser are the usual ones:
    python apps/web/make_demo.py apps/web/src/bharatready_web/demo
"""

from __future__ import annotations

import asyncio
import json
import shutil
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import demo_shop.server as shop
from bharatready.baseline import apply_baseline
from bharatready.models import Report
from bharatready.runner import Options, run

NARROW = "width:110px;white-space:nowrap;overflow:hidden;display:block"
FLAT = "line-height:0.95;overflow:hidden"
Bug = tuple[str, dict[str, str]]
# (language, mistake). Each round fixes some of them, as a real team would.
FIRST: list[Bug] = [
    ("hi", {"target": "cart.checkout", "css": NARROW}),
    ("hi", {"target": "home.title", "css": FLAT}),
    ("hi", {"target": "account.orders", "text": "Your orders"}),
    ("hi", {"target": "checkout.title", "text": "Checkout"}),
    ("hi", {"target": "account.amount", "text": "₹123,456"}),
    ("ta", {"target": "cart.checkout", "css": NARROW}),
    ("ta", {"target": "checkout.pay", "css": NARROW}),
    ("ta", {"target": "home.offer", "text": "வணக்கம் {name}"}),
    ("ta", {"target": "help.title", "css": FLAT}),
    ("bn", {"target": "home.title", "css": FLAT}),
    ("bn", {"target": "account.orders", "text": "Your orders"}),
]
SECOND = [b for n, b in enumerate(FIRST) if n not in (3, 8, 10)]
THIRD = [b for n, b in enumerate(FIRST) if n in (0, 1, 4, 5, 7)] + [
    ("bn", {"target": "account.track", "css": NARROW.replace("110px", "80px")})
]


def planted(bugs: list[Bug], original: Callable[..., Any]) -> Callable[..., Any]:
    def render(lang: str, path: str, _: Any = None) -> Any:
        return original(lang, path, [b for code, b in bugs if code == lang])

    return render


async def main(out: Path) -> None:
    server = shop.serve(8801)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    original, history, last = shop.render, [], None
    images = out / "work"
    for number, bugs in enumerate((FIRST, SECOND, THIRD)):
        shutil.rmtree(images, ignore_errors=True)
        shop.render = planted(bugs, original)
        report = await run(
            Options(url="http://127.0.0.1:8801/{lang}/", languages=["hi", "ta", "bn"], fix=True,
                    out=images)
        )  # fmt: skip
        if last:
            apply_baseline(report, last)
        last = report
        history.append(
            {
                # When it was really made. The rounds are minutes apart, not weeks.
                "created_at": report.started_at,
                "scores": report.scores(),
                "problems": len(report.translation_issues()),
            }
        )
        print(number, history[-1], [(i.lang, i.kind, bool(i.fix)) for i in report.issues])
    assert last
    shutil.rmtree(out / "images", ignore_errors=True)
    shutil.move(images / "screenshots", out / "images")
    shutil.rmtree(images)
    text = json.dumps({"runs": history, "report": last.model_dump(mode="json")},
                      ensure_ascii=False, indent=1)  # fmt: skip
    # The shop only exists while this program runs, so it gets a name instead of an address.
    text = text.replace("http://127.0.0.1:8801", "https://demo-shop.example")
    Report.model_validate(json.loads(text)["report"])
    (out / "history.json").write_text(text + "\n", "utf-8", newline="\n")


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1])))
