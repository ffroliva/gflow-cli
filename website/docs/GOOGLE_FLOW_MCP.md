---
description: "Connect Claude, Codex, Cursor or VS Code to Google Flow: a free, open-source MCP server for Veo video and Nano Banana images, set up in three commands."
---

# Google Flow MCP server for Claude, Codex, Cursor and VS Code

A Google Flow MCP server lets an AI assistant generate video and images in Google Flow. Google
does not publish one. gflow-cli is an independent, open-source server: it lets Claude Code, Claude Desktop, Codex, Cursor, VS Code and other MCP clients generate
Veo 3.1 and Omni video and Nano Banana images on Google Flow with your own Google account: video uses its Flow credits, images
its daily limit. It runs on your computer and needs no Gemini API key.

## Set it up in three commands

You need a Google account with access to Flow, Google Chrome and
[uv](https://docs.astral.sh/uv/getting-started/installation/).

```bash
uv tool install gflow-cli
gflow auth login --browser chrome
gflow mcp setup
```

The second command opens Chrome once, for the Google sign-in. The third adds gflow to every
supported client it finds. Restart the client afterwards, then ask it:
*"Check my Google Flow session."*

## Set up one client

| Client | Command |
|---|---|
| Claude Code | `gflow mcp setup --target claude-code` |
| Claude Desktop | `gflow mcp setup --target claude-desktop` |
| Codex | `gflow mcp setup --target codex` |
| Cursor | `gflow mcp setup --target cursor` |
| VS Code | `gflow mcp setup --target vscode` |

### Claude

Claude Code and Claude Desktop both run gflow on your computer. See the
[Claude Code setup page](GOOGLE_FLOW_CLAUDE_CODE.md).

### Codex

`gflow mcp setup --target codex`. See the [Codex setup page](GOOGLE_FLOW_CODEX.md).

### ChatGPT

A ChatGPT connection has not been tested with gflow-cli, so this project does not document one.
Codex, OpenAI's coding agent, runs gflow locally.

### Antigravity

`agy mcp add gflow gflow mcp run`. The [Antigravity setup page](GOOGLE_FLOW_ANTIGRAVITY.md) covers
the app, the CLI and the IDE.

### Other clients

A client that starts local (stdio) servers and reads the common `mcpServers` format takes this
entry:

```json
{
  "mcpServers": {
    "gflow": {
      "command": "gflow",
      "args": ["mcp", "run"]
    }
  }
}
```

If the client cannot find `gflow`, use the full path to the program as `command`.

## What to ask for

- *"Make a 9:16 image of a paper boat on a rainy street, then animate it with a slow push-in."*
- *"Use product.png as the reference and make four variations on a white background."*
- *"How many Flow credits do I have left?"*

## Keep control of the credits

Video generation spends Flow credits. Three controls limit that:

- **A cap per request.** Ask for a maximum, for example *"spend at most 20 credits"*. The tools take
  `max_credits` and refuse before submitting when Flow's own quote is higher. The assistant has to
  pass it, so check the tool call.
- **A default cap.** `gflow config set GFLOW_CLI_MAX_CREDITS 20` sets a default cap that a server started by your
  client also reads. It applies to requests that pass no `max_credits`; a value the assistant passes
  replaces it, even when higher. A video upscale takes no per-request value, so only the default
  caps a 4K upscale. Restart the client,
  and `gflow serve` if it is running, after setting it: a process that is already running keeps the old value.
- **No spending at all.** Use `"args": ["mcp", "run", "--no-spend"]`. The tools that spend credits
  are then never registered, so the assistant cannot call them. It is the only hard limit for this server's tools, and it removes image
  generation as well as video. A `gflow` command run in a terminal can still spend.

## Common questions

### Is there an official Google Flow MCP server?

No. Every Google Flow MCP server, this one included, is a third-party project. Google does offer a
Flow connection inside its own Gemini app, listed in the
[Gemini connected apps table](https://support.google.com/gemini/table/17434654?hl=en-GB); it is not
an MCP server for other clients.

### Does it need a Gemini API key?

No. It uses the Flow access of your signed-in Google account. A Gemini API key is only needed for
the optional `--provider gemini` routes, which Google bills separately.

### Does a browser window open?

Sign-in opens Chrome. After that, the most common image and video requests run with a headless
browser. Some features still open a window
([browser modes](BROWSER_MODES.md)), and so do most videos with a credit cap.

### Is it safe for my Google account?

Automating Flow carries account risk that no tool removes. Read
[account safety](ACCOUNT_SAFETY.md) before you install.

## Next steps

- [MCP reference](MCP.md): every tool, the HTTP server and the security model
- [Google Flow API options](GOOGLE_FLOW_API.md)
- [Comparison with other Google Flow tools](COMPARISON.md)
