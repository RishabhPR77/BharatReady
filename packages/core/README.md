# BharatReady

Finds the bugs that appear when a website is shown in Indian languages: cut-off Tamil buttons, Hindi vowel signs shaved off by tight line spacing, English left untranslated, and prices like ₹123,456 instead of ₹1,23,456.

It opens your site in a real browser at phone size, measures every piece of text, and writes a report with screenshots. With `--fix` it also tries CSS repairs in the browser and keeps those that work.

Tick the problems you want to repair in the report, and it writes one prompt for your AI assistant.

## One line, nothing to install first

With [uv](https://docs.astral.sh/uv/getting-started/installation/):

```
uvx bharatready check "https://your-site.in/{lang}/" --langs hi,ta --fix
```

Put `{lang}` where the language goes in your address. The first run also downloads the browser. Only check sites you own or have permission to test.

It knows Hindi, Marathi, Nepali, Bengali, Assamese, Gujarati, Punjabi, Odia, Tamil, Telugu, Kannada and Malayalam. On Linux, install the Noto fonts too, or every Indian-language page looks broken.

## With Claude and other AI assistants

This adds it to Claude Code as an MCP server:

```
claude mcp add bharatready -- uvx "bharatready[mcp]" mcp
```

Then ask: *"Check http://localhost:3000/{lang}/cart in Tamil, and repair what is cut off."* It can only open your own computer until you allow another site.

## More

- [Try it without installing anything](https://bharatready.vercel.app)
- [GitHub Action](https://github.com/RishabhPR77/BharatReady/blob/main/docs/ACTION.md): checks every pull request, and can send repairs as one
- [What is new](https://github.com/RishabhPR77/BharatReady/blob/main/CHANGELOG.md)
- [All settings and how well it works](https://github.com/RishabhPR77/BharatReady)

MIT licence.
