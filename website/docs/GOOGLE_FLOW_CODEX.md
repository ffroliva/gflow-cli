---
description: "Google Flow in Codex: add the free gflow-cli MCP server with one command to generate Veo video and Nano Banana images with your own Google account."
---

# Google Flow in Codex: setup

To use Google Flow in Codex, add gflow-cli, a free and open-source MCP server, with
`gflow mcp setup --target codex`. Codex can then generate Veo video and Nano Banana images with
your own Google account: video uses its Flow credits, images its daily limit. Neither Google nor
OpenAI publishes this server.

## Before you start

You need a Google account with access to Flow, Google Chrome and
[uv](https://docs.astral.sh/uv/getting-started/installation/).

```bash
uv tool install gflow-cli
gflow auth login --browser chrome
```

## Add gflow to Codex

```bash
gflow mcp setup --target codex
codex mcp list
```

The first command writes this entry to `~/.codex/config.toml`:

```toml
[mcp_servers.gflow]
command = "/full/path/to/gflow"
args = ["mcp", "run"]
tool_timeout_sec = 900
```

The long timeout matters: video generation can outlast Codex's default tool timeout. An entry that already exists is not changed, so add the line by hand if yours came from
`codex mcp add`.

## Check that it works

Ask Codex: *"Check my Google Flow session."* It calls a read-only gflow tool, which spends no
credits. Codex asks for approval before a tool call. A non-interactive `codex exec` run cannot ask,
so it cancels the call: run the check in an interactive session.

## What to ask for

- *"Make a 9:16 image of a paper boat on a rainy street."*
- *"Animate that image with a slow push-in, and spend at most 20 credits."*
- *"How many Flow credits do I have left?"*

## Keep control of the credits

Video generation spends Flow credits. Ask for a maximum per request, and check that the assistant
passes `max_credits`. `gflow config set GFLOW_CLI_MAX_CREDITS 20` sets a default cap that a server started by your
client also reads. It applies to requests that pass no `max_credits`; a value the assistant passes
replaces it, even when higher. A video upscale takes no per-request value, so only the default
caps a 4K upscale. Restart the client,
and `gflow serve` if it is running, after setting it: a process that is already running keeps the old value.

To stop the server from spending at all (a `gflow` command run in a
terminal is not covered), remove the tools that spend credits: change the entry's arguments to `["mcp", "run", "--no-spend"]`. This removes image
generation as well as video.

## Next steps

- [Google Flow MCP server](GOOGLE_FLOW_MCP.md): the other clients
- [Bulk image generation](GOOGLE_FLOW_BULK_IMAGE_GENERATOR.md)
- [MCP reference](MCP.md): every tool and the security model
