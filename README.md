<img src="apps/web/src/bharatready_web/static/logo.png" alt="" width="96">

# BharatReady

**Try it: [bharatready.vercel.app](https://bharatready.vercel.app)** (the start page shows a check step by step, without an account)

Finds the bugs that appear when a website is shown in Indian languages: cut-off Tamil buttons, Hindi vowel signs shaved off by tight line spacing, English left untranslated, and prices like ₹123,456 instead of ₹1,23,456.

It opens your site in a real browser at phone size, measures every piece of text, and writes a report with screenshots. Tick the problems you want to fix, and the report gives you one ready prompt for your AI assistant.

**Status:** the checker, the GitHub Action, the hosted website and the MCP server work. What is left is in the [plan](docs/PLAN.md).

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

It is on the [GitHub Marketplace](https://github.com/marketplace/actions/bharatready), free for public repositories.

```yaml
- uses: RishabhPR77/BharatReady@v1
  with:
    url: http://localhost:3000/{lang}/
    languages: hi,ta
```

It fails only on problems the pull request adds, and keeps one comment up to date. It can also open a pull request with the CSS repairs that worked in the browser, for you to review. [Full setup](docs/ACTION.md).

## Check your website in one line

With [uv](https://docs.astral.sh/uv/getting-started/installation/), nothing else to install. It is [on PyPI](https://pypi.org/project/bharatready/):

```
uvx bharatready check "https://your-site.in/{lang}/" --langs hi,ta --fix
```

Put `{lang}` where the language goes in your address. The first run also downloads the browser. Only check sites you own or have permission to test.

## Try the demo shop

This runs from the source code. You need [uv](https://docs.astral.sh/uv/) and Python 3.11 or newer.

```
uv sync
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

## Look behind menus and dialogs

```
uv run bharatready check "https://example.in/{lang}/" --explore
```

`--explore` also opens menus, tabs and dialogs. It finds them once in the original language, then repeats the same clicks in every other language.

Nothing on your site should change while it clicks:

- Requests that could change data are blocked in the browser, including WebSocket messages and addresses such as `?action=delete`.
- Buttons with labels such as "Delete" or "भुगतान करें" are not clicked, and forms are not submitted.
- Confirmation boxes are always declined.

A site can still change data on an ordinary-looking GET address, which no tool can recognise. Use a test copy of your site if you can.

**Pages behind a login.** Sign in yourself in a normal window, including any one-time code:

```
uv run bharatready login "https://example.in/login"
uv run bharatready check "https://example.in/{lang}/" --explore --session bharatready-session.json
```

BharatReady never sees your password, but the saved file works like one. Use a test account, never commit the file, and delete it afterwards.

## Repair layout problems

```
uv run bharatready check "https://example.in/{lang}/" --fix --source-dir path/to/your/code
```

`--fix` tries small CSS changes for cut-off text and clipped letters. It keeps one only if the problem is gone, no text is lost or covered, and the page does not scroll sideways. Then it opens every page again with all the repairs together.

Each rule applies to one language, such as `.button:lang(ta)`, so your original pages stay the same. You get `fixes.css` and, with `--source-dir`, a `fixes.patch` to review and apply with `git apply`. Your files are never edited.

## Use it from an AI assistant

Claude Code, VS Code, Cursor and other assistants can run the checks through the built-in MCP server, and prove their own repairs. For a site that is online, there is nothing to install: add `https://bharatready.vercel.app/mcp` as a connector in Claude and sign in. For a site you are still building, one line starts the server on your computer. [How to set it up](docs/MCP.md).

[![Video: can Claude repair a cut-off Tamil button?](docs/images/claude-video.jpg)](https://bharatready.vercel.app/en/guide#claude)

*Click the picture to watch it on the website: Claude finds a cut-off Tamil button in our test shop, repairs it and checks again. The score goes from 87 to 100 (29 seconds, no sound; the waiting is sped up).*

## Website

**Live: [bharatready.vercel.app](https://bharatready.vercel.app).** It runs on free hosting, so the first visit can take a few seconds and each check goes on only while its page is open.

The same checks without installing anything: sign in with your email or GitHub, enter an address, and watch the report fill up. It works in English and 12 Indian languages, and has a public example report.

Try it on your computer with Docker, then open <http://localhost:8000>:

```
docker compose up --build
```

Without a GitHub sign-in set up, it shows only the example. [docs/DEPLOY.md](docs/DEPLOY.md) explains how to add that and how to host it for free.

## Use your own AI model

This is optional. Everything else works without it.

```
uv run bharatready ai setup
uv run bharatready check "https://example.in/{lang}/" --back-translate --fix --ai
```

`ai setup` asks for a provider and your own key. It then asks that provider which models your key can use **today** and lets you pick one, so a retired model is not offered. It saves your choice only after a small test request works.

| Provider | Good to know |
|---|---|
| Google Gemini | `gemini-helium` has a free tier |
| Anthropic Claude, OpenAI, xAI Grok, Mistral, DeepSeek, Cerebras | Your own account |
| Groq | A different company from xAI's Grok |
| OpenRouter | One key for many companies' models, some of them free |
| Sarvam AI | Made in India for Indian languages |
| Ollama | Runs on your computer: free, private, no key |

With `--ai`, the model can do three things:

- **A second opinion** on unclear meanings and glossary cases, in simple English. Use it with `--meaning` or `--back-translate`, which find those cases.
- **Reading every translation** with `--ai-meaning`, without downloading the local models. This is what the website does.
- **Shorter wording** with `--fix`, for text that no style change can fit. Each suggestion must keep the numbers and placeholders, and is measured on the page first.

What it cannot do:

- **It cannot change a result.** A page could contain text that tries to give the model orders. So its answer is only advice: it cannot hide a problem, change how serious it is, or pass or fail a check.
- **It cannot spend without a limit.** One run makes 20 requests at most. Change this with `--ai-limit`.

**Your key** is kept in your computer's password store, never in a file or a report. On a server, set the provider's variable, such as `GEMINI_API_KEY`. Delete a saved key with `bharatready ai forget gemini`.

**Your text:** except with Ollama, the texts in question go to the company you chose. Be careful with pages behind a login, because they can hold personal data. Free tiers may also use your text to improve their products.

## Check what the translations say

Numbers and words such as "not" are compared with the English on every run. Two more checks are optional.

**Your approved words.** List them in a CSV file with the columns `term`, `lang`, `approved`, `avoid` and `notes`. Separate several words with `|`. [Example](apps/demo-shop/glossary.csv).

```
uv run bharatready check "https://example.in/{lang}/" --glossary glossary.csv
```

**Meaning.** `--meaning` compares each text with its English using [LaBSE](https://huggingface.co/sentence-transformers/LaBSE), a free model. It downloads about 0.5 GB once and then runs on your computer, so your text is not sent anywhere. Its results only ever say "needs review". Outside this repository, install `bharatready[meaning]`.

**Back-translation.** `--back-translate` does the same, and also translates each text back to English with [IndicTrans2](https://huggingface.co/ai4bharat/indictrans2-indic-en-dist-200M), a free model from AI4Bharat. It is slower but catches more, and the report shows the English, so you can judge a text in a language you do not read. It also runs on your computer. To set it up:

1. Accept the model's terms on its page. This shares your Hugging Face username and email with AI4Bharat.
2. Sign in with `hf auth login`.
3. Install `bharatready[back-translation]`. The model is a 0.9 GB download.

You can also check translation files without opening a browser:

```
uv run bharatready files "locales/{lang}.json" --langs hi,ta --glossary glossary.csv
```

## How accurate is it?

Held-out half of the planted-bug benchmark, 24 December 2026, Chromium 161 on Linux with Noto fonts. Recall is how many bugs were caught. Precision is how many reports were real.

| Check | Language | Bugs | Look-alikes | Recall (95% range) | Precision (95% range) |
|---|---|---|---|---|---|
| Clipped letters | Bengali | 5 | 84 | 100.0% (57%–100%) | 100.0% (57%–100%) |
| Clipped letters | Hindi | 42 | 71 | 100.0% (92%–100%) | 100.0% (92%–100%) |
| Clipped letters | Tamil | 91 | 52 | 100.0% (96%–100%) | 100.0% (96%–100%) |
| Cut-off text | Bengali | 90 | 49 | 100.0% (96%–100%) | 100.0% (96%–100%) |
| Cut-off text | Hindi | 84 | 46 | 100.0% (96%–100%) | 98.8% (94%–100%) |
| Cut-off text | Tamil | 84 | 49 | 100.0% (96%–100%) | 100.0% (96%–100%) |
| Wrong format | Bengali | 17 | 9 | 100.0% (82%–100%) | 100.0% (82%–100%) |
| Wrong format | Hindi | 17 | 11 | 100.0% (82%–100%) | 100.0% (82%–100%) |
| Wrong format | Tamil | 21 | 14 | 100.0% (85%–100%) | 100.0% (85%–100%) |
| Raw placeholder | Bengali | 24 | 7 | 100.0% (86%–100%) | 100.0% (86%–100%) |
| Raw placeholder | Hindi | 29 | 8 | 100.0% (88%–100%) | 100.0% (88%–100%) |
| Raw placeholder | Tamil | 40 | 9 | 100.0% (91%–100%) | 100.0% (91%–100%) |
| Missing font | Bengali | 11 | 7 | 100.0% (74%–100%) | 100.0% (74%–100%) |
| Missing font | Hindi | 10 | 6 | 100.0% (72%–100%) | 100.0% (72%–100%) |
| Missing font | Tamil | 14 | 6 | 100.0% (78%–100%) | 100.0% (78%–100%) |
| Not translated | Bengali | 16 | 13 | 100.0% (81%–100%) | 100.0% (81%–100%) |
| Not translated | Hindi | 17 | 17 | 100.0% (82%–100%) | 100.0% (82%–100%) |
| Not translated | Tamil | 20 | 16 | 100.0% (84%–100%) | 100.0% (84%–100%) |

It also raised no false alarms on 72 views of clean pages, on phone and desktop sizes.

These bugs were planted by this project in its own demo shop, so expect lower scores on real sites. [How the benchmark works](docs/BENCHMARK.md).

### On real software

BharatReady checked Django's admin, Sphinx and Material for MkDocs in Hindi, Tamil and Bengali. It made 200 reports, and none was found to be wrong. Most are texts that were never translated.

- **A Tamil text that says the opposite.** Django's help for the superuser switch tells Tamil readers that the user does *not* have all permissions.
- **Hindi letters that lose their tops** on a button that is too low:

![Choose all अनुमतियाँ, before and after the repair](docs/images/django-hindi.png)

[The full case study](docs/CASE_STUDY.md), with who judged the reports and what this does not prove.

### Repairs

Held-out half, 348 layout bugs where text was really hidden. After each repair, a separate judge draws the page and looks for text that is still missing.

| Problem | Repaired and confirmed |
|---|---|
| Clipped letters | 137 of 138 |
| Cut-off text | 210 of 210 |

### Meaning

Held-out half of 252 labelled pairs in Hindi, Tamil and Bengali: 63 wrong translations and 63 right ones.

| Check | Wrong ones caught | Right ones flagged |
|---|---|---|
| Numbers and "not" only (always on) | 12 of 63 | 0 of 63 |
| With `--meaning` | 46 of 63 | 6 of 63 |
| With `--back-translate` | 54 of 63 | 5 of 63 |

On the demo shop's own correct texts, `--meaning` questioned 17 of 98 and `--back-translate` 21 of 147, mostly short ones. Treat it as a list for a person to look through. [Details](docs/BENCHMARK.md#meaning).

## Known limits

- The English and translated pages are matched by position. Text that sits in a different place is not compared.

- Text inside iframes and shadow DOM is not checked.
- Overlapping elements are not detected.
- WebSocket messages are blocked only with `--explore`.
- Letters cut by rounded corners are not detected.
- Repairs are checked for hidden, lost and covered text, not for how icons and pictures look afterwards.
- Repairs cover layout only. Wording, formats and fonts are reported but not repaired.
- Tests cover Hindi, Tamil and Bengali. Other Indian scripts are only checked for fonts.

## Development

[How it works, and why it is built this way](docs/ARCHITECTURE.md).

```
uv run pytest
uv run ruff check .
uv run mypy
uv run bharatready-bench --smoke
```

MIT licence.
