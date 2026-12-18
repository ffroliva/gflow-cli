# Live verification — v0.120.0

Evidence for v0.120.0. Each change was verified on its own pull request head, as that pull request recorded; a
second set of runs was made on the release tree, `chore/release-v0.120.0` cut from `develop` at `a514b799c`
(package metadata reads 0.120.0 on that tree). Runs on the release tree used the e2e suite from that tree's
`.venv`, never the installed release. Dates are 2026-12-18 unless stated.

## Environment

| | |
|---|---|
| Profile | The test account, one profile served `flow.google.com` |
| Entrypoint | The e2e suite (`pytest -m e2e`) on the release tree; for the rows verified before the release tree existed, the CLI or e2e suite of the pull request head named in its row |
| OS | Windows 11 (NTFS), system Google Chrome |
| Tree | Release tree: `develop` at `a514b799c` plus the release prep |

## Summary

Evidence class: **Live** = run against real Flow or a real provider. **E2E** = the e2e suite, with real
Chromium or the installed wheel where the test says so. **Offline** = unit, BDD or hermetic tests only.
**Blocked** = a named external blocker stops a live run.

| Change | Surface | Verified live? | Cost |
|---|---|---|---|
| Openverse source for `audio generate` (#2144) | CLI and MCP, Openverse | Live, on the pull request head: two real searches returned a CC BY 3.0 clip of 2.0 s and a CC0 clip trimmed to a measured 3.0 s. Re-run on the release tree: see Release rows | 0 |
| Flow Music source for `audio generate`, `auth login --music` (#2139) | CLI and MCP, Flow Music | Partial: one song generated live on the merged code **before** the final fixes (5 credits); after them, only token refresh and login were run live. Failure paths are offline | 5 credits |
| `--resolution 1k/2k` for Nano Banana 3, MCP `resolution` (#2135) | CLI and MCP image commands, composer settings pane | Partial: `test_image_resolution_bdd.py` on a live profile passed (zero credits). **No billed 1k or 2k generation was run** (image quota reached when attempted) | 0 |
| Minimum size for the download-menu upscale route (#2151) | CLI and MCP `image upscale`, download-menu route | Live, on the pull request head: the 2K download-menu e2e and its MCP twin passed against flow.google.com. Re-run on the release tree: see Release rows | 0 |
| `video edit` and `--count` on the agent-centric composer (#2138) | Browser transport, `video edit` | Partial: the classic-composer arm was run live on an **earlier commit** (`fa4152022`, 16 credits); the agent-centric arm is **Blocked** (no account served that layout) | 16 credits |
| Projects can be created past the home walkthrough (#2134) | Project creation on flow.google.com | Live, on the pull request head: `test_home_walkthrough_new_project_bdd.py` passed against live Flow (leaves one empty project) | 0 |
| `gflow image pptx`, MCP `gflow_svg_to_pptx` (#2116) | CLI and MCP, local conversion | E2E: `test_image_pptx_e2e.py` (installed wheel) passed on the pull request head. Re-run on the release tree: see Release rows | 0 |
| `mcp setup` writes every detected client; Codex and Claude Code targets (#2163) | CLI, local client configs | E2E: the real `codex` and `claude` CLIs read back the written entry. Re-run on the release tree: see Release rows | 0 |
| Typed exit-11 error for a refused Chromium sandbox (#2117) | `auth login`, `auth open`, `auth renew`, generation | E2E: the three `auth open` e2e tests passed in CI under `xvfb-run` on a restricted runner | 0 |
| Browser transport clears the consent dialog on the New project path (#2121) | Browser transport | Offline and routed-browser e2e only (zero credits, no profile); no live profile run | 0 |
| `auth status` prints fields as they are (#2173) | CLI `auth status` | E2E on the release tree: see Release rows. No result was recorded on the pull request | 0 |
| `image upscale` marked as spending credits (#2174) | CLI metadata (`--help --json`), MCP parity | Offline only. Nothing reaches Flow | 0 |
| `video extend` and `chain` refuse a prompt off a terminal (#2178) | CLI | Offline only. The Windows `GetConsoleMode` branch ran for the `NUL` case; a real-console run was not made | 0 |
| Gemini image edge cases in `data download` (#2175) | CLI and MCP, local file handling | Offline only. The cloud branch ran against a fake backend; no real bucket | 0 |
| MCP path arguments refuse network paths (#2150) | MCP adapters | Offline only. Local argument validation | 0 |
| Do not click Create after a stray submit (#2152) | Browser transport | Hermetic e2e only. A stray submit cannot be provoked against live Flow | 0 |
| `character create` resume restores saved slot paths (#2122) | Data store, `character create` | Offline only. No e2e run (`e2e_character` is opt-in) | 0 |
| Collapsed rail toggle matched as a `mat-icon` (#2179), open the collapsed rail before the project title wait (#2154) | Browser transport, project rename | **Blocked:** no account available is served the collapsible rail. The contributor measured #2179 on one such account. Hermetic e2e passes | 0 |
| Wait for the add button between r2v uploads on the agent-centric layout (#2157), unlock the direct composer on that layout (#2123), name composer signals in the settings-trigger error (#2128) | Browser transport | **Blocked:** no account available is served the agent-centric layout. Hermetic e2e passes. #2123's credit cost is unmeasured | 0 |
| 8K scale for `image upscale` (#2129) | CLI and MCP `image upscale --scale 8k` | **Blocked:** 8K needs an Ultra account and none is available. Relies on one contributor measurement (2026-12-09, 0 credits) | 0 |
| MCP setup documentation per client (#2160) | Documentation | Not applicable | - |

## Release rows

Run on 2026-12-18 on the release tree, with the e2e suite and the CLI from its `.venv` and `GFLOW_CLI_E2E_PROFILE` set to the test account. The e2e rows spent no credits; the plain video row spent 8 (balance 48 before, 40 after). A first attempt of the first batch, started with the system `uv run`, failed in the wheel build (`uv build` could not move its temporary wheel into the tree) and its fixture error is not a product result; both batches were re-run with the tree's own interpreter and passed.

| Run | Result | Evidence |
|---|---|---|
| e2e: `test_mcp_setup_e2e.py`, `test_openverse_audio_e2e.py` (`GFLOW_CLI_E2E_RUN_AUDIO=1`), `test_image_pptx_e2e.py` | ✅ 5 passed, 42.3 s | 0 credits. The Openverse test searched the live provider; the pptx test ran the installed wheel |
| e2e: `test_credits_wire_bdd.py`, `test_image_resolution_bdd.py`, `test_migrated_upscale_e2e.py` (the 4K, 8K, 1080p, 720p and 270p-GIF cases excluded or skipped, as they need credits or an Ultra account) | ✅ 11 passed, 1 skipped (the 270p GIF export needs `GFLOW_CLI_E2E_RUN_VIDEO=1`), 2 deselected, 131 s | 0 credits. Includes the 2K download-menu upscale (#2151), the resolution pane (#2135) and the `auth status` scenario (#2173) |
| Plain `gflow video t2v "<prompt>" --aspect 16:9 --max-credits 16`, nothing injected, CLI from the tree's `.venv` (`gflow --version` reads 0.120.0) | ✅ exit 0, `succeeded: true`, `MEDIA_GENERATION_STATUS_SUCCESSFUL`, `route: ui`, `visibility: headed`, `retried: false`, `quoted_credits: 8`. A first invocation with an unsupported `--yes` flag was rejected as a usage error (exit 2) before any request; the balance stayed at 48 | 1 MP4 (`ftyp`), 640x360 h264 with AAC audio, 8.0 s, 2 590 966 bytes. Balance 48 before, 40 after: **8 credits** |

## Not verified, and why

- **A billed 1k or 2k image generation** (#2135): not run on any tree; blocker: the daily image quota was reached when it was attempted.
- **The agent-centric composer and the collapsible rail** (#2123, #2128, #2138, #2154, #2157, #2179): no account
  available is served those layouts. #2145 stays open for this reason.
- **8K upscale** (#2129): no Ultra account.
- **macOS:** blocker: no macOS hardware is available to the maintainers for these changes; the `ProfileLease (macos-latest)` job runs on
  `develop` pushes only.
- **Paid runs on earlier heads:** #2139 (5 credits) and #2138 (16 credits) were run before their final commits.
  They were not repeated on the release tree.

## Pre-tag gates

Recorded on the release branch.

- Local gates (repository hygiene, size, doc links, website docs PII and mirror, council memory, plugin
  skills mirror, commit trailers, `ruff check`, `ruff format --check`, `pyright src`): PASS.
- Offline suite on the release tree (`pytest -n 3`, `-m "not live and not e2e and not smoke"`): 15,557 passed,
  1 failed, 51 skipped; coverage 95%. The failure,
  `test_without_a_listing_reader_an_all_asb_clip_still_times_out_1354` (a real-browser driver test), passed
  when its file was re-run alone (100 passed in 98 s); the failed run was under heavy machine load.
- `/gflow:doc-review`: mechanical sections 1-7 pass after fixes. Council verdict: YELLOW across all 3 auditors, no
  finding that blocks the tag once the fixes below are applied. Fixed in the release prep: the website
  mirror and the four translated READMEs (version stamps), the audio sources, 8K and `--resolution` in
  `AGENTS.md`, `llms.txt`, `docs/INDEX.md` and `README.md`, and the `docs/PROJECT_STATUS.md` wording that
  presented the agent-centric composer and collapsible rail changes as reproduced. Deferred to the
  backlog: user documentation of the MCP network-path policy (#2118, #2150), an audio-sources section in
  `docs/ARCHITECTURE.md`, merging the three overlapping network-path entries and the two collapsed-rail
  entries in `CHANGELOG.md`, and an issue-to-pull-request map in this ledger. Council reports are local-only.

## Post-tag evidence

Recorded after the tag is pushed.
