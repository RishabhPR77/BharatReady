# GitHub Action

BharatReady checks your site on every pull request. It fails when the change adds a breaking problem, and explains what it found in one comment that it keeps up to date.

It is on the [GitHub Marketplace](https://github.com/marketplace/actions/bharatready). It is free on public repositories, and needs no account or API key.

## Set it up

Add `.github/workflows/bharatready.yml` to your repository. Change the build commands and the address to match your site.

```yaml
name: BharatReady
on:
  push:
    branches: [main]
  pull_request:

permissions:
  contents: read
  pull-requests: write

jobs:
  check:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - run: npm ci && npm run build
      - run: npm start &
      - uses: RishabhPR77/BharatReady@v1
        with:
          url: http://localhost:3000/{lang}/
          languages: hi,ta
```

Keep the `push` part. The run on your main branch records the problems you already have, so pull requests are judged only on what they add.

## What happens

| Run | Result |
|---|---|
| First push to main | Passes, and records today's problems as the starting point |
| Pull request that adds a breaking problem | Fails, and comments with the details |
| Pull request that adds nothing new | Passes. It comments only if there was already a comment to update |
| Some pages do not load | Fails as incomplete, because unchecked pages are not clean pages |

The comment links to an HTML report with a screenshot of every problem. Viewing it needs a GitHub login.

Under **Repair these with an AI assistant**, the comment also has a ready prompt. Copy it into your assistant and remove the problems you want to leave. In the HTML report you can tick the ones to repair instead.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `url` | required | Address of the running site, with `{lang}` where the language goes |
| `languages` | `hi,ta` | Languages to check |
| `source` | `en` | The original language |
| `fail-on` | `breaks` | `breaks`, `any`, or `never` |
| `max-pages` | `50` | Most pages per language |
| `cookie` | | Name of the cookie that stores the language |
| `keep` | | Words that should stay in English |
| `glossary` | | CSV file of approved words in your repository |
| `explore` | `false` | Also open menus, tabs and dialogs |
| `fix` | `false` | Try layout repairs. Working ones appear in the comment, and in the data download as `fixes.css` and `fixes.patch` |
| `repair-pull-request` | `false` | Offer working repairs as a pull request. See [below](#repairs-as-a-pull-request) |
| `source-dir` | `.` | Your site's code, used to name the file and line |
| `ai-model` | | A second opinion on unclear cases, such as `gemini:gemini-helium` |
| `ai-key` | | Your key for that provider, passed as `${{ secrets.YOUR_SECRET }}`. Pull requests from forks get no secrets, so they are checked without AI |
| `dashboard-url` | | Also send the results to a [BharatReady website](DEPLOY.md), such as `https://bharatready.vercel.app` |
| `allow-requests` | | POST addresses that are safe to call, one pattern per line |
| `wait-seconds` | `60` | How long to wait for the site to start |
| `name` | `site` | Set this if you check several sites in one repository |
| `comment` | `true` | Whether to comment |

The `result` output is `passed`, `problems` or `incomplete`. The `report-url` output is the address of the report.

## Repairs as a pull request

BharatReady can open a pull request with the layout repairs it tested, for you to look at and merge.

```yaml
permissions:
  contents: write
  pull-requests: write

      - uses: RishabhPR77/BharatReady@v1
        with:
          url: http://localhost:3000/{lang}/
          repair-pull-request: "true"
```

Allow it once in your repository: **Settings > Actions > General > Allow GitHub Actions to create and approve pull requests**.

- **When:** after a push to your default branch, or when you start the workflow by hand there. Never during a pull request, so code that nobody has read cannot cause a change.
- **What:** it adds CSS rules at the end of stylesheets that are in your repository. It changes no other files.
- **Only repairs that worked** when they were tried in the browser. They were tried on the running site, not from the changed file, so look at the page before you merge.
- **It never merges,** and works only on its own branch, `bharatready/repairs-NAME`. If somebody else has added a commit there, it stops.
- **Closing it means no.** The same set of repairs is not offered again.
- **Your other checks** wait for you on this pull request, because GitHub's built-in token made it. Choose **Approve workflows to run** there to start them, or pass your own token as `github-token`.

[Repair demo](../examples/README.md) shows the whole way with a small shop.

## Pull requests from forks

GitHub gives these a read-only token, so the check runs but cannot comment. To add the comment, create a second file, `.github/workflows/bharatready-comment.yml`:

```yaml
name: BharatReady comment
on:
  workflow_run:
    workflows: [BharatReady]
    types: [completed]

permissions:
  actions: read
  contents: read
  pull-requests: write

jobs:
  comment:
    if: >
      github.event.workflow_run.event == 'pull_request' &&
      github.event.workflow_run.head_repository.full_name != github.repository
    runs-on: ubuntu-latest
    steps:
      - uses: RishabhPR77/BharatReady/comment@v1
```

It never runs code from the fork. It reads the results as data and removes anything that could add links or mention people. Do not use `pull_request_target` instead; that would run a stranger's code with write access.

## Good to know

- Only Linux runners work, such as `ubuntu-latest`.
- GitHub deletes recorded results that have not been used for 7 days. If that happens, every problem counts as new until the next push to main. Re-running the latest main workflow fixes it.
- Dependabot pull requests also get a read-only token, so they are checked without a comment.

## Send results to the website

This shows the scores of every run on your dashboard, with their trend.

1. Sign in once on the website with the GitHub account that owns the repository.
2. Add the permission and the address to your workflow:

```yaml
permissions:
  contents: read
  pull-requests: write
  id-token: write

      - uses: RishabhPR77/BharatReady@v1
        with:
          url: http://127.0.0.1:3000/{lang}/
          dashboard-url: https://your-site.vercel.app
```

There is no password to store. GitHub signs a short-lived token for each run, and the website checks it. Write `dashboard-url` exactly like the website's own address.

- **Screenshots stay on GitHub.** Only the text results are sent.
- **Repositories of an organisation** are not supported yet, because an organisation cannot sign in.
- **Pull requests from forks** are not sent, because GitHub gives them no token.
- **A problem while sending** never changes the result of the check.
