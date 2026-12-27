---
description: "gflow-cli, flow-mcp, FlowKit and useapi.net compared: how each Google Flow automation tool installs, runs and is priced, and which one fits."
---

# Google Flow automation tools compared

All of these tools are unofficial. They differ mainly in where they run and how they reach Flow:
gflow-cli is a local command line and MCP server, flow-mcp operates a Chrome window, FlowKit uses a
Chrome extension, and useapi.net is a hosted, paid API.

This page is maintained by the gflow-cli project. Facts about the other tools come from their own
public pages, read on 22 December 2026, and may have changed since.

| Feature | gflow-cli | [flow-mcp](https://github.com/GTAI-1/flow-mcp) | [FlowKit](https://github.com/crisng95/flowkit) | [useapi.net](https://useapi.net/docs/api-google-flow-v1) |
|---|---|---|---|---|
| Form | Command line, MCP server, local HTTP server | MCP server and control panel | Chrome extension and local Python agent | Hosted REST API and MCP server |
| How it reaches Flow | Direct requests with a headless browser for common jobs; a Chrome window for the rest | Clicks Flow's buttons in its own Chrome window | Sends requests from a signed-in Flow tab | Through its own servers |
| Install | `uv tool install gflow-cli` | Clone the repository and build with npm | Load the extension by hand and run the Python agent; WSL or Git Bash on Windows | Nothing to install; an API token |
| Price of the tool | Free, MIT | Free, ISC | Free, MIT | $15 a month; captcha solving costs extra after the first 300 |
| Runs without a visible browser window | Common jobs, yes; some open a window | No, a display must stay awake | No, it needs a signed-in Flow tab | Yes, it is hosted |

## Which one fits

- **Scripts, CI-style jobs and coding agents:** gflow-cli. It has JSON output, an exit code per
  failure and a credit cap that is checked before a video is submitted. Most capped videos open a
  Chrome window, so those jobs need a display.
- **A visual control panel on macOS:** flow-mcp. Its page says the Windows version has not been run
  on a real PC yet.
- **A dashboard beside an open Flow tab:** FlowKit.
- **No local software at all:** useapi.net, if a paid third party operating your Flow access is
  acceptable.
- **Pasting a list of prompts in the browser:** a Chrome extension is simpler than any of these.
- **A supported service with a contract:** Google's Gemini API, not a Flow automation tool. See
  [Google Flow API options](GOOGLE_FLOW_API.md).

## Where gflow-cli is not the best choice

- It has no graphical interface.
- Some features still open a Chrome window; [browser modes](BROWSER_MODES.md) lists them.
- It is beta software and changes often. Open problems are in [known issues](KNOWN_ISSUES.md).

To try it, follow the [three-command setup](GOOGLE_FLOW_MCP.md). To correct a fact on this page,
[open an issue](https://github.com/ffroliva/gflow-cli/issues).
