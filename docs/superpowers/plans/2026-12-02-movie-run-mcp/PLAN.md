# `gflow_movie_run` over MCP Implementation Plan

> **For agentic workers:** Run `/gflow:status --feature movie-run-mcp` to find the next
> unchecked task. Implement one task at a time. Run `/gflow:check` before every commit.

**Goal:** an MCP client (stdio `gflow mcp run` or HTTP `gflow serve`) runs a multi-scene movie
manifest with `gflow_movie_run`, with resume by `run_id`, a required run-wide credit cap, per-scene
status in the result, and every file it reads or writes confined to the output directory.

**Architecture:** the run loop moves out of `cli_movie.py` into a service,
`services/movie_run.py`, that reports progress through a callback and returns a typed result instead
of printing; `cli_movie.py` becomes a thin adapter that prints. A new `mcp/movie_tools.py` resolves
the manifest (local path or inline TOML), applies the MCP-only refusals, and queues **one `movie`
task** that the worker runs through a dispatch-dict entry. The manifest format and the CLI's
behaviour (including the #1717 re-fetch and exit codes) do not change.

**Predict verdict:** CAUTION, 5/10 (five personas, all CAUTION). The feature is built with the edge
cases in `SCENARIO.md` (this directory) resolved as listed below.

**Depends on:** #1717 (re-fetch of billed scenes, `_run_movie` returning the outcome) merged to
`develop`; this branch is rebased onto it before Task 3.

**Risk register:**

| Severity | Risk | Mitigation |
|---|---|---|
| Critical | A resumed or retried call bills a scene twice | State file per `run_id`; a scene is written `submitted` with its media id the moment Flow accepts it, and a `submitted` scene is fetched, never re-submitted (Task 4) |
| Critical | Manifest, `output_dir` or card `ref` reaches outside the output directory (UNC/SMB on Windows) | `manifest_path` through `_confine_to_output_dir`; inline manifests get their state under `<out>/movies/<run_id>/`; manifest `output_dir` and card `ref` confined or refused before any file is opened (Task 6) |
| Critical | Stdout writes corrupt the stdio JSON-RPC stream | Service never prints; CLI adapter owns the console; stdio subprocess test (Task 9) |
| Critical | Two calls with one `run_id` race on one state file | Exclusive lock file in the run directory with the owning task id; a live holder refuses the second call, a dead one is taken over (Task 5) |
| High | One task holds the profile for 10-40 minutes | Documented limit (scenario 17); other calls get the existing `ProfileLockedError` after the MCP lease wait |
| High | Cancel mid-scene leaves the scene billed with no record | `CancelledError` lands at the next `await`; the scene's `submitted` state survives; the reply reports it `billed_not_downloaded` (Task 7) |
| High | Surfaces flow.google.com cannot drive yet (cards, face-prompt characters) bill a broken run | Refused before any browser starts (Task 6) |

---

## Design decisions (fixed before code)

1. **One `movie` task, not one queued unit per scene.** The run-wide `CreditBudget`, the brief-sync
   memo, inter-scene pacing and character creation are per-run state; splitting them across queue
   rows would need a second ledger. Consequences: the profile lease is held for the whole run
   (scenario 17 stays a documented limit); cancel lands between or inside scenes through
   `CancelledError`; restart safety comes from the per-run state file, not the queue checkpoint.
2. **Queue checkpoint.** The handler writes `phase=remote_started`, `may_have_spent=True` and the
   accepted media ids to the row's checkpoint on the first accepted scene, so `classify_interrupted`
   reports a restarted movie task `indeterminate`, never `failed` (scenario 18). Resume is a new call
   with the same `run_id`.
3. **Scene states.** `SceneState.status` gains `submitted` (accepted by Flow, not yet finished).
   `_needs_fetch` treats `submitted` like completed-without-file: fetch by media id, never
   re-submit. Result status per scene: `ok`, `billed_not_downloaded`, `unconfirmed`, `failed`, `not_started` (a scene a cancel stopped mid-render stays `billed_not_downloaded`). Run status: `ok` (every scene `ok`), `partial`, `failed` (none `ok`).
4. **Inputs.** Exactly one of `manifest_path` / `manifest_toml`.
   - `manifest_path`: relative to the output directory, through `_confine_to_output_dir`; state and
     handoff stay beside it (the CLI layout).
   - `manifest_toml`: at most 64 KiB, with a `run_id` matching `[A-Za-z0-9._-]{1,64}` and not `.` or
     `..`; the manifest is written to `<out>/movies/<run_id>/movie.toml`, so state and handoff land
     beside it.
   - Clips go to the manifest's `output_dir` confined to the output directory when set, otherwise
     `<out>/movies/<run_id>/` (inline) or the CLI default (path mode).
5. **Cap.** `max_credits` on the call, else `GFLOW_CLI_MAX_CREDITS`; neither is a `fix_input`
   refusal. There is no MCP twin of `--no-max-credits`.
6. **Exit codes (scenario 29).** Decided in #1717: CLI exits 0 / 80 / first scene error. The MCP
   result carries the same outcome as `status`.

---

## File structure

### New files
```
src/gflow_cli/services/movie_run.py
  run_movie(...) -> MovieRunResult: the run loop, progress via a MovieProgress callback
src/gflow_cli/mcp/movie_tools.py
  gflow_movie_run tool: input resolution, refusals, enqueue
tests/services/test_movie_run.py
  service unit tests (moved and new)
tests/mcp/test_movie_tools.py
  boundary refusals, payload round trip, result shape
tests/features/movie_run_mcp.feature + tests/features/test_movie_run_mcp_steps.py
  offline BDD from SCENARIO.md
tests/e2e/test_movie_run_mcp_bdd.py (+ .feature)
  @e2e @e2e_video two-scene live run and same-run_id resume
```

### Modified files
```
src/gflow_cli/cli_movie.py           thin adapter: parse, print header/plan/summary, call the service
src/gflow_cli/movie_manifest.py      SceneState "submitted"
src/gflow_cli/worker/codec.py        "movie" task type + MovieTaskRequest DTO
src/gflow_cli/worker/daemon.py       dispatch-dict entry for "movie"
src/gflow_cli/mcp/server.py          gflow_movie_run in _SPEND_TOOLS; register movie_tools
src/gflow_cli/worker/codec.py        task_partial / task_warnings carry a movie task's reply
src/gflow_cli/mcp/instructions.py    no-spend list
tests/mcp/test_cli_parity.py         movie run mapped; aliases and exemptions
docs/MCP.md, docs/USAGE.md, docs/MOVIE.md, docs/CONFIGURATION.md, README*.md, llms.txt,
index.html, lhm.plugin.json, website mirror, CHANGELOG.md
```

---

## Task 1 — Golden master for the move (test scaffold)

**What:** pin the CLI's observable behaviour before the run loop moves.

**Files:** `tests/cli/test_cli_movie.py` (existing), `tests/services/test_movie_run.py` (new, red)

**Steps:**
- [x] Record on develop: `movie run` output lines for a two-scene mocked run (header, per-scene
  lines, summary), the state file JSON, the handoff JSON, and the exit code for all-ok / partial /
  none-delivered
- [x] Prove it can fail: change one summary string, watch it go red, revert
- [x] Red service tests: `run_movie` exists, returns `MovieRunResult`, writes nothing to stdout
  (`capsys.readouterr().out == ""`)

**Tests created (red):**
- [x] `test_service_never_writes_stdout` — scenario 19 at unit level
- [x] `test_result_per_scene_status` — ok / billed_not_downloaded / failed / not_started

---

## Task 2 — BDD scaffold (red)

**What:** the four offline Gherkin scenarios from `SCENARIO.md` plus scenarios 2, 4, 12, 14, 15.

**Files:** `tests/features/movie_run_mcp.feature`, `tests/features/test_movie_run_mcp_steps.py`

**Tests created (red):**
- [x] billed scene fetched on re-run without a submit (1)
- [x] inline manifest without `run_id` refused before any submit (5)
- [x] manifest path outside the output directory refused before the file is read (7)
- [x] instruction cards refused on flow.google.com (10)
- [x] same `run_id` twice: completed scenes skipped, nothing billed twice (2)
- [x] concurrent same `run_id`: second call refused naming the running task (4)
- [x] no cap anywhere: refused (12)
- [x] `fail_fast=false` with one failed scene: `partial` with per-scene status (14)
- [x] `fail_fast=true`: later scenes `not_started`, completed ids returned (15)

---

## Task 3 — Move the run loop into `services/movie_run.py` (refactor, no body changes)

**What:** move `_run_movie`, `_run_scenes`, `_run_one_scene`, `_fetch_billed_clip`,
`_create_movie_characters`, `_create_character`, `_generate_scene`, `_sync_scene_instructions`,
`MovieRunContext` and their helpers; `cli_movie.py` re-imports them. Bodies, log events and error
handling unchanged.

**Steps:**
- [x] Rebase onto `develop` with #1717
- [x] Move by `git mv`-style cut/paste; update `patch("gflow_cli.cli_movie.X")` targets in tests
- [x] Golden master from Task 1 green; `check_size` baseline not raised

---

## Task 4 — Service: progress callback, typed result, `submitted` state

**What:** replace `console.print` in the moved code with `progress(event, **fields)`; return
`MovieRunResult`; persist `submitted` on `on_started`.

**Files:** `services/movie_run.py`, `movie_manifest.py`, `cli_movie.py` (console reporter)

**Steps:**
- [x] `MovieProgress = Callable[[str], None]` (one Rich-markup line); CLI passes a reporter that
  prints the exact Task 1 strings; MCP passes a structlog reporter
- [x] `on_started` writes `SceneState(status="submitted", media_id=...)` and saves the state
- [x] `_needs_fetch` covers `submitted`; `is_stale_for` never regenerates a `submitted` scene
- [x] `MovieRunResult(status, scenes, completed_media_ids, regenerated, state_path, handoff_path)`;
  `regenerated` lists scenes re-billed because their prompt changed (scenario 3)
- [x] `ffmpeg` in `--stitch` runs with `stdout=DEVNULL` (no fd-1 writes)

**Tests:**
- [x] Golden master green (CLI output unchanged)
- [x] `submitted` scene on resume is fetched, generate not called (scenarios 1, 18)
- [x] changed prompt under an existing state: scene in `regenerated` (3)
- [x] cap reached at scene k: raises exit 45 class with ids of 1..k-1 (13)

---

## Task 5 — Run lock

**What:** a kernel lock on byte 0 of `<run dir>/.movie.lock` (the `profile_lease` mechanism), owner task id written after it. A live holder refuses with `ConfigurationError` naming the task; the OS releases the lock when its holder exits, so a crashed run never blocks a resume.

**Tests:**
- [x] second concurrent call refused before any browser (4)
- [x] a holder process that exits releases the lock (kernel lock, no pid takeover) (18)

---

## Task 6 — MCP tool `gflow_movie_run` (`mcp/movie_tools.py`)

**What:** signature

```python
gflow_movie_run(
    manifest_path: str | None = None,   # relative to the output directory
    manifest_toml: str | None = None,   # inline manifest, needs run_id
    run_id: str | None = None,
    max_credits: int | None = None,     # ge=0; else GFLOW_CLI_MAX_CREDITS; else refused
    fail_fast: bool = False,            # CLI --continue-on-error/--fail-fast
    out_dir: str | None = None,         # confined; CLI --out-dir
    profile: str | None = None,
    wait: bool = True,
    browser_visibility: str | None = None,
) -> dict
```

**Steps (refusals, all before any browser or file read beyond the manifest):**
- [x] exactly one of `manifest_path` / `manifest_toml` (scenario 5); `run_id` shape (6); size cap
- [x] `manifest_path` via `_confine_to_output_dir` (7); parse via `MovieManifest.from_toml_path` on the stored file
  for inline input
- [x] manifest `output_dir` and every card `ref` confined; UNC / device paths refused before
  `Path.resolve()` touches them (8, 9)
- [x] host Flow serves flow.google.com and the manifest has instruction cards or face-prompt
  characters: refused, "on an account served flow.google.com, gflow cannot drive instruction cards
  / face-prompt characters yet" (#639, #1587) (10)
- [x] a non-plain manifest (needs a headed browser) with no display: refused with a remediation
  naming `browser_visibility` and the plain-manifest alternative (11)
- [x] cap resolution (12); in `_SPEND_TOOLS` (25); registered in `server.py`
- [x] `description=` states: spends credits per scene; same `run_id` resumes; cards replace the
  project's card set; what flow.google.com cannot drive yet; `billed_not_downloaded` means fetch
  with `gflow_download_media` or re-run (28)

**Tests:** one per refusal above; `--no-spend` hides the tool.

---

## Task 7 — Worker and queue

**What:** `"movie"` in `codec._KNOWN_TASK_TYPES` with a `MovieTaskRequest` DTO (manifest path,
out_dir, max_credits, fail_fast); `movie` joins the extend/edit dispatch dict in `daemon.py`;
the movie handler re-checks the manifest, calls `run_manifest` with the task's checkpoint
observer (wrapped so spend never goes back), and the reply is read through
`codec.task_partial` / `task_warnings` from the per-task result file or the state file.

**Tests:**
- [x] every payload key round-trips encode → decode → handler (27)
- [x] `tasks/get` while running reports per-scene status read from the state file (27)
- [x] a cancel at scene k's submit gate stops the run even under continue-on-error, so later
  scenes never start (`TaskCancelledError` is re-raised like a cap); scene k reports
  `billed_not_downloaded` when Flow had accepted it
  (16)
- [x] restart with an accepted scene: the row stays past submit (monotonic observer test),
  and a `submitted` scene resumes by fetch, never a new submit (service test)
  (18)
- [x] a failed movie task writes its failure status (24, Medium: operation row optional)

---

## Task 8 — CLI ↔ MCP parity

**Steps:**
- [x] `CLI_TO_MCP["movie run"] = "gflow_movie_run"`; remove its `_MCP_EXEMPT` row
- [x] `_LEAF_PARAM_ALIASES`: `movie run:continue_on_error → fail_fast` (inverted, stated in the
  description), `movie run:out_dir_override → out_dir`, `movie run:manifest_path → manifest_path`
- [x] `_OPTION_EXEMPT`: `dry_run` (prints a plan to the terminal; an MCP caller reads the manifest
  itself), `stitch` (local ffmpeg preview, not a deliverable), `no_max_credits` (MCP requires a
  cap)
- [x] `movie template` stays exempt, reason pointing to `gflow://docs/movie`
- [x] `/gflow:check` step 1b, six mirror axes

---

## Task 9 — Stdio and serve integration

**Tests:**
- [x] in-process, with the server's logging setup: a full `gflow_movie_run` writes nothing
  to stdout (19); the stdio subprocess test still covers the transport itself
- [x] a repeated call with the same `run_id` resumes and bills nothing twice (BDD, 2); a
  real dropped connection is not simulated

---

## Task 10 — Docs

- [x] `docs/MCP.md` (tool section, resume, refusals, limits incl. the held profile lease),
  `docs/MOVIE.md` (MCP section), `docs/USAGE.md`, `docs/CONFIGURATION.md` (`GFLOW_CLI_MAX_CREDITS`
  required for MCP movie runs), `mcp/instructions.py`, `lhm.plugin.json`, README tool counts (all
  files `test_readme_counts.py` checks), website mirror, CHANGELOG

---

## Task 11 — Live verification

- [x] `gflow auth status` and `gflow credits user` on a flow.google.com profile; browser lease via
  `agentctl`
- [x] `@e2e @e2e_video`: two-scene plain manifest over MCP; both scenes `ok`; second call with the
  same `run_id` submits nothing (20). `tests/e2e/test_movie_run_mcp_video_e2e.py`: 1 passed in
  122 s; two 3 s Omni 1.2 clips spent 6 credits; the resumed call sent nothing
- [x] $0 live run of the MCP path (`tests/e2e/test_movie_run_mcp_e2e.py`): two billed scenes with
  no local file fetched, nothing generated, blocking and queued; two refusals at no cost
- [x] Review: council dimensions (security, tests, docs and parity), `/code-review xhigh` and
  `/ponytail-review xhigh`; every must-fix addressed. SonarCloud: 0 new issues, 0 hotspots

---

## Definition of done

- [x] All task steps checked off
- [x] `/gflow:check` green (ruff / format / pyright / pytest ≥ 80% coverage)
- [x] `CHANGELOG.md` `[Unreleased]` updated
- [x] Docs updated (Task 10)
- [x] BDD covers all 23 Critical + High scenarios (1-16, 18-21, 25-27 and 3)
- [x] No `# TODO` in the diff without an issue link
- [x] Task 1 golden master seen failing on a deliberate mutation and passing on develop
- [x] Live e2e result in the PR
- [x] Worktree clean

## Scenario coverage map

| Scenario | Task |
|---|---|
| 1, 21 | 4 (and #1717) |
| 2 | 2, 9 |
| 3 | 4 |
| 4 | 5 |
| 5, 6, 7, 8, 9, 10, 11, 12, 25 | 6 |
| 13, 14, 15 | 2, 4 |
| 16, 18, 27 | 7 |
| 19 | 1, 9 |
| 20 | 11 |
| 26 | 8 |
| 17, 22, 23, 24, 28, 29 (Medium/Low) | 5-7 notes; 29 decided in #1717 |

## Decision log

| Date | Decision | Why | Rejected |
|---|---|---|---|
| 2026-12-02 | One `movie` task per call | Budget, brief memo, pacing and character creation are per-run state | One queued unit per scene: a second ledger for the budget and order, and lease churn between scenes |
| 2026-12-02 | `submitted` scene state written on Flow's acceptance | Restart or cancel mid-scene must never re-bill on resume | Relying on the queue checkpoint alone: it does not survive into a new call's run |
| 2026-12-02 | Inline manifest stored at `<out>/movies/<run_id>/movie.toml` | State and handoff then follow the CLI's beside-the-manifest layout | A separate state root for inline runs: two layouts to document |
| 2026-12-02 | CLI exit 0 / 80 / first error | Shipped in #1717; same as a partial image run | A new exit code for movies |
| 2026-12-02 | Run lock is a kernel file lock, not a pid file with `O_EXCL` | The OS releases it when the holder dies, so no liveness check or stale-lock takeover is needed; same mechanism as `profile_lease` | `O_EXCL` + pid: Windows has no safe `kill(pid, 0)` |
| 2026-12-02 | The MCP reply is `status: completed` with `partial` | `tasks/get` marks any other status `isError`; a partial image result already uses this shape | `ok` / `partial` statuses: a successful queued movie would read as an error |
| 2026-12-02 | No `abandoned` scene status | A cancelled mid-render scene is `billed_not_downloaded`: Flow may still render and bill it, and the next call fetches it | A separate status the caller would treat the same way |
| 2026-12-02 | The queue checkpoint is wrapped so spend never goes back | The worker's observer resets the row to `claimed` on an unbilled refusal; in a movie an earlier scene may have billed | One checkpoint per scene: a second ledger |
| 2026-12-02 | The movie reply comes through `codec.task_partial` / `task_warnings` | `mcp/tools.py` is over its size baseline and may only shrink | A branch in `task_payload` |
| 2026-12-02 | Inline manifests are written to disk before parsing; no `from_toml_text` | One parse path for both inputs, and state and handoff land beside the file | A second parser entry point |
| 2026-12-02 | One lock file per manifest (`.<stem>.lock`), held while the tool stores an inline manifest and while the worker reads it | Two manifests in one folder run independently; the worker never reads a half-written manifest | A lock per folder |
| 2026-12-02 | Each task's result file is named by its task id | A later run of the same manifest never changes an earlier task's reply | One result file per manifest |
| 2026-12-02 | `MovieState.save` replaces the file in one step | A torn state file loads as empty and would re-bill every scene | Failing the load on bad JSON (changes CLI behaviour on old state files) |
| 2026-12-02 | The cap is per call | `CreditBudget` is built per run; a resumed call starts a new cap, as the docs now state | A cap persisted across calls in the state |
