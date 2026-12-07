# Scenario: per-profile video upload consent (#1496)

**Feature.** `gflow auth accept-upload-terms --profile NAME` records the account owner's
acceptance of Flow's one-time video upload-rights confirmation in that gflow profile. It writes
the `localStorage` value Flow reads at page load, and runs only in a terminal with a typed
confirmation. When an upload meets the confirmation, the dedicated error
`UploadConsentRequiredError` (exit 46, `next_action: "consent"`) replaces the generic exit 27,
whether or not the profile has the acceptance.

**Evidence.** [2026-12-07 spike](../../spikes/2026-12-07-video-upload-consent-key.md):
- The key `flow-video-upload-consent-dismissed` is the whole gate, and Flow reads it only at
  page load.
- The project editor writes `"false"` when the key is absent. The home page writes nothing.
- A `"true"` written on the home page is honoured by the editor.
- Flow never overwrites `"true"`.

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
| 1 | D7 | A video upload meets `<flow-upload-consent-dialog>` on a profile without the acceptance | High | `UploadConsentRequiredError`, exit 46, `charged: "no"`, `next_action: "consent"`, `retryable: false`; remediation names `gflow auth accept-upload-terms --profile <name>` and says the account owner runs it in a terminal | Integration + E2E (`e2e_auth`) |
| 2 | D7 | `EXIT_CODE_MAP` is resolved with `isinstance` in order | Critical | the subclass resolves to 46, not the parent's 27, in default and `GFLOW_CLI_EXIT_CODES=2` modes | Unit |
| 3 | D9 | A dialog that is NOT the consent element opens and no upload request leaves the page | High | stays `MediaUploadRejectedError` exit 27 with today's "most likely" wording; never exit 46 | Integration |
| 4 | D9 | An image upload (`image i2i` / `image upload` / `video i2v` frame / `character create --image`) meets the consent element | Medium | exit 46 with the image wording: the image acceptance follows the Google account, accept it once in Flow; the command is not offered for images | Integration |
| 5 | D11/D13 | The command runs without a TTY on stdin or stdout (an agent's shell, CI, a pipe) | Critical | refused before any browser starts, exit 2, message: the account owner must run it in a terminal; nothing written | Unit (CLI) |
| 6 | D11 | The owner types anything other than the profile name at the confirmation | High | nothing written, exit 2 (aborted), no browser started | Unit (CLI) |
| 7 | D11 | `--profile` contains a path separator or `..`, or names a profile that does not exist | High | refused before the prompt with exit 2: an unsafe name through `is_valid_profile_name`, a missing profile through the shared `_make_provider_dir` check | Unit (CLI) |
| 8 | D10 | The value is written, the page reloaded, the browser closed | Critical | on the next launch of that profile, `localStorage` still holds `"true"` | E2E (`e2e_auth`) |
| 9 | D3 | Flow renamed or stopped reading the key after the command ran | High | the next video upload meets the dialog again and exits 46; the remediation says that if the command was already run on this profile, Flow changed where it keeps the acceptance and to report it | Integration (text) + E2E (scenario 20 fails loudly) |
| 10 | D3 | Flow resets `"true"` on reload | High | the read-back after the reload is not `"true"` → `UiSelectorDriftError` (exit 23) naming the key; nothing reported as recorded | Integration |
| 11 | D5 | `gflow serve` / `mcp run` holds the profile | Medium | `ProfileLockedError` exit 11 from the lease, before Chrome starts | Integration |
| 12 | D1 | After the load-state wait, the page is not on `https://flow.google.com` (sign-in, account chooser, unavailable screen, `/about`, `labs.google`) | High | nothing read or written; a known landing gets the exit every other command gives (`raise_if_known_landing`: 3, 31, 38, 39); `labs.google` and any other origin are exit 11; "recorded" only after the post-reload check | Integration |
| 13 | D11 | The profile already holds `"true"` (accepted by hand or by an earlier run) | Medium | after the confirmation, nothing is written and the command says it was already recorded; an earlier acceptance is never cleared | Integration |
| 14 | D10 | `GFLOW_CLI_BROWSER_VISIBILITY=headless` is set | Medium | the command still opens headed (explicit visibility); headless is unmeasured for it | Unit |
| 15 | D12 | An acceptance is recorded | Low | one `upload_consent.recorded` event with the profile name only; the typed confirmation is never logged | Unit |
| 16 | D13 | An MCP video tool (`gflow_extend_video`, `gflow_edit_video`) meets the dialog | High | the envelope carries `type …/upload-consent-required`, `next_action: "consent"`; the tool docstrings say to ask the owner to run the command; no MCP tool records consent | Integration (MCP) |
| 17 | D13 | An MCP image tool (`gflow_generate_image` with a local reference, `gflow_generate_video` with a local frame, `gflow_character_create`) meets the image dialog | Medium | same envelope with the image remediation | Integration (MCP) |
| 18 | D13 | Parity gate | High | `auth accept-upload-terms` in `_MCP_EXEMPT` with the reason: the rights affirmation is the account owner's and needs a terminal | Unit |
| 19 | D7 | The `consent` value reaches clients | Medium | listed wherever `next_action` values are enumerated (ERRORS, OVERVIEW, MCP.md, SKILL.md, `mcp/instructions.py`); not in `RETRY_ACTIONS` | Unit (existing doc tests) |
| 20 | D9 | After the command, a real video upload on that profile | High | no dialog; the upload request leaves the page (route abort, zero credits) | E2E (`e2e_auth`) |

## Must-cover before merge (Critical + High)

1, 2, 3, 5, 6, 7, 8, 9, 10, 12, 16, 18, 20.

## Deferred (issues, not blockers)

- `--revoke` (write `"false"`).
- A prompt at the point of failure, and MCP elicitation. An automated MCP client can answer an
  elicitation, so it would not prove the owner's consent.
- Headless mode for the command, after a measurement.
- `gflow doctor` reporting a profile's consent state.
- The no-reply and unconfirmed `next_action` corrections of `MediaUploadRejectedError`, in
  their own issue with the evidence from #719.
