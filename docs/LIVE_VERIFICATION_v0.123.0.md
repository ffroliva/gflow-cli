# Live verification — v0.123.0

Evidence for v0.123.0. The release tree is `chore/release-v0.123.0`, cut from `develop` at `cbb74f11f` plus the security
fix of [GHSA-55jr-fh48-3x3f](https://github.com/ffroliva/gflow-cli/security/advisories/GHSA-55jr-fh48-3x3f). Rows marked
*release tree* ran from that tree. The other rows ran on the branch of the change named, before it was merged.

## Environment

| | |
|---|---|
| Profile | A test account served `flow.google.com`; the nightly canary uses a second test account |
| OS | Windows 11 (NTFS), system Google Chrome |
| Dates | 2026-12-23 to 2026-12-25 |

## Release-tree runs

| Run | Result |
|---|---|
| Plain `gflow video t2v "<prompt>" --model veo-lite --aspect 16:9 --out-file <file> --json`, nothing injected | ✅ exit 0 in 82 s: one 1280x720 H.264/AAC clip of 8 s written to `--out-file` (headed browser). The balance went from 834 to 824 credits. |
| Plain `gflow image t2i "<prompt>" --project <id> --json`, zero credits | ✅ exit 0 in 23 s, one JPEG saved |
| `gflow credits user --json`, no browser | ✅ exit 0 in 3 s |
| `tests/e2e/test_worker_log_signed_link_e2e.py -k signed_clip_link`, zero credits: a queued clip whose download is cut off on Google's own host | ✅ 1 passed: the signed link is not in the worker's log |

## Changes

| Change | Evidence |
|---|---|
| Request headers and links kept out of the browser engine's errors | ✅ on Google's own video host, a clip download was cut off with the guard on and with it removed. With it removed, the engine's error quotes the signed link; with it on, it does not. Cookies and the Bearer token: measured with fake values against a local server, on Playwright and Patchright (`tests/api/transports/test_request_headers_real_engine.py`, and a wider set of failed requests in review). **Not measured:** a real request to Flow that carries cookies or the token and fails. |
| `gflow logs clean` and the doctor check `env.saved_logs` | ✅ the text the unguarded engine writes for a dropped request with fake values, in both log formats, is cleaned (`test_request_headers_real_engine.py`); the installed wheel finds and removes a value (`tests/e2e/test_logs_clean_e2e.py`). No Flow surface. **Not measured:** a log written by Claude Desktop itself. |
| A malformed ElevenLabs or Gemini speech key is not quoted in a traceback | Unit tests only. |
| A refused download link carries a reason; more image hosts accepted (#2279) | ✅ with gflow's own host list emptied, Flow's real image link is refused: exit 7, `reason: host-not-listed`, the host named, no link in the output. With the list in place the same command exits 0. **Not measured:** the address behind the refusals counted in the usage totals, which is not known. |
| An unexpected error names its class and a signature (#2279) | **Not live-verified.** Such an error cannot be provoked on Flow; unit tests and real CLI runs. |
| Queued-clip and character-image logs without the signed link (#2276) | ✅ `tests/e2e/test_worker_log_signed_link_e2e.py`: 2 passed |
| Refused and interrupted image downloads (#2275, #2271) | ✅ `tests/e2e/test_image_download_real_host_failure_e2e.py`: 4 passed on Google's hosts |
| Uncaptioned same-project images as `video i2v` frames (#2280) | ✅ `tests/e2e/test_migrated_i2v_uuid_frames_bdd.py` in two projects: the image is bound and nothing is uploaded |
| `image i2i` with `nano3` and 2 to 5 references (#2142) | ✅ `tests/e2e/test_nano3_multi_ref_e2e.py`: 1 passed, 3 references over the CLI and 5 over MCP. On a second account Flow refused the run as unusual activity (exit 10, nothing charged). **Not measured:** references from another project in this shape. |
| `media restore` for a character's image (#2201) | ✅ live on the branch of the change |
| A capped video edit reports `charged: no` (#2250) | ✅ `tests/e2e/test_video_edit_migrated_e2e.py -k zero_cap`: 4 passed, nothing submitted |
| Incomplete model-catalog reply (#2260) | ✅ `gflow models --refresh` still reads Flow's catalog. **Not measured:** an incomplete reply from Flow. |
| Download host checks: backslash, redirect off Google's hosts (#2277), untrusted host | Unit tests only. Flow has not been seen to send such a link or redirect. |
| `image batch --continue-on-error` after a failed download (#2278) | **Not live-verified.** gflow cannot drive `image batch` on `flow.google.com` yet. |
| Agent-only composer: paid clip named after a refused download (#2272), lost connection exits 6 (#2276) | **Not live-verified.** No test account is served that composer. |
| `gflow mcp run` with a dropped pipe; telemetry notice with stderr discarded | ✅ real processes on Windows. No Flow surface. |
| Latest prompt when two operations share a millisecond | Unit tests only. No Flow surface. |
