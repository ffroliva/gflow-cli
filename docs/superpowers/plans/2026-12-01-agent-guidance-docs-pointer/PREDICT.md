# Predict: Agent Guidance — Session Overview, MCP Docs Resources, and Error `docs` Pointer (#1604)

## Verdict: CAUTION

**Confidence:** 5.2/10 across five lenses. The change proceeds on the condition that the
mitigations below are applied and gated in CI.

## Summary

The additive surface (`docs/OVERVIEW.md`, `src/gflow_cli/error_docs.py`,
`src/gflow_cli/mcp/instructions.py`, `gflow://docs`, `gflow://docs/{topic}`, and `error.docs`)
works along safe seams. Four risks need structural enforcement rather than convention.

## Risks, Conditions, and Consequences

1. **Unbounded `docs_catalog` reads and import-time coupling**
   - *Risk*: `docs_catalog.topics()` rescans and reads every Markdown file on each call, and
     building the instructions inside `GflowMCPServer(...)` reads the catalog at import time.
   - *Condition*: a process-wide, directory-keyed cache in `docs_catalog.topics()` with
     `clear_cache()` reset in `tests/conftest.py`; `instructions` is populated at server boot
     by `_apply_no_spend_policy()` (`_sync_instructions()`).
   - *Consequence*: the instructions are built at boot rather than at import, and repeated
     `topics()` calls reuse the cached listing for the same directory.
2. **Permissive MCP doc exposure and missing not-found semantics**
   - *Risk*: `gflow://docs` could list `live-verification-*` release logs, and
     `gflow://docs/{topic}` could serve unpublished pages and return error strings as content.
   - *Condition*: both resources are gated on the explicit `MCP_DOC_SLUGS` allowlist (the
     pages published under `website/docs/`); unknown or excluded topics raise
     `ResourceNotFoundError`; `_cap_doc()` bounds a page and its footer to 64 KB UTF-8, closes
     an unclosed code fence, and names the sections that were cut.
   - *Consequence*: an agent reads only published pages, receives a protocol error for anything
     else, and learns which sections a truncated page omitted.
3. **Fail-open MCP `docs` pointer and drift in hand-maintained lists**
   - *Risk*: a future failure builder that forgets `mcp_docs_pointer` emits a missing or
     CLI-formatted `docs` value; the no-spend tool list and the `docs/OVERVIEW.md` tool names
     and exit-code table can drift from the code.
   - *Condition*: `GflowMCPServer.call_tool()` normalizes `docs` to `gflow://docs/<topic>` on
     failed envelopes, in both `structured_content` and the JSON `TextContent`; error targets
     point only at published topics; CI tests compare `MCP_DOC_SLUGS` with `website/docs/`,
     `_NO_SPEND_INSTRUCTIONS` with the registered no-spend tools, the `docs/OVERVIEW.md` tool
     names with the MCP registry, and the `docs/OVERVIEW.md` exit-code table with
     `EXIT_CODE_MAP` in both directions.
   - *Consequence*: every failed MCP call carries a readable pointer, and a drifted list fails
     CI instead of reaching an agent.
4. **Spend consent and stale wording**
   - *Risk*: the brief did not state that paid spend, or raising `max_credits`, needs the user's
     confirmation; several documents used outdated host wording.
   - *Condition*: an explicit consent rule in `_MCP_PREFACE` and in the `docs/OVERVIEW.md`
     exit 45 row; aligned wording in `AGENTS.md`, `cli_docs.py`, `docs/INDEX.md`,
     `website/mkdocs.yml`, and `docs/OVERVIEW.md`, which is mirrored into `website/docs/`.
   - *Consequence*: an agent is told to ask before spending, from the first message of the
     session.
