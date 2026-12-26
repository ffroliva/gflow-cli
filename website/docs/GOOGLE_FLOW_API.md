---
description: "Google Flow has no public API. Compare the official Gemini API with automating Flow on your own credits, and call Flow from a script or over HTTP."
---

# Google Flow API: what exists and what does not

There is no public Google Flow API: Google does not offer one. There are two ways to generate the same kind of
media from code: Google's paid Gemini API, which gives official access to the Veo and Nano Banana
models, or a third-party tool that automates Flow with your own account and its credits. gflow-cli
is a tool of the second kind.

## Which one to use

| Aspect | Gemini API (official) | Automating Flow (unofficial) |
|---|---|---|
| Provided by | Google | Third parties, such as gflow-cli |
| Supported by Google | Yes | No; it can break when Flow changes |
| You pay with | A billed API key | Your Google account: Flow credits for video, a daily limit for images |
| Flow projects, characters and scenes | No | Yes, as far as the tool supports them |
| Account risk | Normal API terms | Read [account safety](ACCOUNT_SAFETY.md) first |

Google also offers a Flow connection inside the Gemini app, listed in its
[connected apps table](https://support.google.com/gemini/table/17434654?hl=en-GB). It is a chat
feature, not an API.

For a commercial product that needs a contract and stable behaviour, use the
[official Google Gen AI SDK](https://github.com/googleapis/python-genai). To script work you already
do by hand in Flow, automate Flow.

## Call Google Flow from a script

```bash
uv tool install gflow-cli
gflow auth login --browser chrome
gflow image t2i "a paper boat on a rainy street" --json
# animate a picture you already have
gflow video i2v ./product.png "slow camera push-in" --max-credits 20 --json
```

`--json` prints a machine-readable result, and failures have documented
[exit codes and error fields](ERRORS.md).
Most videos with a credit cap open a Chrome window, so run them on a machine with a display
([browser modes](BROWSER_MODES.md)).

## Call Google Flow over HTTP

`gflow serve` starts a local server with an OpenAI-compatible image endpoint and an MCP endpoint:

```bash
gflow serve --host 127.0.0.1 --port 8000
```

- `POST /v1/images/generations` creates images.
- `POST /v1/images/edits` edits images.
- `/mcp` serves MCP clients, including the video tools.

There is no OpenAI-compatible video endpoint. The [MCP reference](MCP.md) covers authentication and
the limits of each endpoint.

## Common questions

### Is there a Google Flow API key?

No. Keys from Google AI Studio are for the Gemini API and do not give access to Flow or its credits.

### Is there a free Google Flow API?

gflow-cli is free and [open source on GitHub](https://github.com/ffroliva/gflow-cli), but Flow's own limits and credits still apply to each generation.

### Can an AI assistant call Google Flow?

Yes, through MCP. See the [Google Flow MCP server](GOOGLE_FLOW_MCP.md) page.
