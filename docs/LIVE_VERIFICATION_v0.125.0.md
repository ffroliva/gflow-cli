# Live verification — v0.125.0

Evidence for v0.125.0. The release tree is `chore/release-v0.125.0`, cut from `develop` at `d185628e6`. Rows marked
*release tree* ran from that tree. Rows marked *source tree* ran at `d078f7309` (the branch squash-merged as `d185628e6`), whose `src/` differs from the release
tree only in the version number. The other rows name where they ran.

## Environment

| | |
|---|---|
| Profile | A test account served `flow.google.com` |
| OS | Windows 11 (NTFS), system Google Chrome. The installers also ran on GitHub's Windows, Linux and macOS runners |
| Date | 2026-12-30 |

## Release runs

| Run | Tree | Result |
|---|---|---|
| Plain `gflow video t2v "<prompt>" --max-credits 10 --json` | source | ✅ exit 0 in 89 s: one 1280x720 H.264/AAC clip of 8 s. The balance went from 710 to 700 credits. |
| Plain `gflow image t2i "<prompt>" --json --out-file <file>`, zero credits | release | ✅ exit 0 in 44 s: one 768x1376 JPEG saved |
| `gflow voice tts "<text>" --timings` with Edge | release | ✅ exit 0: an MP3 and a `words/1` file with a start and an end for each word |
| `gflow credits user --json` | source | ✅ exit 0 in 5 s, before and after the video |
| `tests/e2e/test_mcp_wait_false_bdd.py`, zero credits | source | ✅ 3 passed |

## Changes

| Change | Evidence |
|---|---|
| `idempotency_key` on the MCP generation tools (#2238) | ✅ *source tree*: `test_mcp_image_auto_goes_direct_headless` sent the same `gflow_generate_image` request twice with one key; the second reply was the recorded outcome with `idempotent_replay: true`. **Not measured:** `gflow_generate_video`, `gflow_extend_video` and `gflow_edit_video` against Flow (offline tests with real processes). |
| Collections, `--collection`, local folders, an image inside a collection as an `image i2i` reference | ✅ *source tree*: `tests/e2e/test_collections_e2e.py`, 4 passed in two runs. |
| `nano3` over direct HTTP at the five aspect ratios | ✅ *source tree*: `tests/e2e/test_nano3_direct_reference_shapes_bdd.py`, 6 passed, CLI and MCP, with 0, 1 and 2 references at 16:9, 4:3 and 1:1 among them. The twelve new combinations were measured by the contributor. |
| `media trash` and `media restore` on uploaded images | ✅ *source tree*: `tests/e2e/test_media_trash_e2e.py`, 7 passed, among them an uploaded image, a generated image and a character's image. 4 skipped: they need a media id set by hand. |
| Guided installers and `gflow setup` | ✅ installer run 52687086007 at `5f7eecd0c` passed on Windows, Linux and macOS; *source tree*: `tests/e2e/test_setup_e2e.py`, 1 passed and 1 skipped (Chrome sign-in opt-in), and `test_mcp_setup_e2e.py`, 2 passed. |
| `gflow video seam` (#2171) and outer shadows in `image pptx` (#2120) | ✅ *source tree*: `test_video_seam_e2e.py`, 2 passed, and `test_image_pptx_e2e.py`, 1 passed, CLI and MCP. No Flow surface. |
| MCP `tasks/update` refusal (#1105) | ✅ *source tree*: `test_mcp_tasks_extension_e2e.py`, 2 passed over real stdio. |
| `--duration` and output count on right-to-left pages (#2333) | ✅ the settings only, on the branch of #2350 (`2ea104466`, 2026-12-29): the duration control was set and read back on real Flow pages in English, Arabic and Persian. **Not measured:** a finished video from a right-to-left page, and a page that shows Arabic-Indic digits, so #2333 stays open. |
| `video i2v` message for a frame inside a collection | ✅ on the branch of #2339 (`2427feacd`, 2026-12-29), CLI with real Flow: exit 32 and the new message; after the command it prints, Flow accepted the frame. **Not measured:** the MCP tool, and an end frame. |
| `auth renew` output (#601) and collection profile errors | ✅ from an installed wheel in isolated directories (#2358, #2359, #2362). They fail before any browser or Flow request. |
| `install.ps1` with an older gflow installed | ✅ on the branch of #2372: Windows PowerShell 5.1 with a real 0.124.0 names the upgrade command. **Not measured:** answering the upgrade question in a console. |
| Browser launch choice for `image i2i --count` above 1; ambiguous characters and longest mention match; exit 23 on ambiguous controls; `paid_plan_required` hint | Offline tests only. |
| Logs scrubbed as a last step; replaced input files refused; rate limit on every spending tool; `gflow serve` warning | Offline tests only. |
| `gflow voice tts --timings` (#2102) | ✅ Edge in the release-tree run above; ElevenLabs on the branch of #2343 with a real key: audio and word timings saved, 4 ElevenLabs credits. |
| Tag signature check in the release workflow | `scripts/ci/verify_release_tag.py`, run on the tag before it is pushed and again by the workflow. |
| Flow Music documentation (#1539) | Documentation only. |
