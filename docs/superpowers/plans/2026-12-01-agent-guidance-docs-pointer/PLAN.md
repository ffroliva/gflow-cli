# Agent Guidance (Overview + MCP Docs Resources + Error `docs` Pointer) Implementation Plan

> **For agentic workers:** Run `/gflow:status --feature agent-guidance-docs-pointer` to find the next
> unchecked task. Implement one task at a time. Run `/gflow:check` before every commit.

**Goal:** Give CLI and MCP agents a concise once-per-session overview (`docs/OVERVIEW.md` + MCP initialization `instructions`), full topic access over MCP (`gflow://docs`, `gflow://docs/{topic}`), and an actionable `docs` pointer on every RFC 9457 error envelope.

**Architecture:** Extract `ERROR_TYPE_TO_TOPIC` and formatting helpers into pure leaf module `src/gflow_cli/error_docs.py` (keeping `errors.py` <= 2000 lines), wire `docs` into `GFlowError.to_problem_details()`, CLI JSON/stderr handlers, worker queue envelopes, and MCP error envelopes (keeping `mcp/tools.py` <= 2691 lines), and load `docs/OVERVIEW.md` through `docs_catalog` into `src/gflow_cli/mcp/instructions.py` + `src/gflow_cli/mcp/resources.py`.

**Predict verdict:** GO — confidence 9/10

**Risk register:**
| Severity | Risk | Mitigation |
|---|---|---|
| High | Unmapped error `type` URI or broken doc slug | Exhaustive unit tests against all `GFlowError` subclasses and `docs/ERRORS.md` table + `docs_catalog.resolve()` |
| High | `errors.py` (2000 lines) or `mcp/tools.py` (2689 lines) violates `check_size.py` | Keep mapping in `error_docs.py`; extract `profile_error()` helper to `mcp/generation_params.py` |
| High | MCP `instructions` advertises removed spend tools under `--no-spend` | Sync `instructions` in `_apply_no_spend_policy()` with explicit no-spend brief |
| High | Adding `docs/OVERVIEW.md` disrupts `search("r2v duration")` ranking | Keep `r2v` and `duration` off the same heading line; verify `test_docs_catalog_real_docs.py` |

---

## File structure

### New files
```
docs/OVERVIEW.md
  Condensed ~3k-token agent overview backing `gflow docs overview` and MCP `instructions`.
src/gflow_cli/error_docs.py
  Mapping from RFC 9457 `type` URIs to `docs_catalog` topic slugs + CLI/MCP pointer helpers.
src/gflow_cli/mcp/instructions.py
  Builds normal and no-spend MCP initialization `instructions` from `docs/OVERVIEW.md`.
tests/test_error_docs.py
  Exhaustive verification of error type -> topic mappings, slug existence, and 64 KB cap.
tests/mcp/test_docs_resources.py
  Tests for `gflow://docs`, `gflow://docs/{topic}`, traversal/size caps, and `instructions`.
