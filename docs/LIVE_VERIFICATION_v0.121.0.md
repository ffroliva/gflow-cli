# Live verification — v0.121.0

Evidence for v0.121.0, a fix release. The release tree is `chore/release-v0.121.0`, cut from `develop` at
`81985ea0c`; the only source change on it is `__version__`. Rows marked *release tree* ran from that tree's
`.venv` (`gflow --version` reads 0.121.0). Rows marked *`81985ea0c`* ran on the `develop` head before the version
bump.

## Environment

| | |
|---|---|
| Profile | A test account served `flow.google.com`; the nightly canary uses a second test account |
| OS | Windows 11 (NTFS), system Google Chrome |
| Dates | 2026-12-19 and 2026-12-20 |

## Release-tree runs

| Run | Result |
|---|---|
| Plain `gflow video t2v "<prompt>" --model veo-lite --aspect 16:9`, nothing injected | ✅ exit 0, `succeeded: true`, `route: ui`, `visibility: headed`, `retried: false`; MP4, 1280x720, 8.0 s, 2,028,256 bytes, a frame opened and matching the prompt |
| `tests/e2e/test_video_extend_migrated_e2e.py`, zero-credit cap cases | ✅ 3 passed: exit 45 before submit; square and 1200x630 local `--ref` images upload and are picked; nothing is submitted |
| `gflow video extend <clip> --ref <1200x630 png> --max-credits 20` | ✅ exit 0, `segments_completed: 1`, clip grows from 8 s to 12.03 s at 1280x720; quoted 12 credits, balance 864 → 852 |
| `tests/e2e/test_upscale_json_cli_e2e.py`, `--json` cases | ✅ 2 passed (2K image, 1080p video) |
| `tests/e2e/test_upscale_browserless_e2e.py`, stale-catalog cases | ✅ 3 passed |
| `gflow image t2i "<prompt>" --out-file <existing .jpg>` | ✅ exit 0: the file is replaced by the new JPEG and no temporary file is left |
| `gflow character create --face-prompt "<prompt>"` | ✅ exit 0; `gflow data media <image id>` shows the project |
| `gflow media trash <character image id>` without `--project` | ✅ exit 0, project taken from the catalog |
| `gflow media restore <character image id>`, with and without `--project` | ❌ refused by Flow (`pGCYOe`, code 3); see `KNOWN_ISSUES.md`. The restore code is unchanged since v0.120.0 |
| `gflow media trash` and `restore` of an ordinary image (control) | ✅ both exit 0 |

## Changes

| Change | Evidence |
|---|---|
| Concurrent first-run database creation (#2010) | No Flow surface. Offline suite. |
| `data download` keeps earlier versions (#2060) | ✅ `tests/e2e/test_data_download_e2e.py` (see *Download, auth and `out_file`* below) |
| Queued `out_file` confinement and typed video-edit errors (#2066) | ✅ queued image `out_file` over MCP, live. **Not run live:** a queued extend with `out_file` and the failures after a generation (billed; unit tests), and the typed video-edit browser errors (unit tests). |
| E2E collection without the `pptx` extra (#559) | ✅ the 2026-12-20 canary collected and ran the suite on `81985ea0c` |
| `auth open` refused outside a terminal; advice order (#2005) | ✅ `tests/e2e/test_auth_open_e2e.py`; the advice change is message text |
| Agent-composer error row ends the wait (#2168) | ✅ text-to-image over the UI route on `81985ea0c` (the success path). **Not live-verified:** the error row cannot be provoked. |
| Gemini atomic writes and metadata (#2074) | **Not live-verified.** The available API key is on the free tier, which allows no image generation (HTTP 429, limit 0, `charged: no`). The refused run left the existing output file unchanged. The shared local write in `storage.py` is verified on Windows for new files and for replacing an existing one (above); Linux and macOS behaviour has unit tests only. The `gflow models show nano-pro` label `retires on (Flow)` is verified. |
| `video extend --ref` waits for the upload (#1581) | ✅ zero-credit cases and one billed extend above. **Not verified:** an uploaded local clip, for which Flow shows Extend disabled on this account. |
| Character image slot with no local file is recorded (#2111) | ✅ `character create --face-prompt`, then `data media` and `media trash` without `--project` (above) |
| Uncaptioned in-project `image i2i` over direct HTTP (#2111) | ✅ `81985ea0c`: `test_i2i_direct_reference_shapes_bdd.py -k uncaptioned`, 3 passed (`nano2-lite` and `nano3` over the CLI, `nano3` over MCP). **Not measured:** `nano-pro`, which the account is refused (`PUBLIC_ERROR_MODEL_ACCESS_DENIED`). |

## Download, auth and `out_file`

*Release tree:* `tests/e2e/test_data_download_e2e.py`, `test_auth_open_e2e.py` and `test_out_file_mcp_e2e.py`,
zero credits: 10 passed, 1 skipped (the AppArmor case, which is Linux only). All six download cases ran, including
the one that needs a finished extended clip, and both `out_file` image cases over MCP.

## Nightly canary

The 2026-12-20 canary ran on `81985ea0c` with the second test account: 185 passed, 2 failed, 141 skipped. Both
failures are Flow refusing that account, with nothing charged:

- the 720p upscale of a clip was refused with `PUBLIC_ERROR_MODEL_ACCESS_DENIED`, and the download menu offers no
  720p option there (exit 22);
- a 1080p video upscale was refused twice with `PUBLIC_ERROR_UNUSUAL_ACTIVITY` (exit 10).

No added or removed source line since v0.120.0 names an upscale call, though `storage.py`, `data/store.py` and
`migrated_recover.py`, which upscale runs can reach, did change. The 1080p video case and the stale-catalog cases
pass on the release tree with the other account. The preceding canary run did not collect (#559), so the second
account has no recent result to compare with.

## Pre-tag gates

- Offline suite on the release tree: 15,642 passed, 36 skipped, 95% coverage. `ruff check`, `ruff format --check`
  and `pyright src` are clean, as are the repository gates under `scripts/ci/`.
- Documentation review: three auditors (completeness, cross-reference, drift from code). The drift auditor found two
  documents still denying the uncaptioned `image i2i` route this release adds; those and the other findings on stale
  version strings and missing behaviour notes are fixed in the release commit.

## Post-tag evidence

- Tag `v0.121.0` (SSH signed) pushed 2026-12-20; the release workflow run 50603373725 succeeded, including the
  MCP registry publish.
- GitHub Release published 2026-12-20T08:44:23Z with the wheel, the sdist and their attestations; PyPI serves
  `gflow-cli` 0.121.0.
