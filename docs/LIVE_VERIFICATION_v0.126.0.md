# Live verification — v0.126.0

Evidence for v0.126.0. The release tree is `chore/release-v0.126.0`, cut from `develop` at `eb8be4508`. Rows marked
*release tree* ran from that tree with the version set to 0.126.0. The other rows name the commit they ran on.

## Environment

| | |
|---|---|
| Profile | An account served `flow.google.com`, with Flow Music access |
| OS | Windows 11 (NTFS), system Google Chrome |
| Date | 2026-12-31 |

## Release runs

| Run | Tree | Result |
|---|---|---|
| Plain `gflow video t2v "<prompt>" --max-credits 10 --json` | release | ✅ exit 0 in 88 s: one 360x640 H.264/AAC clip of 4 s, in the settings Flow held for the account. The balance went from 663 to 659 credits, the quoted 4. The clip shows the prompted scene. |
| Plain `gflow image t2i "<prompt>" --json --out-file <file>`, zero credits | release | ✅ exit 0 in 51 s: one 768x1376 JPEG saved, balance unchanged |
| `gflow credits user --json` | release | ✅ the three balance reads around the runs above |
| `pytest -m e2e_telemetry`, from an installed wheel in isolated homes | release | ✅ 10 passed, 4 skipped (they upload to a real endpoint and need its credentials) |

## Changes

| Change | Evidence |
|---|---|
| Flow Music songs with Lyria 4 (#2376) | ✅ `tests/e2e/test_flow_music_audio_e2e.py` at `66c726734`, CLI and MCP: 2 passed, a 60 s cue delivered by each, 5 Flow Music credits each. The audio code in the release tree (merged as `c5f82c79f`) differs from that commit only in a docstring. |
| Length of long Lyria 4 songs (#2376) | ✅ measured on the branch merged as `c5f82c79f`, with `scripts/dev/spike_flow_music_lyria4.py` and the CLI: songs of 1 to 3 minutes came back up to about 3 % short, and none was longer than about 307 s. One 5:15 request returned 208 s, and 2 of 8 long songs failed without a charge. Of 37 delivered songs, 2 showed no debit minutes later, which gflow reports as an unknown cost. **Not measured:** other Flow Music accounts and plans. |
| Where exits 11 and 23 are raised, in the telemetry report (#2378) | ✅ *release tree*, isolated home: `gflow image generate --tool <malformed tool>` exited 11, and `gflow_list_tools` over real stdio returned the same error; `gflow telemetry show` then printed one fingerprint for each, with no error text and no path. **Not measured:** exit 23 from a real Flow page (offline tests only), and a report with the new keys uploaded to the real endpoint. |
| `test_direct_upscale_scales_e2e.py` skips a scale the account's menu disables (#559) | Test only. ✅ at `6a428b8ee` (merged as `eb8be4508`): 8 passed, 1 skipped on an account that is offered 1080p. **Not measured:** the new skip, which needs an account whose menu disables 1080p, so #559 stays open. |
| Announcements page on the website (#2379) | Documentation only. |
