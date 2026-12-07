# Per-profile Video Upload Consent Implementation Plan

> **For agentic workers:** Run `/gflow:status --feature upload-consent` to find the next
> unchecked task. Implement one task at a time, test first. Run `/gflow:check` before every
> commit. Base branch: `feature/upload-consent-1496` (never `develop`).

**Goal:** The account owner runs `gflow auth accept-upload-terms --profile NAME` once in a
terminal, and every later automated video upload on that profile proceeds. A video upload
that meets Flow's rights confirmation without it fails with exit 46 and
`next_action: "consent"`, which tells an agent to ask the account owner.

**Architecture:**
- **Error.** `UploadConsentRequiredError`, a subclass of `MediaUploadRejectedError`, raised
  only when `<flow-upload-consent-dialog>` is positively detected. The remediation text is
  chosen at the raise sites, which already know the noun (video or image).
- **Adapter.** The page operations on the key go in the existing
  `api/transports/_mc_upload_consent.py`.
- **Use case.** `auth/upload_terms.py` opens `https://flow.google.com/` through
  `FlowApiClient` (lease first, headed), checks the origin, reads the key, and if it is not
  already `"true"`, writes it, reloads and verifies.
- **CLI.** The command lives in `cli_auth_upload_terms.py` and is registered on `auth`. It is
  CLI-only.
- Nothing changes on the upload path except the error class it raises.

**Predict verdict:** CAUTION, 4.8/10. The mitigations are folded into the tasks below, and the
simpler per-profile alternative is the design adopted.

**Risk register:**

