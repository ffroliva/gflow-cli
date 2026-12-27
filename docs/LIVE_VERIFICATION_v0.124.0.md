# Live verification — v0.124.0

Evidence for v0.124.0. The release tree is `chore/release-v0.124.0`, cut from `develop` at `2013846a4`. Rows marked
*release tree* ran from that tree. The other rows ran on the branch of the change named, before it was merged.

## Environment

| | |
|---|---|
| Profile | A test account served `flow.google.com` |
| OS | Windows 11 (NTFS), system Google Chrome |
| Dates | 2026-12-26 to 2026-12-27 |

## Release-tree runs

| Run | Result |
|---|---|
| Plain `gflow video t2v "<prompt>" --model veo-lite --aspect 16:9 --max-credits 10 --out-file <file> --json` | ✅ exit 0 in 95 s: one 1280x720 H.264/AAC clip of 8 s written to `--out-file`. The balance went from 710 to 700 credits. |
| Plain `gflow image t2i "<prompt>" --json`, zero credits | ✅ exit 0 in 32 s over direct HTTP with a headless browser, one JPEG saved |
| `gflow credits user --json` | ✅ exit 0 in 3 to 5 s |
| `tests/e2e/test_mcp_wait_false_bdd.py`, zero credits | ✅ 3 passed in 67 s: a `wait=false` image job started over stdio, `tasks/get` reported it completed with an image file that exists on disk, and closing the client during a job left no browser running |

## Changes

| Change | Evidence |
|---|---|
| ElevenLabs in `gflow voice tts` and `gflow_voice_tts` (#2103) | ✅ `tests/e2e/test_elevenlabs_tts_e2e.py` with a real key: the installed CLI and the MCP tool each saved an audio file and reported its cost. |
| Paid narration is not billed twice for one file (#2103) | Unit tests only. |
| Running out of ElevenLabs credits exits 37 (#2103) | Unit tests only. **Not measured:** a real account without credits. |
| MCP background jobs are tasks for clients that declare the extension (#1105) | ✅ the release-tree run above for a job read with `tasks/get`; the `resultType: "task"` reply and the `-32021` refusal over real stdio (`tests/e2e/test_mcp_tasks_extension_e2e.py`). **Not measured:** a third-party client that declares the extension. |
| Signed links and tokens removed from more diagnostic text | ✅ a real Chromium page whose HTML holds made-up values (`tests/e2e/test_page_error_text_e2e.py`); the error functions of Patchright called directly. **Not measured:** a Patchright browser session, and a real Flow page that holds a secret when a click fails. |
| A reCAPTCHA refusal on the agent-centric composer exits 10 (#2226) | **Not live-verified** with the released code. A user saw exit 10 on one real refusal with an earlier build. A hermetic browser test replays the stream. |
| Website accessibility checks and previews for shared links | ✅ automated checks in the site's build. No Flow surface. |
