# Predict: Agent Guidance — Session Overview, MCP Docs Resources, and Error `docs` Pointer (#1604)

## Verdict: CAUTION (post-review update)
**Confidence:** 5.2/10 initially predicted by maintainer review (`ffroliva`) — raised after implementing the mitigations below.

## Summary
The additive surface (`docs/OVERVIEW.md`, `src/gflow_cli/error_docs.py`, `src/gflow_cli/mcp/instructions.py`, `gflow://docs`, `gflow://docs/{topic}`, and `error.docs`) works along safe seams, but initial implementation exposed blind spots caught in maintainer review that must be enforced structurally and gated in CI:

## Review Findings & Applied Mitigations
1. **Unbounded `docs_catalog` reads & import-time coupling**
   - *Finding*: Calling `docs_catalog.topics()` rescans and reads all ~100+ Markdown files on every invocation, and calling `build_mcp_instructions()` inside `GflowMCPServer(...)` initialization triggers disk/catalog reads at import time.
   - *Mitigation*: Process-wide directory-keyed cache in `docs_catalog.topics()` with `clear_cache()` reset in `tests/conftest.py`; defer populating `instructions` to `_apply_no_spend_policy()` (`_sync_instructions()`) at server boot.
2. **Permissive MCP doc exposure & missing resource-not-found semantics**
   - *Finding*: `gflow://docs` summarized `live-verification-*` release logs and `gflow://docs/{topic}` served unpublished docs and returned error strings as resource text instead of raising `ResourceNotFoundError`.
   - *Mitigation*: Gate both `gflow://docs` and `gflow://docs/{topic}` on explicit `MCP_DOC_SLUGS` (matching `website/docs/` published mirrors), raise `ResourceNotFoundError` on unknown/excluded topics, and make `_cap_doc()` close any unclosed triple-backtick code fences within the 64 KB UTF-8 ceiling.
3. **Fail-open MCP `docs` pointer & drift in hand-maintained lists**
   - *Finding*: Relying on every MCP error builder remembering `mcp_docs_pointer` leaves future failure producers able to emit missing or CLI-formatted `docs` strings; `_NO_SPEND_INSTRUCTIONS` dropped `gflow_upscale_image` and used `gflow_instructions_*` wildcard; exit-code table and tool names in `docs/OVERVIEW.md` had no automated drift gate.
   - *Mitigation*: Enforce `docs` (`gflow://docs/<topic>`) fail-closed inside `GflowMCPServer.call_tool()` on both `structured_content` and `TextContent`; drop dead `with_cli_docs`; remap weak error targets away from unpublished `reference-strategies` (`media-library`, `capabilities`, `configuration`, `debugging`); add CI tests verifying `MCP_DOC_SLUGS == website/docs`, `_NO_SPEND_INSTRUCTIONS == registered no-spend tools`, `OVERVIEW.md` tool names vs MCP registry, and `OVERVIEW.md` exit-code table vs `EXIT_CODE_MAP`.
4. **Spend consent & stale docs wording**
   - *Finding*: Brief did not state user-confirmation requirement before paid spend / raising `max_credits`; `AGENTS.md`, `cli_docs.py`, `docs/INDEX.md`, `website/mkdocs.yml`, and `docs/OVERVIEW.md` ("migrated") needed alignment.
   - *Mitigation*: Explicit consent rule added to `_MCP_PREFACE` and `docs/OVERVIEW.md` exit 45 row; replaced "migrated" phrasing; mirrored `OVERVIEW.md` into `website/docs/` and `docs/INDEX.md`.
