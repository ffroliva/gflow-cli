# Scenario: Agent Guidance — Session Overview, MCP Docs Resources, and Error `docs` Pointer (#1604)

## Coverage map
Active dimensions: **D6** (worker error persistence), **D7** (RFC 9457 error envelopes & `docs` field propagation), **D8** (cross-platform encoding/paths), **D11** (input validation & traversal refusal), **D12** (error & docs contract), **D13** (MCP surface parity, resources, initialization `instructions`, `--no-spend` truth rule).

Skipped dimensions (N/A — no browser, Flow HTTP wire, auth cookie, or page pool changes): **D1**, **D2**, **D3**, **D4**, **D5**, **D9**, **D10**.

## Scenario table

| # | Dimension | Scenario | Severity | Expected behaviour | Test category |
|---|---|---|---|---|---|
| 1 | D7 Error envelopes | A `GFlowError` subclass or `docs/ERRORS.md` `type` URI is added without an entry in `ERROR_TYPE_TO_TOPIC`, or points to a deleted/renamed doc slug | Critical | Unit test fails offline; every mapped slug resolves via `docs_catalog.resolve()` | Unit (`tests/test_error_docs.py`) |
| 2 | D7 Error envelopes | An error maps to an oversized doc (`> 64 KB`, e.g., `usage`) and gets truncated when read by MCP | High | Unit test fails offline if any mapped error target exceeds 64 KB UTF-8 | Unit (`tests/test_error_docs.py`) |
| 3 | D13 MCP parity | Queued worker fails with a `GFlowError` (persisting `docs: "gflow docs <topic>"`), then `task_payload()` returns it to an MCP client | High | `task_payload()` rewrites `error["docs"]` to `"gflow://docs/<topic>"` without mutating DB contract | Unit/Integration (`tests/test_problem_details_extensions.py`) |
| 4 | D13 MCP parity | Hand-built MCP/CLI/worker envelopes (`bad-parameter`, `no-profile`, `no-default-profile`, `confirmation-required`, `auth_status_error`, `unknown`, `cancelled`, `daemon-recovery`, `indeterminate-outcome`) emit RFC 9457 without `docs` | High | Every surface carries `docs` (`gflow docs <topic>` on CLI/worker, `gflow://docs/<topic>` on MCP) | Unit (`tests/test_problem_details_extensions.py`) |
| 5 | D13 MCP truth rule | Server starts with `--no-spend` / `GFLOW_MCP_NO_SPEND=1`; initialization `instructions` still tell client to call `gflow_generate_video` | Critical | `_apply_no_spend_policy()` updates `server._lowlevel_server.instructions` to no-spend brief omitting removed spend tools, and restores normal brief when disabled | Unit (`tests/mcp/test_docs_resources.py`, `tests/mcp/test_no_spend.py`) |
| 6 | D11 Security / input | Client requests `gflow://docs/../../../../etc/passwd` or a 500-char unknown slug | Critical | Refusal returned without filesystem read; reflected input capped at 100 chars | Unit (`tests/mcp/test_docs_resources.py`) |
| 7 | D13 MCP resources | Client reads `gflow://docs/usage` (207 KB) or `gflow://docs` index (182+ pages including 100+ live-verification logs) | High | `gflow://docs` stays `< 16 KB` summarizing `live-verification-*`; `gflow://docs/usage` caps at `~64 KB` and lists `## ` headings + search hint | Unit (`tests/mcp/test_docs_resources.py`) |
| 8 | D13 Resource routing | `gflow://docs/{topic}` template accidentally shadows `gflow://docs/mcp-guide`, `gflow://docs/known-issues`, or `gflow://docs/known-issues/{slug}` | Critical | `get_resource()` routes concrete resources and `known-issues/{slug}` cleanly without collision | Integration (`tests/mcp/test_docs_resources.py`) |
| 9 | D12 Corpus search | Adding `docs/OVERVIEW.md` pushes `docs/MCP.md` out of top 3 results for `docs_catalog.search("r2v duration")` | High | Existing real-corpus test passes; `docs/OVERVIEW.md` stays in budget and avoids heading collision | Unit (`tests/cli/test_docs_catalog_real_docs.py`) |
| 10 | D8 Encoding / Wheel | Wheel install (`test_docs_ships_in_wheel.py`) reads `OVERVIEW.md` via `docs_catalog` without repo checkout | High | `docs_catalog.resolve("overview")` works in wheel and console prints `Docs: gflow docs <topic>` safely | Integration (`tests/integration/test_docs_ships_in_wheel.py`, `tests/cli/test_error_handling.py`) |

## Must-cover before merge (Critical + High)
All scenarios 1–10 above are offline-testable and must be green before commit.

## Deferred (Medium + Low)
- Publishing live HTML/Markdown endpoints at `https://gflow-cli.dev/errors/<slug>` (external DNS/hosting; documented as non-resolving in `docs/ERRORS.md`).

## Suggested BDD scenarios
None required under `@e2e` because no browser or Flow service surface is modified; all invariants run in our own Python code and `tests/test_error_docs.py` / `tests/mcp/test_docs_resources.py` / `tests/test_problem_details_extensions.py` cover them offline.

## Known-issues cross-reference
- Resolves the documentation-reachability gap highlighted in #1604 (building on #861 `gflow docs` and #495/#501 MCP resource bounds & truth rules).
