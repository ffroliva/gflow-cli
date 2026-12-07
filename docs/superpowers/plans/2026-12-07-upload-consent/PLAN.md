# Per-profile Video Upload Consent Implementation Plan

> **For agentic workers:** Run `/gflow:status --feature upload-consent` to find the next
> unchecked task. Implement one task at a time, test first. Run `/gflow:check` before every
> commit. Base branch: `feature/upload-consent-1496` (never `develop`).

**Goal:** The account owner runs `gflow auth accept-upload-terms --profile NAME` once in a
terminal; every later automated video upload on that profile proceeds. A video upload that
meets Flow's rights confirmation without it fails with exit 46 and `next_action: "consent"`,
which tells an agent to ask its human.

**Architecture:**
- A new error class, `UploadConsentRequiredError`, a subclass of `MediaUploadRejectedError`.
  It is raised only when `<flow-upload-consent-dialog>` is positively detected.
- The page operations live in the existing adapter `api/transports/_mc_upload_consent.py`:
  read, write and remove the key, reload, and verify.
- The use case is a new module, `auth/upload_terms.py`. It takes the profile lease through
  `FlowApiClient`, opens `flow.google.com`, proves Flow still uses the key, writes `"true"`,
  reloads and verifies.
- The CLI command lives in a new `cli_auth_upload_terms.py`, registered on the `auth` group.
  It is CLI-only: there is no MCP twin, and the reason is recorded in the parity test.
- No setting, no init script, and no change to the upload path itself.

**Predict verdict:** CAUTION, 4.8/10. Average 6.8, then −2 for the simpler alternative the
devil's advocate found, which became this design. The maintainer chose the per-profile
command and split the remaining `MediaUploadRejectedError` causes into a separate PR.

**Risk register:**

