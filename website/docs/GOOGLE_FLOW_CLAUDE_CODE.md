---
description: "Google Flow in Claude Code: add the free gflow-cli MCP server or plugin to generate Veo video and Nano Banana images with your own Google account."
---

# Google Flow in Claude Code: setup

To use Google Flow in Claude Code, add gflow-cli, a free and open-source MCP server, with
`gflow mcp setup --target claude-code`. Claude Code can then generate Veo video and Nano Banana
images with your own Google account: video uses its Flow credits, images its daily limit. Neither
Google nor Anthropic publishes this server.

## Before you start

You need a Google account with access to Flow, Google Chrome and
[uv](https://docs.astral.sh/uv/getting-started/installation/).

```bash
uv tool install gflow-cli
gflow auth login --browser chrome
```

## Choose one way to add it

### The MCP server only

```bash
gflow mcp setup --target claude-code
claude mcp list
```

The list shows `gflow` as connected. It is registered for your user, so it works in every project.

### The plugin, with two skills

```bash
claude plugin marketplace add ffroliva/gflow-cli
claude plugin install gflow@gflow-cli
claude plugin enable gflow@gflow-cli
```

The plugin adds the MCP server and the `gflow-cli` and `video-production` skills. It installs
disabled, because the server can spend Flow credits on video. Use one way, not both, or tools
can appear twice.

## Check that it works

Ask Claude Code: *"Check my Google Flow session."* It calls a read-only gflow tool, which spends no
credits.

## What to ask for

- *"Make a 16:9 hero image for this project's landing page, then copy it into `assets/`."*
- *"Animate `assets/hero.png` with a slow push-in, and spend at most 20 credits."*
- *"How many Flow credits do I have left?"*

## Keep control of the credits

Video generation spends Flow credits. Ask for a maximum per request, and check that the assistant
passes `max_credits`. `gflow config set GFLOW_CLI_MAX_CREDITS 20` sets a default cap that a server started by your
client also reads. It applies to requests that pass no `max_credits`; a value the assistant passes
replaces it, even when higher. A video upscale takes no per-request value, so only the default
caps a 4K upscale. Restart the client,
and `gflow serve` if it is running, after setting it: a process that is already running keeps the old value.

To stop the server from spending at all, register it without the tools that spend credits. That does
not cover a `gflow` command the assistant runs in a terminal. If you installed the plugin, disable it first with
`claude plugin disable gflow@gflow-cli`, because its own server keeps those tools.

```bash
claude mcp add --scope user gflow -- gflow mcp run --no-spend
```

This removes image generation as well as video. If `gflow` is already registered, run
`claude mcp remove gflow -s user` first.

## Next steps

- [Google Flow MCP server](GOOGLE_FLOW_MCP.md): the other clients
- [Bulk image generation](GOOGLE_FLOW_BULK_IMAGE_GENERATOR.md)
- [MCP reference](MCP.md): every tool and the security model
