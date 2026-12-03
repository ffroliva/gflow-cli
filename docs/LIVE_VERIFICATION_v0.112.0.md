# Live verification — v0.112.0

Evidence for v0.112.0. Rows from the 2026-12-02 issue wave were gathered on each pull-request head
before merge; the release rows below were run on the release tree (`chore/release-v0.112.0` cut
from `develop` at `9ef5083a`, version 0.112.0) on 2026-12-02.

## Environment

| | |
|---|---|
| Profiles | One profile served `flow.google.com` with a funded balance (44 Veo credits at the start of the release rows) |
| Entrypoint | CLI (`.venv` of the tree under test, never the installed release), the MCP tool in process, and the e2e suite |
| OS | Windows 11 (NTFS), system Google Chrome (`channel=chrome`) |
| Tree | Wave rows: each change on its pull-request head before merge. Release rows: the release tree at `9ef5083a` (0.112.0) |
| Veo credits spent | Wave rows: 6 credits (the billed `gflow_movie_run` run on its pull-request head). Release rows: 9 credits (44 → 35): one text-to-video clip at 3 and two 3 s Omni 1.2 scenes at 3 each |

## Summary

| Change | Surface | Verified live? | Cost |
|---|---|---|---|
| Billed scene without a local clip fetched on re-run (#1717, PR #1718) | `tests/e2e/test_movie_refetch_e2e.py`: a finished run with one clip deleted, then re-run | ✅ the clip was downloaded by media id; submits = 0 | $0 |
| `gflow_movie_run` over MCP (#1459, PR #1724) | `tests/e2e/test_movie_run_mcp_e2e.py` on the final pull-request head `69df2ec9` | ✅ 3 passed (25.79 s): two billed scenes with no local file fetched and nothing generated, blocking and queued; two refusals cost nothing | $0 |
| `gflow_movie_run`, billed (#1459, PR #1724) | `tests/e2e/test_movie_run_mcp_video_e2e.py` on `34655874` | ✅ 1 passed (122.12 s): both scenes `ok` with MP4s on disk; the same call with the same `run_id` submitted nothing | 6 credits |
| Chrome's translate offer kept closed (#1695, PR #1707) | `tests/e2e/test_translate_bubble_e2e.py` on the pull-request head | ✅ 2 passed (34.6 s), the fix and an ablation control; the real profile kept its preferences and session | $0 |
| `GFLOW_MCP_NO_SPEND` read from `.env` (#1700, PR #1712) | server start-up configuration | Not a Flow surface; covered offline | — |
| Remediation for exits 14, 18 and 39 (#1702, PR #1713); error-doc pointers (#1686, PR #1694) | error text and documentation | Not a Flow surface | — |
| Accepted video ids kept on an unexpected collection error (#1698) | billed live check | Not verified; see below | — |
| Documentation sections over MCP (#1685, PR #1697) | MCP resources `gflow://docs/{topic}/{section}` | Not a Flow surface; covered offline | — |
| No-spend refusal of 4K image upscale (#1688, PR #1693) | refused before any profile lookup or browser | Not a Flow surface; covered offline | — |
| `gflow_cli.errors` split (#1715, PR #1725); daemon start-up test budget (#1711, PR #1723); sponsorship and `llms.txt` docs (#1719, #1691) | internal and documentation | Not a Flow surface | — |

### Release tree (`9ef5083a`, 0.112.0, 2026-12-02)

| Change | Surface | Verified live? | Cost |
|---|---|---|---|
| Plain text-to-image (release gate) | `gflow image t2i "<prompt>" --profile <funded profile> --json` | ✅ exit 0, `route: direct`, `visibility: headless`, `retried: false`; one JPEG, 768 x 1376 | $0 |
| Plain text-to-video at cap 0 (`live-verify` step 0) | `gflow video t2v "<prompt>" --max-credits 0 --json` | ✅ exit 45 before any send: Flow quoted 3 credits, `charged: no`, `next_action: fix_input` | $0 |
| Plain text-to-video | the same prompt with `--max-credits 4` | ✅ exit 0, `quoted_credits: 3`, an MP4 of 1.33 MB; `route: ui`, `visibility: headed`, as documented for a credit-capped text-to-video without an explicit model key | 3 credits |
| Billed scene fetched on re-run (#1717) and `gflow_movie_run` at $0 (#1459) | `tests/e2e/test_movie_refetch_e2e.py`, `tests/e2e/test_movie_run_mcp_e2e.py` (`-m e2e_data`) | ✅ 4 passed (44.10 s): the deleted clip fetched with no submit; two billed scenes fetched over MCP, blocking and queued; two refusals cost nothing | $0 |
| `gflow_movie_run`, billed (#1459) | `tests/e2e/test_movie_run_mcp_video_e2e.py` (`-m e2e_video`, `GFLOW_CLI_E2E_RUN_VIDEO=1`, cap 8) | ✅ 1 passed (134.59 s): two 3 s Omni 1.2 scenes `ok`; the second call with the same `run_id` submitted nothing; balance 41 → 35 | 6 credits |

## Not verified live, with the reason

- The billed check of #1698 (accepted video ids kept when result collection fails unexpectedly),
  tracked in #1701: blocked. The account it must run on is in a Flow unusual-activity cooldown
  until 2026-12-03 15:31Z; the change is covered offline and the check runs after that time.
- The scene-failure paths changed late in #1459 (a submit Flow never answers, a refused
  regeneration, a render Flow accepts and then fails): these need Flow to time out, refuse or fail
  a render on demand, which cannot be triggered against a live account. Each is covered by a
  regression test that fails with its fix removed; the billed run above exercises the success
  and resume path on the same tree.
- macOS, Linux and accounts served labs.google: blocked on hardware and on an account we do not
  control.

## Pre-tag gates

- `/gflow:check` on the release tree: hygiene, size, website mirror and PII, council memory,
  plugin skills, commit trailers, `ruff check`, `ruff format --check` and `pyright src` (0 errors)
  pass; doc links and release artifacts pass once this ledger exists. The offline suite: 10277
  passed, 29 skipped, coverage 94 %; the 5 failures (incident bundle and diagnostics tests that
  contend under parallel workers) pass when run alone (9 passed).
- `/gflow:doc-review`: council completeness YELLOW, cross-reference YELLOW, drift YELLOW, no RED.
  Fixed in the release-prep commit: the no-spend tool list in `docs/CONFIGURATION.md` (it named
  five tools; `gflow_movie_run` is the sixth), the exit-80 row in the `docs/USAGE.md` exit-code
  table, the `gflow_movie_run` refusal and resume wording in `docs/MOVIE.md` and `docs/MCP.md`, the
  exit-39 meaning after #1702, the movie tool in `docs/OVERVIEW.md`, the v0.112.0 labels in
  `README.zh-CN.md`, and issue references in the CHANGELOG and status page. Deferred: four
  pre-existing broken `#fragment` anchors the link checker does not test, an unused constant in
  `mcp/movie_tools.py`, the `--browser-visibility` synopsis in `docs/USAGE.md`, and a `movie run`
  line in the `gflow-cli` skill.
