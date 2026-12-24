# BharatReady

Finds the bugs that appear when a website is shown in Indian languages: cut-off Tamil buttons, Hindi vowel signs shaved off by tight line spacing, English left untranslated, and prices like ₹123,456 instead of ₹1,23,456.

It opens your site in a real browser at phone size, measures every piece of text, and writes a report with screenshots.

**Status:** early development. The checker and the GitHub Action are built. Translation-meaning checks and tested fixes come next; see the [plan](docs/PLAN.md).

## What it checks

| Check | Example |
|---|---|
| Cut-off text | A long Tamil label that does not fit its button |
| Clipped letters | The top of `की` missing because of `line-height: 1` |
| Missing font | Empty boxes instead of letters |
| Not translated | "Free delivery" on a Hindi page |
| Wrong format | `₹123,456`, or a date with the month first |
| Raw placeholder | `नमस्ते {name}` |

It also opens the English page as a control. Problems that English has too are listed separately, because translation did not cause them.

## Use it on your pull requests

```yaml
- uses: RishabhPR77/BharatReady@v1
  with:
    url: http://localhost:3000/{lang}/
    languages: hi,ta
```

It fails only on problems the pull request adds, and keeps one comment up to date. [Full setup](docs/ACTION.md).

## Try it on your computer

You need [uv](https://docs.astral.sh/uv/) and Python 3.11 or newer.

```
uv sync
uv run playwright install chromium
uv run demo-shop
```

In a second terminal:

```
uv run bharatready check "http://127.0.0.1:8800/{lang}/" --langs hi,ta
```

The demo shop has no known bugs, so this finds nothing. To plant a few, put this in place of the address:

```
http://127.0.0.1:8800/{lang}/cart?bugs=[{"target":"cart.title","css":"line-height:0.9;overflow:hidden"}]
```

On Windows, you can skip the browser download by setting `BHARATREADY_CHANNEL` to `msedge`.

## Check your own site

Only test sites you own or have permission to test.

| Your site picks the language from | Use |
|---|---|
| The path | `"https://example.in/{lang}/"` |
| The query | `"https://example.in/?lang={lang}"` |
| A cookie | `"https://example.in/" --cookie site_lang` |
| The browser | `"https://example.in/"` |

BharatReady does not follow links such as `/logout` or `/delete`, and it blocks every request that could change data (POST, PUT, PATCH, DELETE). If your pages load data with POST, allow that address with `--allow-request`.

Exit codes: `0` passed, `1` found problems, `2` some pages could not be checked.

## How accurate is it?

Held-out half of the planted-bug benchmark, 24 December 2026, Chromium 161 on Linux with Noto fonts. Recall is how many bugs were caught. Precision is how many reports were real.

| Check | Language | Bugs | Look-alikes | Recall (95% range) | Precision (95% range) |
|---|---|---|---|---|---|
| Clipped letters | Hindi | 42 | 71 | 100.0% (92%–100%) | 100.0% (92%–100%) |
| Clipped letters | Tamil | 91 | 52 | 100.0% (96%–100%) | 100.0% (96%–100%) |
| Cut-off text | Hindi | 84 | 46 | 100.0% (96%–100%) | 98.8% (94%–100%) |
| Cut-off text | Tamil | 84 | 49 | 100.0% (96%–100%) | 100.0% (96%–100%) |
| Wrong format | Hindi | 17 | 11 | 100.0% (82%–100%) | 100.0% (82%–100%) |
| Wrong format | Tamil | 21 | 14 | 100.0% (85%–100%) | 100.0% (85%–100%) |
| Raw placeholder | Hindi | 29 | 8 | 100.0% (88%–100%) | 100.0% (88%–100%) |
| Raw placeholder | Tamil | 40 | 9 | 100.0% (91%–100%) | 100.0% (91%–100%) |
| Missing font | Hindi | 10 | 6 | 100.0% (72%–100%) | 100.0% (72%–100%) |
| Missing font | Tamil | 14 | 6 | 100.0% (78%–100%) | 100.0% (78%–100%) |
| Not translated | Hindi | 17 | 17 | 100.0% (82%–100%) | 100.0% (82%–100%) |
| Not translated | Tamil | 20 | 16 | 100.0% (84%–100%) | 100.0% (84%–100%) |

It also raised no false alarms on 48 views of clean pages, on phone and desktop sizes.

These bugs were planted by this project in its own demo shop, so expect lower scores on real sites. [How the benchmark works](docs/BENCHMARK.md).

## Known limits

- Text inside iframes and shadow DOM is not checked.
- Overlapping elements are not detected.
- WebSocket messages are not blocked, only ordinary requests.
- Tests cover Hindi and Tamil. Other Indian scripts are only checked for fonts.

## Development

```
uv run pytest
uv run ruff check .
uv run mypy
uv run bharatready-bench --smoke
```

MIT licence.