| Severity | Risk | Mitigation |
|---|---|---|
| Critical | `EXIT_CODE_MAP` is resolved with `isinstance` in order. A subclass placed below its parent exits 27 and no test fails | A unit test pins `exit_code_for(UploadConsentRequiredError())` to 46 in both exit-code modes (Task 1) |
| Critical | An agent records consent for the owner | The command refuses without a TTY on both stdin and stdout. It needs the confirmation phrase typed, has no `--yes` flag and no MCP twin. Remediation says "the account owner runs…" |
| High | Persistence after the browser closes is unmeasured | The Task 6 e2e reopens the profile and reads the value |
| High | Flow renames the key, or stops reading it | Before writing, check that Flow writes its default `"false"` itself; after writing, check that `"true"` survived a reload. Either miss is exit 23, never a false "recorded" |
| High | A different dialog is reported as consent | Exit 46 only on the `<flow-upload-consent-dialog>` element; every other dialog stays on exit 27 |
| Medium | New `next_action` value breaks clients that switch on the known set | Listed in `docs/ERRORS.md`, `mcp/instructions.py` and the CHANGELOG as a contract change |
| Medium | Remediation names an unmerged command (`gflow auth open`, #1790) | Not named. Reconcile when #1790 merges |

---

## File structure

### New files
```
src/gflow_cli/auth/upload_terms.py
  Use case: record the video upload acceptance in one profile (lease, verify, write, verify).
src/gflow_cli/cli_auth_upload_terms.py
  `gflow auth accept-upload-terms`: TTY gate, rights statement, typed confirmation.
tests/auth/test_upload_terms.py
tests/cli/test_auth_accept_upload_terms.py
tests/api/transports/test_mc_upload_consent.py   (extend if it exists)
tests/e2e/test_upload_consent_e2e.py
```

### Modified files
```
src/gflow_cli/_errors/flow.py          UploadConsentRequiredError
src/gflow_cli/_errors/base.py          NextAction gains "consent"
src/gflow_cli/errors.py                export + EXIT_CODE_MAP 46, above MediaUploadRejectedError
src/gflow_cli/error_docs.py            ERROR_TYPE_TO_TOPIC entry
src/gflow_cli/api/transports/_mc_common.py         raise the subclass on positive detection (~1984)
src/gflow_cli/api/transports/migrated_character.py raise the subclass at ~999 only if positive
src/gflow_cli/api/transports/_mc_upload_consent.py key adapter + remediation text
src/gflow_cli/cli.py                   register the command on `auth`
src/gflow_cli/mcp/instructions.py      next_action list (lines ~25, ~60)
src/gflow_cli/mcp/video_extend_tools.py, video_edit_tools.py, tools.py   one docstring line
tests/mcp/test_cli_parity.py           _MCP_EXEMPT entry
tests/cli/test_help_json.py            snapshot
docs/ERRORS.md, docs/AUTHENTICATION.md, docs/USAGE.md, docs/BROWSER_MODES.md, docs/MCP.md,
KNOWN_ISSUES.md (video consent entry ~920-945), skills/gflow-cli/SKILL.md, AGENTS.md (auth
command list), CHANGELOG.md, website/docs + plugins mirrors (generated)
```

---

## Task 1 — The error contract (red, then green)

**What:** Add `UploadConsentRequiredError` with its own exit code and the `consent` value.
**Files:** `_errors/flow.py`, `_errors/base.py`, `errors.py`, `error_docs.py`, tests.
**Steps:**
- [ ] Red tests first, committed with the failure line in the message.
- [ ] Class: `problem_type …/upload-consent-required`, `charged = "no"`,
  `next_action = "consent"`, and a title. Default remediation chosen by noun (video: the
  command; image: accept once in Flow, because it follows the account).
- [ ] `NextAction` gains `"consent"`, kept out of `RETRY_ACTIONS`.
- [ ] `EXIT_CODE_MAP`: `UploadConsentRequiredError: 46`, placed above `MediaUploadRejectedError: 27`.
- [ ] Add the `ERROR_TYPE_TO_TOPIC` entry.

**Tests (red first):**
- [ ] `exit_code_for(UploadConsentRequiredError())` is 46, and 46 under `GFLOW_CLI_EXIT_CODES=2` (scenario 2).
- [ ] The envelope has `next_action == "consent"`, `retryable is False`, `charged == "no"` (scenario 1).
- [ ] It is an instance of `MediaUploadRejectedError`, so existing `except` clauses still catch it.
- [ ] The existing per-class `next_action` declaration test passes (`tests/test_problem_details_extensions.py`).
- [ ] Every problem type has a docs topic (the existing error-docs test).

## Task 2 — Raise it only on the consent element

**What:** Route the positive detection to the new class. The generic "a dialog opened" case is unchanged.
**Files:** `_mc_common.py` (~1940-1990), `migrated_character.py` (~995-1006), tests.
**Steps:**
- [ ] Red test: a fake page where `await_reply_or_consent` returns `None` because the consent
  element appeared → `UploadConsentRequiredError` with the video or image remediation by noun.
- [ ] Red test: some other dialog opened and no request was sent → `MediaUploadRejectedError`,
  not the subclass (scenario 3).
- [ ] Carry the "consent element seen" flag out of the wait (the existing `blocked` wording
  branch), and raise the subclass only on it.
- [ ] `migrated_character.py` counts generic dialogs. It raises the subclass only if the
  consent element is among them; otherwise it keeps the parent.

## Task 3 — The key adapter

**What:** Page operations on `flow-video-upload-consent-dismissed`, next to `UPLOAD_CONSENT_DIALOG`.
**Files:** `_mc_upload_consent.py`, `tests/api/transports/test_mc_upload_consent.py`.
**Steps:**
- [ ] `VIDEO_CONSENT_KEY` constant; `read_video_consent(page)`; `write_video_consent(page)`
  (sets `"true"`); `clear_video_consent(page)`. The JavaScript touches only that key.
- [ ] Remediation: `VIDEO_CONSENT_REMEDIATION` names
  `gflow auth accept-upload-terms --profile <name>`, says the account owner must run it, and
  keeps the manual Chrome path as the fallback.

**Tests:** read/write/clear against a fake page that records the `evaluate` script; the
remediation names the command and the word "owner".

## Task 4 — The use case

**What:** `auth/upload_terms.py::accept_video_upload_terms(profile_dir, *, client_factory)`.
**Steps:**
- [ ] Red tests with a fake client/page (scenarios 9, 10, 11, 12, 13, 15).
- [ ] Open through `FlowApiClient` (lease first, headed), navigate to `https://flow.google.com/`.
- [ ] Served host is not `flow.google.com` → exit 39, naming the host it was served.
- [ ] Clear the key, reload. If Flow did not write `"false"` → `UiSelectorDriftError` (exit 23)
  naming the key (Flow no longer uses it).
- [ ] Write `"true"`, reload. If the value read back is not `"true"` → exit 23.
- [ ] Log `upload_consent.recorded` with the profile name only.
- [ ] Return a small result: profile, value, host.

## Task 5 — The CLI command

**What:** `gflow auth accept-upload-terms --profile NAME [--json]`.
**Files:** `cli_auth_upload_terms.py`, `cli.py` (one `add_command`), tests.
**Steps:**
- [ ] Red CLI tests (scenarios 5, 6, 7, 19).
- [ ] Refuse with exit 2 before anything else unless both stdin and stdout are a TTY. The
  message says the account owner must run it in a terminal.
- [ ] Print the rights statement (it affirms YOU hold the rights to every video gflow uploads
  on this profile). Require the profile name to be typed back as confirmation. A mismatch
  aborts with exit 2 and writes nothing. There is no `--yes`.
- [ ] Profile resolution through `_resolve_profile` (existing errors).
- [ ] Output: one line, or `--json` with `{profile, recorded: true, host}`.
- [ ] `tests/cli/test_help_json.py` snapshot updated.

## Task 6 — MCP surface (task 5 exists, so this one does too)

**What:** No twin, and the error is visible to MCP callers.
**Files:** `tests/mcp/test_cli_parity.py`, `mcp/instructions.py`, the three tool docstrings.
**Steps:**
- [ ] `_MCP_EXEMPT["auth accept-upload-terms"]`: the rights affirmation is the account
  owner's and needs a terminal; an MCP client must not make it (scenario 17).
- [ ] `mcp/instructions.py`: add `consent` to the `next_action` list: "ask the account owner,
  do not retry".
- [ ] `gflow_extend_video`, `gflow_edit_video`, `gflow_generate_video`: one docstring line
  saying exit 46 / `next_action: "consent"` means ask the owner to run the command.
- [ ] Test: an MCP tool call whose transport raises the error returns the envelope with
  `type` and `next_action` (scenario 16).
- [ ] Six mirror axes per `skills/check/SKILL.md` step 1b.

## Task 7 — E2E (zero credits, `e2e_auth`, probe profile)

**What:** `tests/e2e/test_upload_consent_e2e.py`, opt in with `GFLOW_CLI_E2E_RUN_CONSENT=1`
(it changes the probe profile's consent).
**Steps:**
- [ ] Setup: clear the key on the probe profile, using the adapter.
- [ ] A video upload in a fresh project, with the upload route aborted → exit 46 envelope (scenario 1).
- [ ] Run the use case (the command's core; the TTY gate is covered offline).
- [ ] Close, relaunch, read the key: `"true"` (scenario 8).
- [ ] The same video upload, route aborted → the request left the page, no dialog (scenario 20).
- [ ] Teardown: clear the key to restore the probe state; delete the project.
- [ ] Record the run in the PR. Headless stays off for the command until a separate measurement (scenario 14).

## Task 8 — Docs

- [ ] `docs/ERRORS.md`: exit 46 row, the `consent` row in the `next_action` table, problem type.
- [ ] `docs/AUTHENTICATION.md` + `docs/USAGE.md`: the command, the one-time per-profile
  nature, that it covers video only, and that there is no revoke yet.
- [ ] `docs/BROWSER_MODES.md`: the command is headed.
- [ ] `docs/MCP.md`: CLI-only, and why.
- [ ] `KNOWN_ISSUES.md` video consent entry: the command first, the manual path second.
- [ ] `skills/gflow-cli/SKILL.md`, the `AGENTS.md` auth list, the CHANGELOG (Added: the
  command; Changed: exit 46 / `consent` as a contract change for scripts matching 27).
- [ ] Regenerate the `website/docs` and plugin mirrors.

## Task 9 — Gates, council, sonar

- [ ] `/gflow:check` green.
- [ ] `/gflow:branch-review` + `/code-review xhigh` + `/ponytail-review xhigh`, re-run after every fix commit.
- [ ] Draft PR (`Closes #1496`), then `/gflow:sonar`, then the merge gate.

---

## Definition of done

- [ ] All task steps checked off
- [ ] `/gflow:check` green (ruff / format / pyright / pytest ≥ 90 % coverage, 95 % target)
- [ ] `CHANGELOG.md` `[Unreleased]` updated
- [ ] Docs updated (Task 8)
- [ ] Every Critical and High scenario from SCENARIO.md covered by a test
- [ ] Task 1's red tests failed on the unfixed code
- [ ] E2E (Task 7) run and pasted, account identifiers redacted
- [ ] Worktree clean

## Decision log

| Date | Decision | Why | Rejected |
|---|---|---|---|
| 2026-12-07 | Write the key, never click the dialog | Spike: the key is the gate, read at page load; clicking needs locale-bound anchors | Clicking "I agree, do not show again" |
| 2026-12-07 | Per-profile one-shot command | Consent belongs to one Google account; Flow keeps `"true"` in the profile forever; #1496 item 3 | Global `GFLOW_CLI_ACCEPT_VIDEO_UPLOAD_CONSENT` (consents for every account; turning it off revokes nothing; settings cache) |
| 2026-12-07 | TTY + typed confirmation, no `--yes`, no MCP twin | The affirmation must be the owner's, not an agent's (#719) | MCP elicitation (automated clients can answer), per-call MCP parameter |
| 2026-12-07 | Exit 46 + `next_action: "consent"` only on the consent element | An agent can tell "ask the owner" from "fix your file" | Reusing `fix_input`; keeping 27 |
| 2026-12-07 | No-reply / unconfirmed `next_action` fixes in a separate PR | Unrelated to consent; the no-reply cause is open in #719 | Four-way split in this PR |
| 2026-12-07 | No revoke, no TTY prompt at failure | YAGNI for v1 | `--revoke`, failure-time y/N prompt |
| 2026-12-07 | Command headed | Headless persistence unmeasured (BROWSER_MODES rule) | Headless under `auto` |
