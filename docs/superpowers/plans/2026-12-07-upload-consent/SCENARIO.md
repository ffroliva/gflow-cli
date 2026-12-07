# Scenario: per-profile video upload consent (#1496)

**Feature.** `gflow auth accept-upload-terms --profile NAME` records the account owner's
acceptance of Flow's one-time video upload-rights confirmation in that gflow profile, by
writing the `localStorage` value Flow reads at page load. A video upload that meets the
confirmation on a profile without it fails with a dedicated error,
`UploadConsentRequiredError` (exit 46, `next_action: "consent"`), instead of the generic
exit 27.

**Evidence.** [2026-12-07 spike](../../spikes/2026-12-07-video-upload-consent-key.md): the
key `flow-video-upload-consent-dismissed` is the whole gate; Flow reads it only at page
load; it writes `"false"` when the key is absent and never overwrites `"true"`.

## Coverage map

| Dimension | Active | Why |
|---|---|---|
| D1 Auth & session | yes | the command opens a profile, holds its lease, may meet a signed-out session |
| D2 WAF / reCAPTCHA | no | no mint, no generation; a page load and a `localStorage` write |
| D3 Selector drift & locale | yes | detection anchors on `<flow-upload-consent-dialog>`; the key name can change |
| D4 Batch & resume | no | one-shot command; a refused upload is not billed |
| D5 Concurrency | yes | profile lease against a running `serve` / `mcp run` |
| D6 Data layer | no | nothing is stored in gflow's catalog |
| D7 Errors & exit codes | yes | new class, exit 46, new `next_action` value, `EXIT_CODE_MAP` order |
| D8 Cross-platform | yes | headed browser on Windows / macOS / Linux, non-TTY detection |
| D9 Transport | yes | the upload fail-fast must tell the consent element from any dialog |
| D10 Headless / headed | yes | the command's browser mode, and persistence after the browser closes |
| D11 Input validation | yes | profile name, typed confirmation, non-TTY |
| D12 Observability | yes | one log event per recorded acceptance |
| D13 MCP parity | yes | CLI-only by design; MCP tools surface exit 46 |

## Scenario table

| # | Dimension | Scenario | Severity | Expected behaviour | Test category |
|---|---|---|---|---|---|
| 1 | D7 | A video upload meets `<flow-upload-consent-dialog>` on a profile without the acceptance | High | `UploadConsentRequiredError`, exit 46, `charged: "no"`, `next_action: "consent"`, `retryable: false`, remediation names `gflow auth accept-upload-terms --profile <name>` and says the account owner must run it | Integration + E2E (`e2e_auth`) |
| 2 | D7 | `EXIT_CODE_MAP` is resolved with `isinstance` in order | Critical | the subclass resolves to 46, not the parent's 27, in default and `GFLOW_CLI_EXIT_CODES=2` modes | Unit |
| 3 | D9 | A dialog that is NOT the consent element opens and no upload request leaves the page | High | stays `MediaUploadRejectedError` exit 27 with today's "most likely" wording; never exit 46 | Integration |
| 4 | D9 | An image upload meets the consent element | Medium | exit 46 with image wording: the image acceptance follows the Google account (accept it once in Flow); the command does not cover images | Integration |
| 5 | D11/D13 | The command runs without a TTY on stdin or stdout (agent, CI, pipe) | Critical | refused before any browser starts, exit 2, message: the account owner must run it in a terminal; nothing written | Unit (CLI) |
| 6 | D11 | The owner types anything other than the confirmation phrase | High | nothing written, exit 2 (aborted), no browser started | Unit (CLI) |
| 7 | D11 | `--profile` names a profile that does not exist, or contains a path separator | Medium | the existing profile-resolution error (exit 11 / `SecurityError`), before any prompt | Unit |
| 8 | D10 | The value is written, the page reloaded, the browser closed | Critical | on the next launch of that profile, `localStorage` still holds `"true"` (persistence across close; unmeasured by the spike) | E2E (`e2e_auth`) |
| 9 | D3 | Flow renamed or stopped reading the key | High | after removing the key and reloading, Flow did not write its default `"false"` → `UiSelectorDriftError` (exit 23) naming the key; nothing claimed as recorded | Integration |
| 10 | D3 | Flow reset `"true"` back on reload | High | verification read is not `"true"` → exit 23, nothing claimed as recorded | Integration |
| 11 | D5 | `gflow serve` / `mcp run` holds the profile | Medium | `ProfileLockedError` exit 11 from the lease, before any write | Integration |
| 12 | D1 | The profile's session is signed out | Medium | the value is per-origin storage, not account state, so the write still applies; the command does not require a signed-in page. If Flow redirects away from `flow.google.com`, exit 39 naming the host served | Integration |
| 13 | D1 | Flow served `labs.google` (never observed here) | Low | "gflow cannot record this on labs.google yet", exit 39; no claim that labs has no dialog | Unit |
| 14 | D10 | The browser mode | Medium | headed until headless persistence is measured (BROWSER_MODES rule: unmeasured → headed); flip only with a measurement | E2E |
| 15 | D12 | An acceptance is recorded | Low | one `upload_consent.recorded` event with the profile name only, never page content | Unit |
| 16 | D13 | An MCP tool (`gflow_extend_video`, `gflow_edit_video`, `gflow_generate_video` r2v clip) meets the dialog | High | the Problem Details envelope carries `type: …/upload-consent-required`, `next_action: "consent"`; the tool docstrings say to ask the owner; no MCP tool records consent | Integration (MCP) |
| 17 | D13 | Parity gate | High | `auth accept-upload-terms` listed in `_MCP_EXEMPT` with the reason: the rights affirmation is the owner's and needs a terminal | Unit |
| 18 | D7 | The `consent` value reaches clients | Medium | listed in `docs/ERRORS.md`, `mcp/instructions.py`, `error_docs.ERROR_TYPE_TO_TOPIC`; `consent` is not in `RETRY_ACTIONS` | Unit |
| 19 | D8 | Windows console without `PYTHONUTF8` | Low | prompt text is ASCII-safe | Unit |
| 20 | D9 | After the command, a real video upload on that profile | High | no dialog; the upload request leaves the page (route abort, zero credits) | E2E (`e2e_auth`) |

## Must-cover before merge (Critical + High)

1, 2, 3, 5, 6, 8, 9, 10, 16, 17, 20.

## Deferred (Medium + Low — issues, not blockers)

- `--revoke` (write `"false"`): add when asked.
- A TTY prompt at the point of failure, and MCP elicitation: cut from v1 by predict.
- Headless mode for the command: after a measurement.
- The no-reply / unconfirmed `next_action` corrections of `MediaUploadRejectedError`: own issue
  and PR, with #719 evidence.
