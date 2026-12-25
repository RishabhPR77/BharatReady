# Use the checks from an AI assistant

BharatReady has an MCP server. With it, an assistant such as Claude Code, or an editor such as VS Code or Cursor, can check your page after changing it, read what is wrong and prove that its repair worked.

| Tool | What it does |
|---|---|
| `check_page` | Opens a page at phone size in up to 4 languages and up to 10 pages. Returns the problems, a score for each language and CSS repairs that worked in the browser |
| `explain_issue` | Explains one problem: what it means, how to repair it, where it is in your code, with a picture |
| `glossary_lookup` | Finds the words your company has approved for an English text |

## Set it up

In this repository:

```
claude mcp add bharatready -- uv run --directory "/path/to/BharatReady" bharatready mcp
```

On Windows without Playwright's own browser, use the installed Edge:

```
claude mcp add bharatready --env BHARATREADY_CHANNEL=msedge -- uv run --directory "C:\path\to\BharatReady" bharatready mcp
```

Other editors take the same command in their MCP settings:

```json
{
  "mcpServers": {
    "bharatready": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/BharatReady", "bharatready", "mcp"]
    }
  }
}
```

VS Code calls the outer part `servers` instead of `mcpServers`.

Then start your site and ask, for example: *"Check http://localhost:3000/{lang}/cart in Hindi and Tamil, and repair what is cut off."*

## Options

Add these after `bharatready mcp`:

| Option | Meaning |
|---|---|
| `--allow-site staging.shop.in` | Also allow this host. Repeatable |
| `--glossary words.csv` | Your approved words |
| `--source-dir path/to/code` | Say which file each problem is in |
| `--meaning` | Find glossary terms by meaning, not only by letters. Downloads a 0.5 GB model once |
| `--keep "Dukaan,UPI"` | Words that should stay in English |

## Safety

An assistant reads the text of the pages it checks, and that text could try to give it orders.

- **Only your own computer by default.** The assistant can only start a check on `localhost`. Only you can add another host, with `--allow-site`. If a page leads to a host that is not allowed, it is not read. As in any browser, an allowed page can still load its own images and scripts from elsewhere.
- **It changes nothing.** Requests that could change data are blocked, and it does not edit your files. The assistant makes the edits, under your editor's own rules.
- **Guesses are marked.** A result that says "Needs review" is for a person to decide.
