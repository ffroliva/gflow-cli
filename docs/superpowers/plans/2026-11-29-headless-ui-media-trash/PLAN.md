# Headless-by-default `media trash` / `media restore` Implementation Plan

**Goal:** Under `auto`, the page-side fallback of `media trash` / `media restore` runs in a
headless browser on the CLI and the MCP tools, and the per-surface helper becomes one rule.

**Architecture:** `_cli_helpers.HEADLESS_UI_SURFACES` lists the measured headless UI surfaces;
`ui_surface_visibility(settings, surface, *, transport=None)` returns headless under `auto`
for a listed surface unless the kill switch is set, and an explicit setting wins through
`plan_visibility`. It replaces `extend_visibility` at its two callers
(`cli_video._extend_migrated_session`, `worker/daemon._run_video_extend_task`).
`services/media_trash._dispatch_mutation` passes it to `FlowApiClient` and returns the launch
visibility, which `MediaTrashResult` reports as `route` / `visibility`.

**Template:** [headless-ui-extend](../2026-11-28-headless-ui-extend/PLAN.md). No new transport,
auth or selector change, so no predict run.

## Task 1 — Measure ($0)

- [x] `scripts/dev/spike_headless_media_trash.py`: production service, direct read off,
  headless 2/2, headed 2/2 ([spike](../../spikes/2026-11-29-headless-media-trash.md)).

## Task 2 — Red tests

- [x] `tests/test_cli_browser_visibility.py`: five routing rows for both surfaces; an unmeasured
  surface stays headed under `auto`.
- [x] `tests/services/test_media_trash.py`: fallback visibility under `auto` / `headed` /
  `headless` and the kill switch; `route` / `visibility` on both routes.

## Task 3 — Implement

- [x] `ui_surface_visibility` + `HEADLESS_UI_SURFACES`; `extend_visibility` removed; both extend
  callers moved over.
- [x] `media_trash._dispatch_mutation` launches with it and returns the visibility;
  `MediaTrashResult.as_json` gains `route` and `visibility`.

## Task 4 — Docs and e2e

- [x] BROWSER_MODES (row moved to the measured-headless table), README + README.zh-CN tables and
  limits prose, AGENTS.md § Browser use, ARCHITECTURE, CONFIGURATION, ACCOUNT_SAFETY, USAGE,
  MCP.md, the two MCP tool descriptions, CHANGELOG.
- [x] `tests/features/media_trash_live.feature`: the CLI fallback scenario asserts the page route
  at the measured visibility; a new MCP scenario does the same with the direct read off.
- [x] Live e2e under `auto`, CLI and MCP: 8/8 passed (the CLI fallback scenario now resets settings, so it reaches the page path; before, the cached settings sent it direct).