| Severity | Risk | Mitigation |
|---|---|---|
| Critical | `EXIT_CODE_MAP` is resolved with `isinstance` in order; a subclass placed below its parent exits 27 and no test fails | Unit test pins 46 in both exit-code modes (Task 1) |
| Critical | An agent records consent for the owner | The command needs a TTY on stdin and stdout and has the profile name typed back. No `--yes`, no MCP twin. Agent-facing docs say never to run it, including through a terminal emulator. The remediation says "the account owner runs…" |
| Critical | Consent written into the wrong profile | `is_valid_profile_name` before the prompt; the typed confirmation is the resolved profile name |
| High | An earlier acceptance is lost on failure | The key is never cleared: an existing `"true"` is reported, not rewritten |
| High | Persistence after the browser closes is unmeasured | The Task 8 e2e relaunches the profile and reads the value |
| High | Flow renames the key | Undetectable on the home page (spike arm E). It shows up as the dialog returning; the exit-46 remediation names that case, and the e2e catches it |
| High | A different dialog is reported as consent | Exit 46 only when the consent element count rose; other dialogs stay on 27 |
| Medium | New `next_action` value breaks clients switching on the known set | Every enumeration updated in the same PR; the CHANGELOG states the contract change |
| Medium | Remediation names an unmerged command (`gflow auth open`, #1790) | Not named; reconcile when #1790 merges |

---

## File structure

### New files
```
src/gflow_cli/auth/upload_terms.py
  Use case: record the video upload acceptance in one profile.
src/gflow_cli/cli_auth_upload_terms.py
  `gflow auth accept-upload-terms`: TTY gate, rights statement, typed confirmation.
tests/auth/test_upload_terms.py
tests/cli/test_auth_accept_upload_terms.py
tests/e2e/test_upload_consent_e2e.py
```

### Modified files
```
src/gflow_cli/_errors/flow.py          UploadConsentRequiredError
src/gflow_cli/_errors/base.py          NextAction gains "consent"
src/gflow_cli/errors.py                export; EXIT_CODE_MAP 46 above MediaUploadRejectedError
src/gflow_cli/error_docs.py            ERROR_TYPE_TO_TOPIC entry
src/gflow_cli/api/transports/_mc_common.py         consent-element flag; raise the subclass
src/gflow_cli/api/transports/migrated_character.py consent_count baseline; raise the subclass
src/gflow_cli/api/transports/_mc_upload_consent.py key adapter; docstring; remediation
src/gflow_cli/cli.py                   register the command on `auth`
src/gflow_cli/mcp/instructions.py      next_action list (~line 60)
src/gflow_cli/mcp/video_extend_tools.py, video_edit_tools.py, tools.py (gflow_generate_image,
  gflow_generate_video), character_tools.py   one docstring line each
tests/mcp/test_cli_parity.py           _MCP_EXEMPT entry
tests/cli/test_help_json.py            snapshot
tests/api/test_credit_cap.py           "3–46 by default"
tests/api/transports/test_migrated_extend.py   consent tests (existing home of them)
tests/e2e/conftest.py                  opt-in docstring
docs: ERRORS.md, OVERVIEW.md, USAGE.md, AUTHENTICATION.md, BROWSER_MODES.md, MCP.md,
  E2E_TESTING.md, DEBUGGING.md, INDEX.md; KNOWN_ISSUES.md; AGENTS.md; skills/gflow-cli/SKILL.md;
  CHANGELOG.md; generated website/docs + plugins mirrors
```

---

## Task 1 — The error contract

**What:** `UploadConsentRequiredError` with exit 46 and the `consent` value.
**Files:** `_errors/flow.py`, `_errors/base.py`, `errors.py`, `error_docs.py`, tests.
**Steps:**
- [ ] Commit the red tests first, with the failure line in the commit message.
- [ ] The class: `problem_type …/upload-consent-required`, `charged = "no"`,
  `next_action = "consent"`, a title, and a generic default remediation. The callers pass
  the per-noun text.
- [ ] `NextAction` gains `"consent"`, outside `RETRY_ACTIONS`.
- [ ] `EXIT_CODE_MAP`: `UploadConsentRequiredError: 46`, placed above `MediaUploadRejectedError: 27`.
- [ ] Add the `ERROR_TYPE_TO_TOPIC` entry, plus the exit-46 rows in `docs/OVERVIEW.md` and
  `docs/ERRORS.md` that the existing error-docs tests require.
- [ ] `AGENTS.md`: change "3–45 by default" to "3–46" and add the 46 example. Update the
  `tests/api/test_credit_cap.py` literal.

**Tests (red first):**
- [ ] `exit_code_for(UploadConsentRequiredError())` is 46, also under `GFLOW_CLI_EXIT_CODES=2` (scenario 2).
- [ ] The envelope has `next_action == "consent"`, `retryable is False`, `charged == "no"`.
- [ ] `isinstance(err, MediaUploadRejectedError)`.
- [ ] The existing per-class `next_action` test and the error-docs tests pass.

## Task 2 — Raise it only on the consent element

**What:** Route the positive detection to the new class, keeping today's remediation text for now.
**Files:** `_mc_common.py` (~1940-1990), `migrated_character.py` (~990-1010),
`tests/api/transports/test_migrated_extend.py` and the character tests.
**Steps:**
- [ ] Red: the consent element appears and no request left the page → the subclass, video
  wording for a video upload and image wording for an image one (scenarios 1, 4).
- [ ] Red: another dialog opened and no request left the page → the parent class
  (scenario 3), including the timeout branch where the generic dialog count rose.
- [ ] `_mc_common.toolbar_upload`: carry a "consent element seen" flag out of
  `await_reply_or_consent`. In the timeout branch, also check `consent_count` against its
  baseline before choosing the class.
- [ ] `migrated_character._create_attempt`: take a `consent_count` baseline next to the
  dialog baseline, and raise the subclass only when the consent count rose.

## Task 3 — The key adapter

**What:** Page operations on `flow-video-upload-consent-dismissed`.
**Files:** `_mc_upload_consent.py`; tests in `tests/api/transports/test_migrated_extend.py`,
where the consent tests live.
**Steps:**
- [ ] `VIDEO_CONSENT_KEY`; `read_video_consent(page) -> str | None`; `write_video_consent(page)`
  (sets `"true"`). There is no clear helper, and the JavaScript calls only `getItem` /
  `setItem` on that key.
- [ ] Update the module docstring: gflow never accepts on its own; the account owner's
  command records it.

**Tests:** a fake page records the evaluated scripts, and the test asserts the only key named is `VIDEO_CONSENT_KEY`.

## Task 4 — The use case

**What:** `auth/upload_terms.py::accept_video_upload_terms(profile_dir) -> bool`, which
returns `True` if it wrote the value and `False` if the value was already recorded.
**Steps:**
- [ ] Red tests with a fake client and page for scenarios 10, 11, 12, 13, 14 and 15.
- [ ] Open through `FlowApiClient(profile_dir=…, visibility=BrowserVisibility.HEADED)`, which
  takes the lease before Chrome. Then `goto("https://flow.google.com/")`.
- [ ] One origin check, used after every load: wait for the `networkidle` load state
  (bounded; a timeout is not an error), then classify `page.url`. A known landing (Google
  sign-in, the account chooser, Flow's unavailable screen, `/about`) raises through
  `_common.raise_if_known_landing`, the same exits every other command gives (3, 38, 39, 31).
  `labs.google` and any other origin that is not `https://flow.google.com` raise
  `ConfigurationError` (exit 11) naming the origin. `_common.await_url_settled` is not used:
  it returns at once on a page already on flow.google.com.
- [ ] Check the origin, then read the key. If it is `"true"`, return `False`.
- [ ] Otherwise write `"true"`, reload, check the origin again, and read the key again. If
  the value is not `"true"`, raise `UiSelectorDriftError` (exit 23) naming the key, with the
  value read back in `detail`.
- [ ] The guarantee is the final check, not the wait: "recorded" is returned only when, after
  the reload, the page is on `https://flow.google.com` and the key reads `"true"`. A redirect
  that lands between the first check and the write can put a stray key on another origin;
  that is harmless, and the reload and second check raise that landing's own exit, so
  nothing is reported as recorded.
- [ ] A navigation during a key read or write raises Playwright's "execution context was
  destroyed". It is caught and sent through the same origin check, never surfaced raw.
- [ ] Log `upload_consent.recorded` with the profile name only, and return `True`.

## Task 5 — The CLI command

**What:** `gflow auth accept-upload-terms --profile NAME`.
**Files:** `cli_auth_upload_terms.py`, `cli.py` (one `add_command`), tests.
**Steps:**
- [ ] Red CLI tests for scenarios 5, 6 and 7. The TTY checks are injectable helpers: reuse
  the stdin helper pattern in `cli_media.py:28` and `cli_config.py:195`, and add a stdout
  twin, so `CliRunner` can drive both branches.
- [ ] Order: (1) both stdin and stdout are a TTY, else exit 2 with "the account owner must
  run this in a terminal". (2) `is_valid_profile_name`, else exit 2. (3) Resolve the
  profile through `_resolve_profile` and `_make_provider_dir`; a missing profile exits 2, as
  elsewhere. (4) Print the rights statement.
  (5) Prompt for the profile name, mismatch → exit 2. (6) Call the use case.
- [ ] The rights statement says:
  - it affirms that the account owner holds the rights to every video gflow uploads with
    this profile;
  - it is stored in the profile and stays there, and covers every later upload by any gflow
    process on it (CLI, `serve`, `mcp run`, agents) with no further prompt;
  - it is tied to the profile, not to the Google account;
  - gflow has no command to undo it yet; it can be undone by hand by clearing the key in
    that profile's Chrome.
- [ ] Output: one line, either "recorded" or "already recorded". No `--json`.
- [ ] Update the `tests/cli/test_help_json.py` snapshot.
- [ ] Add `_MCP_EXEMPT["auth accept-upload-terms"]` in `tests/mcp/test_cli_parity.py` here,
  with the reason: the rights affirmation is the account owner's and needs a terminal
  (scenario 18). The parity test fails on a new leaf without it.

## Task 6 — Remediation text

**What:** Now that the command exists, point the errors at it.
**Steps:**
- [ ] `VIDEO_CONSENT_REMEDIATION`: "the account owner runs
  `gflow auth accept-upload-terms --profile <name>` in a terminal". The manual Chrome path
  stays as the fallback. Add: "if it was already run on this profile, Flow changed where it
  keeps the acceptance; report it" (scenario 9).
- [ ] Image wording unchanged in substance: accept once in Flow; the acceptance follows the account.
- [ ] Tests: the video text names the command and the owner; the image text does not name the command.

## Task 7 — MCP surface

**What:** No twin, and the error reaches MCP callers.
**Steps:**
- [ ] `mcp/instructions.py` (~60): add `consent` = "ask the account owner; do not retry; never
  run `gflow auth accept-upload-terms` yourself".
- [ ] Docstrings: `gflow_extend_video` and `gflow_edit_video` get the video line;
  `gflow_generate_image`, `gflow_generate_video` and `gflow_character_create` get the image
  line, worded "when the upload goes through Flow's page" (a local start frame normally goes
  over direct HTTP; character create reports it only after its reply timeout).
- [ ] Tests: an MCP call whose transport raises the error returns the envelope's `type` and
  `next_action`, for one video tool and one image tool (scenarios 16, 17).
- [ ] Check the six mirror axes per `skills/check/SKILL.md` step 1b. Axis E: no capability
  row changes; `gflow doctor` support is deferred.

## Task 8 — E2E (zero credits, `e2e_auth`, probe profile)

**What:** `tests/e2e/test_upload_consent_e2e.py`, opt-in `GFLOW_CLI_E2E_RUN_CONSENT=1`
(it changes the probe profile's consent), using `GFLOW_CLI_E2E_PROFILE` and
`GFLOW_CLI_E2E_PROJECT`.
**Steps:**
- [ ] Read the key's original value. A `finally` restores it, relaunching the profile if the
  browser died.
- [ ] Set `"false"`. Call `_mc_upload_video._upload` in-process with the upload route aborted,
  and expect `UploadConsentRequiredError` with `exit_code_for(...) == 46` (scenario 1).
- [ ] Run the real command through `CliRunner` with the TTY helpers patched to `True` and
  `input="<profile>\n"`, then assert exit 0 and the output.
- [ ] Relaunch the profile and read the key: `"true"` (scenario 8).
- [ ] Upload again with the route aborted: the request left the page and no dialog appeared (scenario 20).
- [ ] Document the opt-in in `AGENTS.md` (e2e opt-in list), `docs/E2E_TESTING.md` and the
  `tests/e2e/conftest.py` docstring.
- [ ] Run it, and paste the result into the PR with account identifiers redacted.

## Task 9 — Docs

- [ ] `docs/ERRORS.md`: the `consent` row in the `next_action` table, the problem type, and
  the 46 row (if not already added in Task 1).
- [ ] `docs/OVERVIEW.md`: the `consent` row in the `next_action` decision table.
- [ ] `docs/USAGE.md`: the command section and the exit-code table row for 46.
- [ ] `docs/AUTHENTICATION.md`: the command — one time per profile, video only, no revoke yet,
  how to undo it by hand.
- [ ] `docs/BROWSER_MODES.md` and the AGENTS.md "Browser use" list: the command is headed.
- [ ] `docs/MCP.md`: the `next_action` list (~391) gains `consent`; the command is CLI-only, and why.
- [ ] `skills/gflow-cli/SKILL.md`: the `next_action` list (~356), and "never run
  `accept-upload-terms` for the owner, including through a terminal emulator".
- [ ] `docs/DEBUGGING.md` (~128): add exit 46 next to the exit-27 class.
- [ ] `docs/INDEX.md`: an exit-46 row and a row for the spike record.
- [ ] `KNOWN_ISSUES.md`, the upload consent entry (~920-945): every mention of exit 27 for
  the consent dialog (about lines 920, 935 and 941) becomes exit 46 for video and image; the paragraph
  saying gflow does not accept it and that automating it would buy nothing is replaced by the
  command; the manual path stays as the fallback.
- [ ] `README.md` and `README.zh-CN.md`: the browser-mode tables gain the command
  (`tests/docs/test_browser_modes_table.py` checks they match `docs/BROWSER_MODES.md`).
- [ ] `AGENTS.md`: add the command to the auth command list.
- [ ] `CHANGELOG.md`. Added: the command. Changed: an upload refused at the consent dialog
  now exits 46 with `next_action: "consent"` (it was 27, `fix_input`), a contract change for
  scripts matching 27.
- [ ] Regenerate the `website/docs` and plugin mirrors.

Every task that edits a file under `docs/` regenerates the website mirror
(`scripts/ci/generate_website_docs.py`) in the same commit, so `--check` stays green per task.

## Task 10 — Gates, council, sonar

- [ ] `/gflow:check` green.
- [ ] `/gflow:branch-review`, `/code-review xhigh` and `/ponytail-review xhigh`, re-run after every fix commit.
- [ ] Draft PR (`Closes #1496`), then `/gflow:sonar`, then the merge gate.

---

## Definition of done

- [ ] All task steps checked off
- [ ] `/gflow:check` green (ruff / format / pyright / pytest ≥ 90 % coverage, 95 % target)
- [ ] `CHANGELOG.md` `[Unreleased]` updated
- [ ] Docs updated (Task 9)
- [ ] Every Critical and High scenario in SCENARIO.md covered by a test
- [ ] Task 1's red tests failed on the unfixed code
- [ ] E2E (Task 8) run and pasted, account identifiers redacted
- [ ] Worktree clean

## Decision log

| Date | Decision | Why | Rejected |
|---|---|---|---|
| 2026-12-07 | Write the key, never click the dialog | The key is the gate and is read at page load; clicking needs locale-bound anchors | Clicking "I agree, do not show again" |
| 2026-12-07 | Per-profile one-shot command | Consent belongs to one Google account; Flow keeps `"true"` in the profile until cleared; #1496 item 3 | A global setting: it consents for every account on the machine, turning it off revokes nothing, and a cached setting is not seen by a running server |
| 2026-12-07 | Terminal plus typed profile name; no `--yes`; no MCP twin | The affirmation must come from the account owner, not an agent (#719). A terminal is a speed bump, not a lock: defeating it on purpose with a terminal emulator is deliberate, and agent-facing docs forbid it | MCP elicitation (an automated client can answer it); a per-call MCP parameter; a fixed phrase (no more effort to automate, and it loses the profile binding) |
| 2026-12-07 | Home page, no project | Spike arms E-F: a value written there is honoured by the editor | Opening a project (needs one; creates state) |
| 2026-12-07 | Never clear the key; report an existing `"true"` | A failure must not lose an acceptance given by hand | A clear-then-reload check that Flow writes its default (it does not on the home page, spike arm E) |
| 2026-12-07 | Exit 46 + `consent` only on the consent element | Lets an agent tell "ask the owner" from "fix your file" | Reusing `fix_input`; keeping 27 |
| 2026-12-07 | Origin check after every load; known landings through `raise_if_known_landing`, other origins exit 11; "recorded" only after the post-reload check | A redirect can arrive after `goto` returns (#639), and `await_url_settled` does not wait on a page already on flow.google.com; the post-reload check makes a late redirect harmless; the same landing gets the same exit as every other command | `await_url_settled`; waiting for an app-ready anchor (unmeasured on the home page); exit 11 or 39 for every landing |
| 2026-12-07 | No `--json`, no result object | A terminal-only command has no machine caller | JSON output |
| 2026-12-07 | No-reply and unconfirmed `next_action` fixes in a separate PR | Unrelated to consent; the no-reply cause is open in #719 | A four-way split in this PR |
| 2026-12-07 | No revoke, no prompt at the point of failure, no `doctor` row | Not needed for v1 | `--revoke`, a y/N prompt when an upload fails, a `doctor` consent finding |
| 2026-12-07 | The command opens headed | Headless persistence is unmeasured (BROWSER_MODES rule) | Headless under `auto` |
