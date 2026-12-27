# BharatReady: build plan

Written 2026-12-24 from the learning guide, official pricing and limits pages, and a small browser experiment.
Free tiers change often, so recheck section 3 before Phase 5.

## 1. What we are building

BharatReady opens a website in Indian languages, finds display and translation bugs, tests a fix for each, and reports on the pull request with screenshots.

**Closest competitor:** [fitlocale](https://github.com/melliforge/fitlocale) (MIT, 0 stars when checked). It already covers cut-off text, overlap, placeholders, untranslated text and a GitHub Action. Its README names only Arabic and Hebrew scripts, and has no meaning checks, automatic fixes, crawling or accuracy numbers.

So basic overflow detection is not what makes this project special. These four things are:

1. **Indic-aware rendering checks:** matras, conjuncts, fonts, lakh/crore formats.
2. **Meaning and glossary checks**, not only layout.
3. **Fixes that are proven** by re-rendering, then written to the real source file.
4. **A public benchmark** with precision and recall per check and per language.

## 2. What the guide gets wrong or leaves out

### Tested: the clipped-matra check gives false alarms

I rendered 5 strings (English, Hindi, Tamil) at 4 line-heights and compared each rule with the pixels actually lost.

| Rule | Flagged | Really clipped | False alarms | Missed |
|---|---|---|---|---|
| Guide: `scrollHeight > clientHeight + 1` | 10 | 6 | 4 | 0 |
| Ink bounds from canvas `measureText` | 6 | 6 | 0 | 0 |

The guide's rule measures the font's box, not the drawn letters, so it flags "कमल नमक" and "Book now" when nothing is cut.
**Decision:** ink bounds decide. Pixel comparison is used only by the benchmark, as an independent answer key.
Limits of this test: one font (Nirmala UI), one size, single lines, Edge only. Phase 1 repeats it with Noto fonts and wrapped text.

### Tested: the click filter can be bypassed

The guide's word list allowed `हटाएँ` (a normal spelling of the blocked `हटाएं`), `लॉगआउट`, `Remove` and a bin icon. It blocked the harmless "Payment help".
**Decision:** the main protection moves to the network layer. The browser blocks POST, PUT, PATCH and DELETE unless the site's config allows that route. Risky GET links such as `/logout` are blocked by URL. The word list stays as a second layer, with Unicode normalisation.

### Gaps in the design

| Gap | Why it matters | What we add |
|---|---|---|
| Fixes only change the live page | A fix PR needs the source file and line | Map issues to locale-file keys and CSS rules. If the mapping is unsure, suggest only |
| No way to pair English and Hindi text | The meaning check needs both | Pair by locale key first, then by page structure |
| No comparison with English | Existing layout bugs get blamed on translation | Run English as a control and report what the translation caused |
| 150 planted bugs is too few | 8 bug types × 4 languages leaves about 5 each | Generate 600+ variants, and report confidence intervals |
| We plant and grade our own bugs | Scores may not hold on real sites | A second test set from real open-source apps, labelled by people |
| PRs from forks have a read-only token | The PR comment fails | Two-step workflow: check, then comment |
| Hosted checker takes any URL | It could be used to reach private networks | Verified domains, private IPs blocked, redirects rechecked |
| Screenshots may show personal data | Privacy risk | Masking rules, private storage, automatic expiry |

### Features worth adding

- **Indic stress mode:** fill an English-only site with long Tamil/Malayalam-style text and tall Hindi stacks, to find problems *before* translation.
- **Launch readiness score** per language, for product managers.
- **HTML `lang` and `hreflang` checks**, which affect screen readers and search.
- **Line-break checks:** no line starting with `।`, no split conjuncts.
- **Urdu (right-to-left)** later, as a stretch goal.

## 3. Running it for ₹0

Three assumptions in the guide or common advice no longer hold:

- **AWS** is not permanently free. The guide itself says its offer changes.
- **Hugging Face Docker Spaces** now [need a paid plan to create](https://huggingface.co/docs/hub/spaces-overview). Free accounts still get 2 Gradio Spaces on ZeroGPU.
- **Oracle's free server** is now [2 OCPU and 12 GB](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm), and idle ones may be reclaimed.

| Part | Where | Free allowance |
|---|---|---|
| Checks on PRs | The user's own GitHub Actions | [4 vCPU, 16 GB](https://docs.github.com/en/actions/reference/runners/github-hosted-runners), free on public repos |
| Dashboard and API | Vercel Hobby (Next.js + FastAPI) | [4 CPU-hours, 1M calls a month](https://vercel.com/docs/plans/hobby); personal projects only |
| Database and search | Neon Postgres + pgvector | [1 GB, 100 compute-hours](https://neon.com/pricing) |
| Screenshots | S3-compatible storage: Neon (5 GB) or [Cloudflare R2](https://developers.cloudflare.com/r2/pricing/) (10 GB) | Swappable by config |
| Hosted worker | Oracle free server, with a Gradio Space as fallback | 2 OCPU, 12 GB |
| Tracing | Langfuse Hobby | [50,000 units a month](https://langfuse.com/pricing) |
| Training | Kaggle | About 30 GPU-hours a week, per the guide |

Rules that follow from these limits:

- **GitHub Actions cannot be our hidden backend.** [GitHub's terms](https://docs.github.com/en/site-policy/github-terms/github-terms-for-additional-products-and-features) forbid using it as part of a serverless application. Checking a project inside its own repo is fine.
- **The worker must not poll Neon.** Polling all month at 0.25 CU uses about 180 compute-hours against 100 free. The API will wake the worker instead.
- **Trace per page, not per check**, or a few full runs use up Langfuse.
- **Hard spending safety:** no card on any service where we can avoid it. Oracle normally asks for one at sign-up, and R2 usually does too.

### AI quotas are the tightest limit

[Groq's limits page](https://console.groq.com/docs/rate-limits) lists 100 requests a day for its main chat models. Developers report about 20 a day on Gemini Flash and 500 on Flash-Lite, but Google does not publish those numbers. An agent that calls a model for every click would run out within one site.

1. A plain crawler goes first. The agent handles only what the crawler cannot reach.
2. Explore once, save the route, and replay it in every language.
3. Try rule-based CSS fixes first. Use a model only for rewording.
4. Cache every answer by text, language and model version.
5. Switch between providers, and support a local model or the user's own key.
6. Google's free tier uses submitted content to improve its products, so AI is **off by default for private sites**.

## 4. Architecture

```
CLI  |  GitHub Action  |  MCP server  |  Hosted worker
                      |
              bharatready core (Python)
   crawl -> measure -> check -> fix -> re-check -> report
                      |
       FastAPI -> Postgres + pgvector, screenshot storage
                      |
              Next.js dashboard (English + Hindi)
```

One core package, four ways to run it. The CLI and Action work with no server, so the project stays useful if a free host disappears.

| Guide says | We use | Why |
|---|---|---|
| Celery + Redis | Postgres job table (`SKIP LOCKED`) | One less service, same retries and parallel jobs |
| AWS EC2 + S3 | Oracle + S3-compatible storage | Free, and the same Docker image still runs on AWS |
| LangGraph for the whole run | LangGraph for explorer and fixer only | Plain checks do not need a graph |
| Playwright MCP for the explorer | Our own small tool set | Every click passes our safety layer |
| IndicLID everywhere | Script check first, IndicLID for Hindi vs Marathi | Its full version is 1.4 GB |

We still build our own MCP server, so MCP stays in the project.

**Repo layout**

```
packages/core/      checks, crawler, fixer, CLI
packages/mcp/       MCP server
apps/api/           FastAPI
apps/dashboard/     Next.js
apps/demo-shop/     demo site with bug switches
action/             GitHub Action
evals/              benchmark, answer keys, results
training/           small-model notebooks
infra/  docs/
```

## 5. Phases

Each phase ends with something that works and can be shown. We do not start the next one until its exit test passes.

| Phase | Status |
|---|---|
| 0 | Built. The three [trials](TRIALS.md) wait for accounts, and CI is green on GitHub |
| 1 | Built. Scores are in the [README](../README.md#how-accurate-is-it) |
| 2 | Built, and its push run is green on GitHub. Its exit test, a real pull request on GitHub, is still to run |
| 3 | Partly built: number, "not", glossary and LaBSE checks, glossary search, translation files, Bengali in the demo shop, and [published scores](BENCHMARK.md#meaning). Back-translation with IndicTrans2 is included. Still to do: the judge for unclear cases, native-speaker review |
| 4 | Built: explorer, sign-in by the user, proven repairs, source links and patches. [Scores](BENCHMARK.md#repairs). Users bring their own AI key for 11 providers, for a second opinion and shorter wording. Not scored on a real model yet. LangGraph and tracing were left out: the AI answers single questions and makes no decisions, so there is nothing for them to manage |
| 5 | Built: website with sign-in, live progress, language grid, before/after slider, trends, scores, own AI key, confirmed sites, public example, resuming after a crash, backup and restore. English and 12 Indian languages, checked by BharatReady itself. [How to deploy](DEPLOY.md). Live at [bharatready.vercel.app](https://bharatready.vercel.app) |
| 6 | Done. The [MCP server](MCP.md) works with a real MCP client. Our [shortening model](BENCHMARK.md#shorter-wording) was trained and compared: it is not good enough to recommend, so it stays an experiment |
| 7 | Built. [Real software was checked](CASE_STUDY.md) and its precision is published next to the [planted-bug scores](../README.md#how-accurate-is-it). The [dataset](https://huggingface.co/datasets/rishabhptdr/bharatready-benchmark) is public, the [architecture](ARCHITECTURE.md) is written up, and the website shows a check step by step instead of a video. Not done, because it needs other people: Django has not received the two reports yet, and no native speaker has [reviewed the texts](REVIEW.md) |

### Phase 0: Foundation and risk tests
- Git repo, `uv` workspace, linting, tests, CI, pinned Docker image with Noto fonts. (`pnpm` joins in Phase 5 with the dashboard.)
- Font test: one sample word per script must render without empty boxes.
- Three quick trials: IndicTrans2 speed on CPU, a browser inside a free Gradio Space, real Gemini and Groq quotas on your accounts.
- **Exit:** CI is green, and all three trials have a written yes or no.

### Phase 1: Core checker
- Demo shop in English, Hindi and Tamil, with bug switches and clean pages.
- Checks: cut-off, clipped, missing font, leftover English, formats, placeholders.
- English control run, issue fingerprints, HTML and JSON report, `bharatready check <url>`.
- **Exit:** on planted bugs, at least 90% precision and 85% recall per check, with zero false alarms on the clean pages.

### Phase 2: GitHub Action (first public release)
- Reusable Action, one updating PR comment, fail only on **new** breaking issues.
- Works for PRs from forks. Smoke test on every PR, full benchmark nightly.
- **Exit:** a PR that plants a Tamil bug in a separate repo fails with a screenshot, and a clean PR passes.

The guide leaves this to its last phase. Moving it earlier gives you something real to show sooner.

### Phase 3: Meaning and glossary
- Text pairing, back-translation, chrF + LaBSE scores, a judge for unclear cases.
- Glossary search: keyword + vector + rerank, measured against each one alone.
- 200+ hand-labelled pairs, half kept unseen. Add Bengali.
- **Exit:** a published confusion matrix, and unclear cases go to "needs review".

### Phase 4: Agents
- LangGraph explorer with saved progress, login by code, and pause for OTP.
- Fixer: rule-based first, then rewording, always re-checked, then mapped to source.
- Network-level safety and hidden prompt-injection traps in the demo shop.
- Langfuse tracing with secrets masked.
- **Exit:** zero state-changing requests get through in the trap suite, at least 70% of attempted fixes verified, and a run stays within the free daily quota.

### Phase 5: Hosted product
- Dashboard: runs, language × check grid, before/after slider, trends, readiness score.
- GitHub sign-in, domain verification, GitHub App, signed webhooks, rate limits.
- Dashboard in English and 12 Indian languages, checked by BharatReady itself. Native speakers still need to review the texts.
- Public read-only demo that works without signing in.
- **Exit:** a stranger can open the live link and understand a report, a killed worker resumes its run, and a backup restore has been tested.

**What changed while building it**

| Planned | Built | Why |
|---|---|---|
| Next.js on Vercel, worker on Oracle | One small Python service for pages, API and worker | One free service that needs no card, instead of three. It runs on Vercel as a container, and long checks go on in turns of 4 minutes |
| Screenshots in S3-compatible storage | In Postgres, deleted after 30 days | One service less, and one backup holds everything |
| GitHub App with signed webhooks | The Action sends its report with a token signed by GitHub | The Action already comments on pull requests. This needs no app to install and no stored secret |
| Only confirmed domains | Any public site, with small limits. Confirmed sites get more | Visitors can try it at once. Private networks are blocked in every case |

### Phase 6: MCP server and small model
- MCP tools: `check_page`, `glossary_lookup`, `explain_issue`.
- Fine-tune a 1–4B model for shorter translations, compared with its base model and a large one.
- **Exit:** works from an editor, and the results table is published even if our model loses.

**What changed while building it:** the plan said a model of 1–4 billion parameters. Training that needs a graphics card, which this project does not have. IndicBART has 244 million, was made for Indian languages, and can be trained on a laptop processor. The MCP server is a command of the main package instead of a package of its own, because it is one file.

### Phase 7: Proof and launch
- Test on real open-source apps with Indian-language support, and report confirmed bugs upstream.
- Publish the benchmark dataset, a case study, a step-by-step demo on the website and an architecture write-up.
- **Exit:** real-site precision is published next to the planted-bug score.

### After phase 7
- **Dashboard** after signing in, and a "Use it with Claude" section with a real recording.
- **One-line install:** [on PyPI](https://pypi.org/project/bharatready/). GitHub publishes it without a stored password.
- **[MCP over the internet](MCP.md#over-the-internet):** nothing to install. One click connects Claude, with OAuth 2.1 and access to one website.
- **[Repairs as a pull request](ACTION.md#repairs-as-a-pull-request):** only tested CSS, only on its own branch, merged by a person.

## 6. Production checklist

- **Quality:** unit, browser and end-to-end tests, plus a benchmark gate in CI.
- **Security:** least-privilege tokens, secret and dependency scanning, no long-lived cloud keys.
- **Reliability:** timeouts, retries, safe repeat jobs, resumable runs, health checks.
- **Cost:** per-run budgets and a clean stop at the limit.
- **Honesty:** every number in the README links to the run that produced it.

## 7. Risks

| Risk | Plan |
|---|---|
| A free host changes its terms | CLI and Action need no server; Docker and S3-compatible storage can move |
| Oracle sign-up fails or the server is reclaimed | Gradio Space fallback, or the worker on your laptop for demos |
| Tamil or Bengali labels are wrong | A native speaker reviews them; until then the results say "unreviewed" |
| Scope is too large | Phases 0–2 already make a complete portfolio project |

## 8. What we need from you

| When | What |
|---|---|
| Phase 0 | A public GitHub repo, plus free Gemini, Groq and Hugging Face accounts. Accept the IndicTrans2 terms on Hugging Face |
| Phase 3 | Which Indian languages you read, and someone who can review Tamil and Bengali |
| Phase 5 | Whether you have a card for Oracle's identity check |

**Your laptop:** Python 3.12, Node 22, `uv`, `pnpm`, Docker and Git are installed. The GitHub CLI is not. No NVIDIA GPU was detected, so training happens on Kaggle. Drive D has about 18 GB free, so models and caches should go on C, which has about 480 GB.
