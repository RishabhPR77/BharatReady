# Use the checks from an AI assistant

BharatReady has an MCP server. With it, an assistant such as Claude Code, or an editor such as VS Code or Cursor, can check your page after changing it, read what is wrong and prove that its repair worked.

The assistant is told to list what it found and let you choose what to repair, unless you already said so.

There are two ways to connect. Both give the assistant `check_page` and `explain_issue`. Without connecting anything, you can also tick problems in a report and copy one prompt for the assistant.

| | Over the internet | On your own computer |
|---|---|---|
| Install | Nothing | [uv](https://docs.astral.sh/uv/getting-started/installation/) |
| Checks | One website that is online | `localhost` and hosts you allow |
| Limits | The website's daily limits | None |
| Also has | `get_check`, for checks that take long | `glossary_lookup`, and the file and line of a problem |

## Over the internet

**In the Claude app** (web, desktop or phone):

1. Open [Connectors](https://claude.ai/customize/connectors) and choose **Add custom connector**.
2. Paste `https://bharatready.vercel.app/mcp`.
3. Sign in to BharatReady, write the name of your website and choose **Allow**.

**In Claude Code**, add it and then choose it under `/mcp` to sign in:

```
claude mcp add --transport http bharatready https://bharatready.vercel.app/mcp
```

Then ask, for example: *"Check https://example.in/{lang}/ in Hindi and Tamil. What should I repair first?"*

Other assistants that can sign in to an MCP server need only the same address.

### With a token instead

For a program that cannot sign in, open **My account** on the website, write the name of your website under **Connect an AI assistant** and choose **Make a token**. The program has to send it as a header:

```json
{
  "mcpServers": {
    "bharatready": {
      "type": "http",
      "url": "https://bharatready.vercel.app/mcp",
      "headers": { "Authorization": "Bearer br_..." }
    }
  }
}
```

### What an assistant may do

- **A token is like a password.** Do not commit it. The website shows it once and keeps only a fingerprint of it.
- **A connection or a token works for one website.** A page could try to trick the assistant into opening another address, for example to carry a secret away. The server refuses that, and also stops if the page itself leads elsewhere.
- **It cannot do more than check.** It cannot open reports of your other websites or change your account.
- **It ends** when you delete it under **My account**, when you choose a new password, or after 90 days without use.
- **After signing in, the assistant gets a token that lasts one hour** and renews it by itself. If an old renewal secret is used again later, the connection ends, because somebody may have copied it.

## On your own computer

One line. The first check also downloads the browser, which takes about a minute:

```
claude mcp add bharatready -- uvx "bharatready[mcp]" mcp
```

| Tool | What it does |
|---|---|
| `check_page` | Opens a page at phone size in up to 4 languages and up to 10 pages. Returns the problems, a score for each language and CSS repairs that worked in the browser. Problems that the English page has too are listed apart |
| `explain_issue` | Explains one problem: what it means, how to repair it, where it is in your code, with a picture |
| `glossary_lookup` | Finds the words your company has approved for an English text |

If you have downloaded this repository, you can use your own copy instead:

```
claude mcp add bharatready -- uv run --directory "/path/to/BharatReady" bharatready mcp
```

To use the Edge that Windows already has, instead of a download:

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

### Options

Add these after `bharatready mcp`:

| Option | Meaning |
|---|---|
| `--allow-site staging.shop.in` | Also allow this host. Repeatable |
| `--glossary words.csv` | Your approved words |
| `--source-dir path/to/code` | Say which file each problem is in |
| `--meaning` | Find glossary terms by meaning, not only by letters. Downloads a 0.5 GB model once |
| `--keep "Dukaan,UPI"` | Words that should stay in English |

### Safety

An assistant reads the text of the pages it checks, and that text could try to give it orders.

- **Only your own computer by default.** The assistant can only start a check on `localhost`. Only you can add another host, with `--allow-site`. If a page leads to a host that is not allowed, it is not read. As in any browser, an allowed page can still load its own images and scripts from elsewhere.
- **It changes nothing.** Requests that could change data are blocked, and it does not edit your files. The assistant makes the edits, under your editor's own rules.
- **Guesses are marked.** A result that says "Needs review" is for a person to decide.
