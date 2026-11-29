# Scenario: headless by default for `media trash` / `media restore` (#1554, second surface)

**Change.** Under the default browser visibility (`auto`), the page-side fallback of
`gflow media trash` and `gflow media restore` (used when the direct read is off or unavailable)
launches Chrome **headless** instead of headed, on the CLI and on the MCP tools
`gflow_media_trash` / `gflow_media_restore`. The direct path, which opens no browser, is
unchanged. An explicit setting wins and `GFLOW_CLI_TRANSPORT=ui_automation` keeps the page
headed.

**One rule, two surfaces.** `extend_visibility` is replaced by
`ui_surface_visibility(settings, surface)`, which reads the set `HEADLESS_UI_SURFACES`
(`"video extend"`, `"media trash"`). Each later surface joins the set once it is measured.

**Evidence.** [Spike 2026-11-29](../../spikes/2026-11-29-headless-media-trash.md): trash and
restore 2/2 headless, 2/2 headed control.

## Scenario table

| # | Dimension | Scenario | Severity | Expected behaviour | Test |
|---|---|---|---|---|---|
| 1 | D10 | `auto`, direct read off, trash then restore | High | page launches headless; `--json` reports `route: "ui"`, `visibility: "headless"` | Unit + E2E (CLI) |
| 2 | D10 | `GFLOW_CLI_BROWSER_VISIBILITY=headed` / `headless` | High | the explicit setting wins | Unit |
| 3 | D10 | `GFLOW_CLI_TRANSPORT=ui_automation` | High | headed under `auto` | Unit |
| 4 | D10 | an unmeasured UI surface under `auto` | High | still headed (`character create` used as the probe) | Unit |
| 5 | D9 | direct read on and accepted | Medium | no browser; `route: "direct"`, `visibility: null` | Unit + E2E (CLI, MCP) |
| 6 | D13 | MCP tools with the direct read off | High | same launch as the CLI; the result carries `route` / `visibility` | E2E (MCP) |
| 7 | D1 | signed-out profile, headless | Medium | the existing `AuthExpiredError` (no `at` token), no hung window | existing unit |
| 8 | D7 | Flow refuses `pGCYOe` (`code=5`) | Medium | `FlowApiError`, identical headless and headed (spike round 1); no retry, no relaunch | existing unit |
| 9 | D13 | `video extend` keeps its behaviour under the new rule | High | same five routing rows as before | Unit (parametrized over both surfaces) |

Deferred: macOS, Linux and labs.google (unmeasured; docs say so). There is no queued worker
path for media trash (the MCP tools run in-process).
