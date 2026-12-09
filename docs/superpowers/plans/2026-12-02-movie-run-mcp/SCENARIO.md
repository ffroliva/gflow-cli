# Scenario: `gflow_movie_run` over MCP, with local and remote manifest resolution (#1459)

## Context

Issue #1459 asks for the multi-scene `gflow movie run` pipeline on the MCP surface, so that an MCP
client (stdio `gflow mcp run` or HTTP `gflow serve`) can run a manifest of scenes with resume and a
credit cap at the tool boundary. A pre-implementation review (`/gflow:predict`, five personas, all
CAUTION) established the facts this analysis builds on:

- `movie run` downloads every scene's clip from Flow (`cli_movie.py:1058-1064`); `--stitch` is a
  local ffmpeg preview (`cli_movie.py:232-233`, `:1115`). It does not reduce transfers; it adds
  resume and a run-wide credit budget (`CreditBudget`, `api/credit_cap.py:88-110`).
- `scene create` stays exempt: on an account served flow.google.com it reads the retired labs.google
  session and Flow answers HTTP 410 (`docs/BROWSER_MODES.md`, #639/#1587).
- The run logic lives in `cli_movie.py` (`_run_movie`) and prints to a stdout `Console`
  (`cli_movie.py:90`), so it cannot be called from the stdio MCP server as it is.
- The manifest holds prompts and names only, except instruction-card `ref` values
  (`cli_instructions.py:164-171`, resolved against the working directory and uploaded) and
  `output_dir` (`paths.py:115-118`, `expanduser()` only). Resume state and handoff files are written
  beside the manifest (`movie_manifest.py:874-876`, `cli_movie.py:665`).
- A scene billed by Flow whose download failed is saved as `completed` with no local file
  (`cli_movie.py:575-582`) and is skipped on re-run (`:744-757`): the clip is never fetched.
- A run with failed scenes exits 0 under the default `--continue-on-error` (`cli_movie.py:648-650`).

## Resolution modes

| Mode | Caller | Manifest input | Files |
|---|---|---|---|
| **Local** | stdio `gflow mcp run`, or a caller on the same host | `manifest_path`: a path **relative to the output directory**, confined by `_confine_to_output_dir` (`mcp/tools.py:704`) | state, handoff and clips under the confined output directory |
| **Remote** | HTTP `gflow serve` | `manifest_toml`: the manifest as text, with a caller-chosen `run_id` | state and handoff at `<out>/movies/<run_id>/`, clips under the same confined directory; results carry media ids for `gflow_download_media` |

Exactly one of `manifest_path` / `manifest_toml` is accepted. Both modes are available on both
transports; the confinement rules are identical, so the mode is a property of the input, not of the
transport. The manifest format itself does not change.

## Coverage map

| Dimension | Active | Why |
|---|---|---|
| D1 Auth & session | yes | a long run outlives the session; one profile held for many minutes |
| D2 WAF / reCAPTCHA | yes | N billed submits from one headless context are unmeasured |
| D3 Selector drift / locale | partial | only through the existing composer path; no new selectors |
| D4 Batch manifest & resume | **core** | resume, re-billing, re-fetch, run_id collisions |
| D5 Concurrency | yes | profile lease, concurrent movie runs, other tools blocked |
| D6 Data layer | yes | failure rows for a movie task, per-scene operation records |
| D7 Errors & exit codes | yes | partial failure, cap overrun, cancel mid-run |
| D8 Cross-platform paths | yes | Windows paths in TOML, UNC refs, relative path resolution |
| D9 Transport | partial | the clip download failure that motivated #1459 |
| D10 Headless vs headed | yes | display-less `serve` hosts; cards/characters force headed |
| D11 Input validation | yes | manifest size, scene count, run_id shape, empty manifest |
| D12 Observability | yes | stdout must stay clean under stdio; progress events |
| D13 MCP parity | **core** | option mapping, queued payload, description text |

## Scenario table

| # | Dimension | Scenario | Severity | Expected behaviour | Test category |
|---|---|---|---|---|---|
| 1 | D4 | Scene billed, download fails; the run is re-run (CLI or MCP) | Critical | Re-run fetches the clip by its banked media id, spends no credits, and records the local path. Never re-submits. | Unit + Integration |
| 2 | D4 | Remote caller retries the same call after a dropped HTTP connection | Critical | Same `run_id` resumes from the state file; completed scenes are skipped; no scene is billed twice. | Integration |
| 3 | D4 | Remote caller sends a changed manifest under an existing `run_id` | High | Scenes whose prompt or settings changed are regenerated (billed) only as today's CLI does; the result names which scenes were regenerated. The tool description states this. | Unit |
| 4 | D4 | Two calls with the same `run_id` at once | Critical | The second is refused before any submit (state lock), with a Problem Details error naming the running task. | Integration |
| 5 | D4/D11 | `manifest_toml` without `run_id` | High | Refused at the boundary (exit 2 class, `fix_input`): resume needs a key. | Unit |
| 6 | D11 | `run_id` with path separators, `..`, a drive letter or over 64 characters | High | Refused; `run_id` matches `[A-Za-z0-9._-]{1,64}`. | Unit |
| 7 | D8/D11 | `manifest_path` absolute, `..`-escaping, a symlink out of the output directory, or a UNC path | Critical | Refused by `_confine_to_output_dir` before the file is read. | Unit |
| 8 | D8 | Manifest `output_dir` points outside the output directory | Critical | Ignored or refused on the MCP path; all writes stay under the confined directory. The CLI keeps today's behaviour. | Unit |
| 9 | D8 | Instruction-card `ref` is an absolute path, `..`, or `\\host\share\x.png` | Critical | Refused on the MCP path before any file is opened (no SMB connection on Windows). | Unit |
| 10 | D10/D1 | Manifest has characters with `face_prompt` or instruction cards, account served flow.google.com | High | Refused before any submit: "on an account served flow.google.com, gflow cannot drive instruction cards / face-prompt characters yet" (#639/#1587). | Unit + BDD |
| 11 | D10 | Manifest needs a headed browser and the server has no display | High | Refused before any submit with a remediation naming `browser_visibility` and the plain-manifest alternative. A caller cannot force headless on a surface measured headed. | Integration |
| 12 | D7 | No `max_credits` on the call and no `GFLOW_CLI_MAX_CREDITS` | Critical | Refused: the MCP tool requires an explicit run-wide cap. | Unit |
| 13 | D7 | Run-wide cap reached at scene k | High | Stops before scene k's submit; result `partial`, exit 45 class, `completed_media_ids` for scenes 1..k-1. | Unit |
| 14 | D7 | One scene fails with `fail_fast=false` | High | Run continues; result `status: partial` with per-scene status. The MCP result is never a plain success when a scene failed. | Unit |
| 15 | D7 | `fail_fast=true`, scene 2 of 5 fails | High | Stops; scenes 3..5 reported `not_started`; completed ids returned. | Unit |
| 16 | D5/D7 | `tasks/cancel` while scene k is generating | Critical | Scenes after k never start; scene k reported `abandoned` (Flow may still bill it); scenes 1..k-1 keep their media ids. The result says which. | Integration |
| 17 | D5 | Another MCP tool on the same profile during a movie run | Medium | Lease released between scenes (one queued unit per scene) or the other call gets `ProfileLockedError` with a remediation naming the running movie task. Decided in the plan. | Integration |
| 18 | D5 | Server restarts mid-run | Critical | On restart the queue classifies the in-flight scene via its checkpoint; a resumed call with the same `run_id` continues without re-billing settled scenes. | Integration |
| 19 | D12 | `gflow_movie_run` under stdio `gflow mcp run` | Critical | Nothing is written to stdout; progress goes to structlog. A test asserts stdout is protocol-only. | Integration |
| 20 | D2 | Five scenes back to back, headless, one profile | High | Inter-scene pacing kept (5 s today); an unbilled `PUBLIC_ERROR_UNUSUAL_ACTIVITY` refusal follows the existing retry-once rule; a billed refusal stops the run as `partial`. | E2E live |
| 21 | D9 | Download of a scene's clip fails after Flow accepted it | Critical | Scene marked `downloaded: false` with its media id; the result tells the caller to fetch it with `gflow_download_media`; a re-run fetches it (scenario 1). | Integration |
| 22 | D11 | Empty manifest, zero scenes, duplicate scene ids, manifest over a size limit | Medium | Refused at parse with the existing `ConfigurationError` messages; inline TOML capped (size decided in the plan). | Unit |
| 23 | D8 | Windows path written in a TOML basic string (`"C:\new"`) | Low | Parse error or a refused path, never a silent wrong path; docs show literal strings (`'C:\x'`). | Unit |
| 24 | D6 | A movie task fails | Medium | A failure row is written (today an unknown `OperationKind` is swallowed, `daemon.py:711-714`); per-scene operation rows exist. | Unit |
| 25 | D13 | `--no-spend` server | High | `gflow_movie_run` is hidden (listed in `_SPEND_TOOLS`, `server.py:202`). | Unit |
| 26 | D13 | Parity gate | High | `movie run` mapped in `test_cli_parity.py`; `continue_on_error` aliased to `fail_fast`; `dry_run`, `stitch`, `no_max_credits`, `out_dir_override` mapped or exempted with reasons; `movie template` exempt with a pointer to `gflow://docs/movie`. | Unit |
| 27 | D13 | Queued (`wait=false`) path | High | A `movie` task type (or one queued unit per scene) round-trips every payload key; the result handle reports per-scene status while running. | Unit |
| 28 | D13 | Tool `description=` text | Medium | States: spends credits per scene; same `run_id` resumes; cards replace the project's card set; what flow.google.com cannot drive yet; `downloaded: false` means billed, fetch with `gflow_download_media`. | Unit |
| 29 | D7 | CLI `movie run` with a failed scene | Medium | Exit code decided in the plan (today 0). A change is a contract change and is recorded in CHANGELOG. | Unit |

## Must-cover before merge (Critical + High)

Scenarios 1, 2, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 18, 19, 20, 21, 25, 26, 27, and 3.

## Deferred (Medium + Low)

17 (decided in the plan, may stay a documented limit), 22 size cap value, 23, 24, 28 wording review, 29.

## Suggested BDD scenarios

```gherkin
Feature: Movie run resume and re-fetch

  Scenario: A billed scene whose download failed is fetched on re-run without a new submit
    Given a movie state where scene "s2" is completed with media id "m2" and no local file
    When the movie is run again
    Then the clip for "m2" is downloaded
    And no generation is submitted for "s2"

  Scenario: An inline manifest without a run id is refused before any submit
    Given an MCP call to gflow_movie_run with manifest_toml and no run_id
    Then the call fails with a fix_input problem
    And no generation is submitted

  Scenario: A manifest path outside the output directory is refused
    Given an MCP call to gflow_movie_run with manifest_path "../movie.toml"
    Then the call fails before the file is read

  Scenario: Instruction cards are refused on an account served flow.google.com
    Given a manifest with an instructions card
    And the account is served flow.google.com
    When gflow_movie_run is called
    Then the call fails before any submit
    And the message says gflow cannot drive instruction cards on flow.google.com yet
```

```gherkin
@e2e @e2e_video
Feature: Movie run over MCP against real Flow

  Scenario: A two-scene plain manifest runs headless and resumes without re-billing
    Given a plain two-scene manifest and a run id
    When gflow_movie_run completes
    And gflow_movie_run is called again with the same run id
    Then the second call submits nothing
    And both scenes report a downloaded clip
```

The offline features are bound from `tests/features/test_movie_run_mcp_steps.py`; the `@e2e` feature
from `tests/e2e/test_movie_run_mcp_bdd.py`.

## Known-issues cross-reference

- #639 / #1587: instruction cards, scenes and face-prompt characters cannot be driven on an account
  served flow.google.com yet. Scenario 10 refuses those manifests on that host; it does not resolve
  the issue.
- #1484 (v0.108.0): clip-route re-open on a lost reply reduces scenario 21's frequency; it does not
  remove the need for re-fetch on resume.
