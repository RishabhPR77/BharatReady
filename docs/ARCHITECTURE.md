# How BharatReady works

One package does the checking. The command line, the GitHub Action, the MCP server and the website are four ways to call it.

```mermaid
flowchart LR
  CLI[Command line] --> R
  ACT[GitHub Action] --> CLI
  MCP[MCP server] --> R
  WEB[Website and worker] --> R
  WEB --- PG[(Postgres)]
  subgraph core [packages/core]
    R[runner] --> B[browser with a safety guard]
    R --> C[checks: plain code]
    R --> M[meaning: local models]
    R --> F[fixer]
    R --> S[source and patch]
  end
  R -. only with your own key .-> AI[AI company]
```

| Folder | What is in it |
|---|---|
| `packages/core` | Crawler, explorer, checks, fixer, report, command line, MCP server |
| `apps/web` | Website, its API and the worker |
| `apps/demo-shop` | A shop in English, Hindi, Tamil and Bengali, with switches that plant bugs |
| `evals` | Benchmarks, their labelled texts and the training of the shortening model |
| `action.yml`, `action/`, `comment/` | GitHub Action |

## One check, step by step

1. **Find the pages.** Links are followed in the original language only. With `--explore`, menus, tabs and dialogs are opened too, and each find is kept as a list of clicks.
2. **Open every page in every language**, at phone size, with that language set in the browser. The original language goes first.
3. **Measure the text.** A script in the page reads every piece of text and measures what readers can really see of it.
4. **Decide.** Plain code compares the measurements and the texts. A problem that the original page has too is listed apart, because the translation did not cause it.
5. **Compare the meaning**, if asked, with models that run on the same computer.
6. **Repair**, if asked. Small CSS changes are tried in the open page and measured again.
7. **Report.** A web page, `report.json`, and with `--fix` the files `fixes.css` and `fixes.patch`.

## Decisions, and why

**Plain code decides, AI only advises.** A rule gives the same answer every time, costs nothing and can be scored. An AI answer can add an opinion to the report. It cannot hide a problem or change a pass into a fail, so a page that tricks the model gains nothing.

**The original page is the control.** Many problems are oddities that a site has in every language. Checking the English page the same way removes them without a list of exceptions.

**Measure, do not guess.** Comparing `scrollHeight` with `clientHeight` is the usual test for cut-off text. In our first trial it gave false alarms on Indian scripts, whose tall letters overflow a line box without being hidden. The script measures the drawn letters instead.

**A repair needs proof.** It is kept only if the problem is gone, no text is lost or covered, and the page does not scroll sideways. Every rule is limited to one language, such as `:lang(ta)`, so the original page cannot change. The benchmark confirms repairs with a separate judge that looks at pixels.

**Fixed rules explore, not an agent.** The explorer repeats the same clicks in every language, so pages can be compared. An agent would choose differently each time.

**One service instead of four.** The website, its API and the worker are one process with one Postgres database, which also is the job queue. That fits a free server with 512 MB. The plan had Next.js, a separate worker, Redis and file storage.

## Safety

BharatReady opens pages from strangers, so each part assumes that a page is hostile.

| Danger | What stops it |
|---|---|
| A check changes data, such as placing an order | The browser may only send requests that read. Links like `/logout` are never followed. Clicking adds stricter rules |
| The website is used to reach private machines | All traffic passes a small proxy, which looks up each name once and connects only to that public address |
| A page gives orders to an AI | The model has no tools, and its answers are checked by code |
| A page leads an assistant to another site | The MCP server opens only hosts the user allowed, also after a redirect. Over the internet, each token is for one website |
| A token for an assistant is stolen | It can only start checks of one website and read those. Only a fingerprint is stored, and the owner can delete it at once. After one-click sign-in it lasts an hour, and reusing an old renewal secret ends the connection |
| Someone tricks a user into connecting a stranger's assistant | The permission page shows the address the answer goes to, not only the name the assistant claims. Codes need PKCE, work once and last five minutes |
| A repair changes something else | The pull request only adds rules in the form this program writes, to stylesheets that are in the repository. A person merges it |
| Text in a stranger's pull request adds links or mentions | It is escaped in the comment. GitHub gives the code of a pull request from a fork no write access |
| A page looks for secrets | The browser is started without this program's keys |
| An AI key leaks from the website | It stays in memory for one check and is never stored |

## When something fails

- **A page does not load:** it is tried once more, then listed as not checked. A check that could open nothing is never called clean.
- **The server stops halfway:** progress is saved after every page, and the next process goes on from there. After three restarts the check is given up.
- **An AI company stops answering or the limit is reached:** the check goes on without it, and the report says so.

## Known limits

They are listed in the [README](../README.md#known-limits). How well each part works is in [BENCHMARK.md](BENCHMARK.md).
