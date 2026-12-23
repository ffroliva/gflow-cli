# Live verification — v0.122.0

Evidence for v0.122.0. The release tree is `chore/release-v0.122.0`, cut from `develop` at `768819542`; the only
source change on it is `__version__`. Rows marked *release tree* ran from that tree. The other rows ran on the
branch of the change named, before it was merged.

## Environment

| | |
|---|---|
| Profile | A test account served `flow.google.com`; the nightly canary uses a second test account |
| OS | Windows 11 (NTFS), system Google Chrome |
| Dates | 2026-12-22 and 2026-12-23 |

## Release-tree runs

| Run | Result |
|---|---|
| Plain `gflow video t2v "<prompt>" --model veo-lite --aspect 16:9 --out-file <file> --json`, nothing injected | ✅ exit 0 in 94 s: one 1280x720 H.264/AAC clip of 8 s written to `--out-file` (headed browser). The run does not report a price. |
| `tests/e2e/test_retired_model_e2e.py`, zero credits | ✅ 10 passed in 23.57 s |

## Changes

| Change | Evidence |
|---|---|
| Retired models are refused (#2068) | ✅ Flow's catalog, read 2026-12-22T23:00:38Z on one account, lists none of `omni-flash`, `veo-fast`, `veo-quality`, `nano-pro` and `image4`. `test_retired_model_e2e.py`: 10 passed, all five models over the CLI and MCP; `character create --model nanopro`: 1 passed, exit 11 and no character left in the project. **Not measured:** what Flow answers to a submitted request that names one. |
| `gflow reconcile` (#1199) | ✅ the live e2e settles a job stopped after its submit: 1 passed. **Not measured:** a job Flow reports as failed or still running. |
| `gflow serve` confines local input files | ✅ on a running `gflow serve` over loopback, a file outside the allowed directories gets the same 400 whether it exists or not, and a file in the output directory is accepted. The same holds for a file named by the prompt of the `reverse-engineer` tool. **Not measured:** a complete generation from a prompt that names a file. |
| Prompt history and `gflow_show_media` (#2237) | ✅ read from a copy of a real catalog, and from a live text-to-image run with two prompt tools. Flow refused that image (`PUBLIC_ERROR_UNUSUAL_ACTIVITY`), so the history of a newly delivered image is **not measured**. |
| `--env-file`, `GFLOW_CLI_ENV_FILE` and trailing global options (#2084) | ✅ real CLI runs. No Flow surface. |
| `gflow request-key` | ✅ real CLI runs. No Flow surface. |
| Paid clip kept when it cannot be moved; ambiguous price refused (#2066) | ✅ `video edit --max-credits 0`: the price (24 credits) is read, exit 45, nothing submitted. **Not measured:** a full disk; the failed move is covered by unit tests. |
| Image upscale opens the image's editor first | ✅ the download menu without the project grid: 1 passed; a 2K upscale through the editor: 1 passed. **Not measured:** an image the grid does not list. |
| Gemini images are decoded before success (#2074) | **Not live-verified.** The available API key is on the free tier, which allows no image generation. |
| `PUBLIC_ERROR_IMAGE_OUTPUT_IP_FILTER` (#2215, #2232) | **Not live-verified.** The refusal cannot be provoked; unit tests only. |
| `gflow update` on a Windows `uv tool` install in use (#2208) | ✅ a real `uv tool` install: exit 11 while another process runs it, and the update succeeds afterwards |
| `reverse-engineer` analyses the right video | ✅ two links and two files through the real frame extractor. **Not measured:** a YouTube link. |
| Store build of Claude Desktop (#2222); clients that send the 2026-07-28 envelope after `initialize` (#2218) | **Not live-verified** with Claude Desktop; unit and protocol tests only |

## Pre-tag gates

- Offline suite on the release tree: 16,245 passed, 62 skipped, 95 % coverage; one contract test failed on an edit to an
  error hint, which was removed, and passes without it. `ruff check`, `ruff format --check` and `pyright src` are clean,
  as are the repository gates under `scripts/ci/`.
- Documentation review by three independent auditors: one YELLOW, one YELLOW, one RED. Every blocking and important
  finding was fixed on the release branch, and the RED auditor re-checked the result as GREEN.
- Two reviews of every change since v0.121.0. Their findings are fixed in this release, except one: a catalog
  reply without one of the models gflow maps is discarded whole, so `gflow models` shows its built-in dates.
