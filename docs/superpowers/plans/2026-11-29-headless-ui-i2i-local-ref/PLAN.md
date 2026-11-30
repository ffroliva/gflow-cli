# Headless `image i2i --ref <local file>` and the surfaces that stay headed (#1554)

**Goal:** under `auto`, an i2i request whose only reason for the UI is its local reference
files runs headless on the CLI and the MCP queued path; `instructions`, scenes and characters
are recorded as staying headed, with the evidence.

**Architecture:** `_cli_helpers.image_visibility(settings, request, *, project_id, transport)`
returns the `"image i2i --ref"` surface's visibility (via `ui_surface_visibility`) when every
reference comes from a local file (`ref_paths`, or `refs` that keep a `local_path`), no
`reference_entities`, an existing project, and the request without references is direct;
otherwise `client_visibility`.
Callers: `cli_image._planned_i2i_visibility` and `worker/daemon` (t2i/i2i tasks).

**Evidence:** [spike](../../spikes/2026-11-29-headless-character-scene-i2i.md) and
[instructions spike](../../spikes/2026-11-29-headless-instructions.md).

**Scenarios (must cover):** local files only + project → headless; no project → headed; a UUID
ref or a character beside the file → headed; an unmeasured model → headed; kill switch,
labs.google, explicit `headed` → headed; no file → the direct shape unchanged; the queued worker
plans the same; live e2e for CLI and MCP under `auto`.

## Tasks

- [x] Spikes: instructions (0/11 both modes), characters (create fails in both modes, #1587),
  scenes (410 in both modes), i2i local ref (2/2 headless, 2/2 headed).
- [x] Red tests: `tests/test_cli_browser_visibility.py::test_image_visibility` (10 rows), `tests/api/test_generation_route.py::test_local_file_refs_only`,
  `tests/worker/test_daemon.py::test_worker_i2i_with_only_a_local_ref_plans_the_measured_launch`.
- [x] `image_visibility`, `"image i2i --ref"` in `HEADLESS_UI_SURFACES`, both callers.
- [x] Docs: BROWSER_MODES (row moved; instructions/scene/character rows carry the evidence),
  README and README.zh-CN tables and limits prose, AGENTS.md, ARCHITECTURE, CONFIGURATION,
  ACCOUNT_SAFETY, MCP.md, DIRECT_TRANSPORT, the MCP tool docstring, CHANGELOG.
- [x] E2E `tests/e2e/test_local_ref_headless_bdd.py` (CLI + MCP, fresh file per scenario).
