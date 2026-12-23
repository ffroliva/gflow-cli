---
description: "Google Flow MCP setup for Antigravity: add gflow-cli with one command to generate Veo video and Nano Banana images from the Antigravity app, CLI or IDE."
---

# Google Flow MCP server for Antigravity: setup

To use a Google Flow MCP server in Antigravity, add gflow-cli, a free and open-source one:
`agy mcp add gflow gflow mcp run`. Antigravity can then generate Veo video and Nano Banana images on
Google Flow with your own Google account: video uses its Flow credits, images its daily limit. Google
does not publish this server.

## Before you start

You need a Google account with access to Flow, Google Chrome and
[uv](https://docs.astral.sh/uv/getting-started/installation/).

## 1. Install gflow-cli and sign in

```bash
uv tool install gflow-cli
gflow auth login --browser chrome
```

The second command opens Chrome once, for the Google sign-in.

## 2. Add gflow to Antigravity

The Antigravity app, CLI and IDE read the same kind of entry in a file named `mcp_config.json`.

### Antigravity CLI

```bash
agy mcp add gflow gflow mcp run
agy mcp list
```

The first command writes the entry to `~/.gemini/config/mcp_config.json`. The second lists `gflow` as
`enabled`.

### Antigravity app

Open **Plugins > Installed > MCP Servers**, click **Copy Config File Path** and add this entry to the
file:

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

If **MCP Servers** is not shown, switch **Settings > General > Interface Layout** to
**Software Engineering**.

### Antigravity IDE

Open the **…** menu at the top of the agent side panel, select **MCP Servers**, then
**Manage MCP Servers** and **View raw config**. Add the same entry.

The menu names above come from
[Antigravity's MCP documentation](https://antigravity.google/docs/mcp).

## 3. Check that it works

Ask Antigravity: *"Check my Google Flow session."* It calls a read-only gflow tool, which spends no
credits. Antigravity asks for your approval before it runs an MCP tool.

## What to ask for

- *"Make a 9:16 image of a paper boat on a rainy street, then animate it with a slow push-in."*
- *"Use product.png as the reference and make four variations on a white background."*
- *"How many Flow credits do I have left?"*

## Keep control of the credits

Video generation spends Flow credits. Three controls limit that:

- **A cap per request.** Ask for a maximum, for example *"spend at most 20 credits"*. gflow refuses
  before submitting when Flow's own quote is higher. The assistant has to pass it, so check the tool
  call.
- **A default cap.** `gflow config set GFLOW_CLI_MAX_CREDITS 20` sets a default cap that a server started by your
  client also reads. It applies to requests that pass no `max_credits`; a value the assistant passes
  replaces it, even when higher. A video upscale takes no per-request value, so only the default
  caps a 4K upscale. Restart the client,
  and `gflow serve` if it is running, after setting it: a process that is already running keeps the old value.
- **No spending at all.** Register the server without the tools that spend credits:

  ```bash
  agy mcp add gflow -- gflow mcp run --no-spend
  ```

  The `--` marks everything after it as the server command and its arguments. `--no-spend` removes image generation as well as video.
  It covers this server's tools only: a `gflow` command run in a terminal can still spend.

To approve only some tools ahead of time, use Antigravity's
[MCP permission rules](https://antigravity.google/docs/mcp). A rule for `mcp(gflow/*)` also approves
video generation.

## Troubleshooting

| Problem | What to do |
|---|---|
| `gflow` is not found | Use the full path to the program as `command`. `which gflow` (macOS, Linux) or `where.exe gflow` (Windows) prints it. |
| The session check reports that you are signed out | Run `gflow auth login --browser chrome` again. |
| No gflow tools appear | Restart Antigravity. In the CLI, `/mcp` shows each server's connection status. |
| A video times out | Add `"timeoutSeconds": 600` to the `gflow` entry. The default is 180 seconds for each tool call. |

## Next steps

- [Google Flow MCP server](GOOGLE_FLOW_MCP.md): setup for Claude, Codex, Cursor and VS Code
- [MCP reference](MCP.md): every tool and the security model
- [Comparison with other Google Flow tools](COMPARISON.md)