```

### Modified files
```
src/gflow_cli/errors.py          Add `docs` member to `ProblemDetails` and `GFlowError.to_problem_details()` (<= 2000 lines).
src/gflow_cli/json_output.py     Add `docs` pointer to `preflight_payload` and `unexpected_payload`.
src/gflow_cli/cli_media.py       Add `docs` pointer to non-interactive `confirmation-required` payload.
src/gflow_cli/_cli_helpers.py    Print `Docs: gflow docs <topic>` in `_handle_gflow_error`.
src/gflow_cli/cli_docs.py        Mention `gflow docs overview` in the topics table footer.
src/gflow_cli/worker/daemon.py   Add `docs` pointer to worker unknown error envelope.
src/gflow_cli/worker/queue.py    Add `docs` pointer to `CANCELLED_ERROR` and `_recovery_error`.
src/gflow_cli/mcp/generation_params.py Add `docs` to `bad_param` and extract `profile_error`.
src/gflow_cli/mcp/auth_status_errors.py Add `docs` pointer to `auth_status_error`.
src/gflow_cli/mcp/media_trash_tools.py  Add `docs` pointer to `confirmation-required` error.
src/gflow_cli/mcp/tools.py       Emit `gflow://docs/<topic>` on all MCP error paths and `task_payload`.
src/gflow_cli/mcp/server.py      Set `instructions` at init and sync on `_apply_no_spend_policy()`.
src/gflow_cli/mcp/resources.py   Add `gflow://docs` index and `gflow://docs/{topic}` bounded resource.
docs/ERRORS.md                   Document `docs` member and non-resolution of `gflow-cli.dev` URIs.
docs/MCP.md                      Document MCP initialization `instructions` and `gflow://docs/{topic}`.
docs/USAGE.md                    Document `gflow docs overview`.
CHANGELOG.md                     Record #1604 under `[Unreleased]`.
website/docs/*                   Regenerated via `scripts/ci/generate_website_docs.py`.
```

---

## Task 1 — Author `docs/OVERVIEW.md` (single source of truth)
- [x] Write `docs/OVERVIEW.md` (< 18,000 chars) covering discovery, frame/ref/character rules, credits/quotas/safety, and error envelopes + exit code families.
- [x] Keep `r2v` and `duration` off the same heading line so `test_docs_catalog_real_docs.py` stays green.

## Task 2 — Red test scaffold
- [x] Create `tests/test_error_docs.py` and `tests/mcp/test_docs_resources.py` asserting all error-doc mappings, bounds, traversal guards, `instructions`, and `--no-spend` truth rule.
- [x] Run pytest on both files to verify expected red failures.

## Task 3 — Error `docs` pointer implementation (`error_docs.py` + CLI/worker/MCP)
- [x] Implement `src/gflow_cli/error_docs.py` with full `ERROR_TYPE_TO_TOPIC` table.
- [x] Wire `docs` into `errors.py` (<= 2000 lines), `json_output.py`, `cli_media.py`, `_cli_helpers.py`, `worker/daemon.py`, `worker/queue.py`.
- [x] Wire `mcp_docs_pointer` / `with_mcp_docs` into `mcp/generation_params.py`, `mcp/auth_status_errors.py`, `mcp/media_trash_tools.py`, and `mcp/tools.py` (<= 2691 lines).

## Task 4 — MCP `instructions`, `gflow://docs` / `gflow://docs/{topic}`, and CLI footer
- [x] Implement `src/gflow_cli/mcp/instructions.py` and wire into `src/gflow_cli/mcp/server.py`.
- [x] Add `gflow://docs` index (< 16 KB) and `gflow://docs/{topic}` (64 KB cap + heading summary) in `src/gflow_cli/mcp/resources.py`.
- [x] Update `src/gflow_cli/cli_docs.py` table footer to point to `gflow docs overview`.

## Task 5 — Tests, parity, docs, website mirror, and full CI gates
- [x] Update `tests/test_problem_details_extensions.py`, `tests/mcp/test_no_spend.py`, `tests/mcp/test_cli_parity.py`, `tests/cli/test_error_handling.py`.
- [x] Update `docs/ERRORS.md`, `docs/MCP.md`, `docs/USAGE.md`, `CHANGELOG.md`, and run `scripts/ci/generate_website_docs.py`.
- [x] Run all 12 CI gates (`scripts/ci/*`, `ruff`, `pyright`, offline `pytest`) cleanly.
- [x] Commit with `git commit -s`, verify `check_commit_trailers.py`, push, and open PR against `develop`.

---

## Definition of done
- [x] All task steps checked off
- [x] `/gflow:check` green (all `scripts/ci/*` checks, `ruff`, `pyright`, targeted + related offline `pytest`)
- [x] `CHANGELOG.md` `[Unreleased]` section updated
- [x] Docs and `website/docs/` mirror synchronized
- [x] Clean git worktree with DCO sign-off and no AI trailers

## Decision log
| Date | Decision | Why | Rejected |
|---|---|---|---|
| 2026-12-01 | Surface-formatted `docs` string (`gflow docs <topic>` vs `gflow://docs/<topic>`) | Directly actionable on each surface without requiring the agent to know the URI scheme (`#1604` proposal) | Bare slug or dual object |
| 2026-12-01 | New `docs/OVERVIEW.md` backing both `gflow docs overview` and MCP `instructions` | Dedicated ~3k-token brief preserves prompt-cache headroom and avoids pulling GitHub URLs (`llms.txt`) or 7.5k-token plugin workflows (`SKILL.md`) | Reusing `llms.txt` or `SKILL.md` verbatim |
| 2026-12-01 | Extract `ERROR_TYPE_TO_TOPIC` to `error_docs.py` and `profile_error()` to `mcp/generation_params.py` | Keeps `errors.py` <= 2000 lines and `mcp/tools.py` <= 2691 lines per `check_size.py` | Adding mapping inline to `errors.py` |
