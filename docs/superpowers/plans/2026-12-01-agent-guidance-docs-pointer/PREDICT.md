# Predict: Agent Guidance — Session Overview, MCP Docs Resources, and Error `docs` Pointer (#1604)

## Verdict: GO
**Confidence:** 9/10

## Summary
All five personas align on a GO verdict. The change extends existing pure-Python seams (`docs_catalog`, `errors.py`, `json_output.py`, `mcp/resources.py`, `mcp/server.py`) with an additive `docs` member on RFC 9457 error envelopes, MCP initialization `instructions`, and `gflow://docs` / `gflow://docs/{topic}` resources without touching browser transports, auth cookies, or credit-spending paths.

## Persona findings

### Architect — GO (9/10)
- `src/gflow_cli/error_docs.py` lives cleanly as a pure leaf module (no Click, no transport, no DB, no I/O) imported by `errors.py`, `json_output.py`, `cli_media.py`, `_cli_helpers.py`, `worker/`, and `mcp/`.
- `src/gflow_cli/errors.py` is currently at exactly 2000 lines (`check_size.py` `LIMIT_FILE = 2000`, not in `size_baseline.json`), and `src/gflow_cli/mcp/tools.py` is at 2689 lines (baseline cap 2691). Keeping mapping data in `error_docs.py` and extracting shared MCP profile-error construction to `mcp/generation_params.py` respects all size ratchets.
- `src/gflow_cli/mcp/instructions.py` reads `docs/OVERVIEW.md` via `docs_catalog` (same wheel-safe source as `gflow docs`), maintaining a single source of truth.

### Security / reCAPTCHA — GO (9/10)
- Zero interaction with auth cookies, SAPISIDHASH, or reCAPTCHA minting.
- Path traversal on `gflow://docs/{topic}` is blocked by `docs_catalog.resolve()` dictionary lookup against enumerated `.md` pages (never joined to filesystem paths), and unknown-topic refusals bound echoed `topic` input to 100 chars (matching `known-issues/{slug}` anti-reflection guard).
- MCP `instructions` must honor the `--no-spend` truth rule (#495/#496): when `GFLOW_MCP_NO_SPEND` is active, `instructions` must never advertise removed credit-spending tools.

### Performance / Playwright — GO (10/10)
- Zero impact on Playwright page pools, `FlowApiClient`, or hot-path generation latency.
- `docs/OVERVIEW.md` is capped under ~3,500 tokens (~14 KB) for MCP `instructions` prompt-cache efficiency.
- `gflow://docs` index summarizes `live-verification-*` release logs into one line (< 16 KB total) and `gflow://docs/{topic}` enforces a 64 KB byte cap with heading summary so huge files (`usage` ~207 KB) cannot blow client context windows.

### CLI and MCP UX / Cross-platform — GO (9/10)
- Every `GFlowError`, CLI `--json` (`error_payload`, `preflight_payload`, `unexpected_payload`, non-interactive `cli_media`), worker (`_error_payload_for`, `CANCELLED_ERROR`, `_recovery_error`), and MCP error (`_gflow_error_dict`, `_masked_unexpected_dict`, `bad_param`, `auth_status_error`, `media_trash`, `task_payload`, `_resolve_and_validate_profile`) emits `docs` formatted for its surface (`gflow docs <topic>` vs `gflow://docs/<topic>`).
- `task_payload` normalizes persisted worker errors via `with_mcp_docs()` so queued failures also surface `gflow://docs/<topic>` over MCP.
- OpenAI HTTP compatibility facade (`mcp/openai_errors.py`) stays OpenAI-shaped (`error.type/code/message/param`).
- `https://gflow-cli.dev/errors/...` URIs were probed and do not resolve over HTTP; documented in `docs/ERRORS.md` alongside the new offline-guaranteed `docs` member.

### Devil's Advocate — GO (8/10)
- Real-corpus trap: `tests/cli/test_docs_catalog_real_docs.py::test_the_query_that_filed_this_issue_finds_the_rule_it_missed` requires `docs/MCP.md` in top 3 hits for `r2v duration`. Keep `r2v` and `duration` off the same heading line in `docs/OVERVIEW.md` so `_HEADING_BONUS` (+10) does not displace `MCP.md`.
- Template routing: `ResourceManager.get_resource()` checks concrete resources first (`gflow://docs`, `gflow://docs/mcp-guide`, `gflow://docs/known-issues`), then templates (`gflow://docs/known-issues/{slug}` before `gflow://docs/{topic}`), and `{topic}` matches single segments only — verified no collision.

## High-confidence risks (flagged by 2+ personas)
1. **Stale topic mappings or truncated error docs** — Mitigated by unit tests asserting every `GFlowError` subclass and every `docs/ERRORS.md` `type` URI resolves in `docs_catalog` and fits within the 64 KB MCP cap.
2. **Size-gate ratchet violations (`errors.py`, `mcp/tools.py`)** — Mitigated by isolating mapping in `error_docs.py` and extracting MCP profile error envelope builder.
3. **`--no-spend` instructions drift** — Mitigated by syncing `server._lowlevel_server.instructions` inside `_apply_no_spend_policy()` and testing both transitions.

## Conflicts resolved
- None — all five personas converge on GO with tests pinning every invariant offline.

## Recommended next step
**Predict GO.** Proceed to Phase 3 BDD/edge-case scenarios (`SCENARIO.md`) and Phase 4 implementation plan (`PLAN.md`).
