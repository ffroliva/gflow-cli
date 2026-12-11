# Wire platform, phase 2 (#1229)

**Goal:** finish the open slices of #1229 phase 2 and the input-validation gap found while
fixing #1784: validated project titles and character names (#1808), the missing
`project_title_unconfirmed` warning on CLI output (#1804), a measured read cache decision
(#1801), direct project creation (#1798), project title sync (#1799), the `projectInitialData`
caller inventory (#1802), and `gflow feedback` (#1803).

**Shipped before this plan (2026-12-05).** #1805 keeps a verified project when its rename reply
is lost (closes #1784). #1806 records the direct lifecycle and changelog spikes. #1807 adds the
scheduled changelog watcher (closes #1800). The full offline suite on `develop` at `7d06ea14`:
11,689 passed, 54 skipped, 0 failed.

**Evidence on file.**

| Item | Evidence | Result |
|---|---|---|
| #1798 | [spike](../../spikes/2026-12-05-direct-project-lifecycle-and-changelog-feed.md), one account | Direct `jHPbke`, `o8DA4` and `QI2zvc` answer 200 and read back through `ngNC2` and `UpteDb`. `QI2zvc` deletes the project (it leaves both reads), not a move to Trash. |
| #1798 | Pre-implementation review (`/gflow:predict`) | CAUTION. Reshaped slice in the Decision log. |
| #1799 | same spike | `UpteDb` pages 100 projects per call with a 28-character next token; `ngNC2` returns `[id, [title]]`. |
| #1808 | Public bundle read, no account | The title input has no `maxlength` and no client-side length check exists; any limit is server-side and unmeasured. |
| #1808 | Code reading | `json_usage_errors` wraps the command body only, so a Click parameter type that fails during parsing prints Click's usage text even under `--json`. An MCP parameter whose type carries a validator is checked by the SDK before the tool body runs, outside gflow's envelope. |

**Method.** Each feature walks the project lifecycle: spike where a claim about Flow is in
play, `/gflow:predict` for a transport, auth, selector or schema change, `/gflow:scenario`, then
test-first implementation (a failing test seen red for the right reason before the change). One
pull request per task into `develop`. A task is done when its red test, `/gflow:check`, the e2e
test for the touched surface (or a named external blocker), CI, the SonarCloud gate, and two
independent reviews (`/code-review xhigh`, `/ponytail-review xhigh`) are green, the docs are
updated in the same pull request, and the MCP mirror axes (`skills/check/SKILL.md` step 1b) are
checked.

**Cost and cleanup.** No task spends Flow credits. Project and character writes cost 0 credits
and run on a probe profile. Dev scripts remove what they create: projects with `QI2zvc`, as
`scripts/dev/spike_direct_writes_1227.py` does (dev code only; `src` gains no delete), and
characters with `gflow character rm`. E2e tests keep the existing convention of
`tests/e2e/test_project_create_e2e.py`: projects they create stay in the account under a
recognizable name. A billed command's e2e aborts the submit before it leaves the browser, as
that file does, so it spends nothing.

## Decision log

- **#1798 is reshaped** (predict, CAUTION): direct `jHPbke` with the title only, no direct
  rename or delete. Any failure after the request is sent is `RpcResponseUnavailableError` with
  `charged` set to `no` explicitly (the class defaults to `maybe`) and `next_action:
  reconcile`, never a browser create. A definite refusal (HTTP 401, an RPC error frame) means
  not created and may fall back. The direct tier runs only for a standalone `project create`,
  before any browser opens, because a running browser locks the cookie store. Off by default
  behind a writes switch until a second account is measured (Task 5).
- **`/gflow:scenario` for #1798 runs after Task 5,** not before this plan, because the second
  account's result can change the slice the scenarios describe.
- **Title sync is `gflow data sync --names` on flow.google.com** (#1799). That command reads
  `projectInitialData` per project today, which the served host refuses; a paged `UpteDb` read
  answers 100 titles per call. Title sync does not need direct creation.
- **Validation runs where the value is used, not in the parameter type** (#1808). The rule is
  called at the create and rename choke points (project create and rename, character create),
  so manifests and queued work are covered, and from the command body and the MCP tool body,
  so both surfaces return the `bad-parameter` envelope. Lookups of existing objects by name are
  not validated beyond refusing an empty value: a name created in Flow's UI may not meet the
  rule and must stay addressable.
- **Only control characters and a named list of invisible formatting characters are
  refused:** Unicode category Cc, the bidi embeddings, overrides and isolates (U+202A–U+202E,
  U+2066–U+2069), U+FEFF and U+2060–U+2064. Zero-width joiners (U+200C, U+200D) and tag
  characters stay valid: emoji sequences and Persian and Indic text use them.
- **The read count and the cache decision are one task** (#1801): the decision is only as good
  as the count.
- **`gflow feedback` reads the existing incident bundle and sends nothing** (#1803, Task 9:
  CAUTION, a GO with these changes). No free-text error detail (the redaction helper keeps
  ids and paths on purpose), flag names instead of hashed arguments, and no `--submit`: the
  prefilled URL already shows the body in GitHub's form before anything is filed.
- **#1802 ends at the inventory here.** Each caller without a served-host path gets its own
  issue and spike; the release does not wait for them.

## Task 1: Measure Flow's title and name limits (#1808)

- [ ] Extend `scripts/dev/spike_direct_writes_1227.py` (it already creates, renames, reads back
      and deletes, under the profile lease): rename one project to titles of 100, 255, 256,
      1,000 and 10,000 characters, then bisect between the last length kept whole and the
      first cut or refused, reading each back through `ngNC2`.
- [ ] Repeat at the limit with astral emoji and a ZWJ sequence to learn whether Flow counts
      code points or UTF-16 units; record a cut title's length in both.
- [ ] Measure character names the same way with `gflow character create --image` (no
      generation) and `gflow character rm`.
- [ ] Spike note `docs/superpowers/spikes/<date>-title-and-name-limits.md`: each limit and its
      unit. A limit Flow does not enforce becomes a documented gflow cap.

## Task 2: Validate project titles and character names (#1808)

**Depends on:** Task 1, Task 3

- [x] Red, domain: strip; refuse empty; refuse the characters in the Decision log; keep a ZWJ
      emoji title and a Persian title with U+200C; cap at Task 1's limit in Task 1's unit, with
      an astral emoji at the boundary.
- [x] Red, surfaces: `project create`, `project rename NEW_TITLE`, every `--project-name`,
      `GFLOW_CLI_PROJECT_NAME` when it names a project to create, `character create --name`, a
      movie manifest character, and each MCP tool parameter that creates or renames, sent
      through the server: exit 2 and `bad-parameter` (plain and `--json`), the MCP envelope,
      nothing sent to Flow. A seeded marker string in the input is absent from stdout, stderr,
      `--json` and the logs.
- [x] Red, lookups: `character show/rm --name` and a `GFLOW_CLI_PROJECT_NAME` pin that names an
      existing project accept a name the rule would refuse.
- [x] Domain rule (stdlib only) raising `ValueError` with a message that never quotes the
      input, called at the create and rename choke points and from each command and tool body.
- [x] Error contract as recorded on #1808: `bad-parameter`, exit 2, `charged: no`,
      `next_action: fix_input`. `preflight_payload` and `bad_param` gain an `errors` member of
      `{field, rule, limit}`.
- [x] Parity gate: every CLI option, argument and MCP parameter that creates or renames a
      project or character calls the rule.
- [x] Docs: `docs/ERRORS.md` (`errors` member), `docs/USAGE.md`, `docs/MCP.md`, CHANGELOG.

## Task 3: Report a title Flow did not keep (#1804)

- [ ] Red: `video t2v/i2v/r2v --project-name`, `video extend`, `video edit`, `project create`
      and `project rename` with a title Flow did not keep: `--json` carries `warnings` with the
      shape `ProjectInfo.title_warnings()` gives `image t2i`; the console prints the same line.
- [ ] `project rename` reads the saved title back through `ngNC2` (or the page read it already
      has) and stores Flow's title, not the requested one.
- [ ] e2e: `project create` and `project rename` against a live profile (0 credits); the video
      commands with the submit aborted before it leaves the browser.
- [ ] MCP mirror per step 1b; docs `docs/USAGE.md`, CHANGELOG.

## Task 4: Count Flow reads, then decide the read cache (#1801)

- [x] List every path a Flow read takes: `flow_wire._execute_direct_rpc`, the `_gateway`
      sender, `_get_json` and every `page.request` call, and the RPCs Flow's own page sends
      while gflow drives it.
- [x] Count per command, keyed by RPC id and route, with gflow-sent and page-sent reads apart:
      a counter on gflow's senders and a network listener on the page. Check one command's
      totals against a HAR of the same run; a mismatch fails the task.
- [ ] Commands measured at 0 credits: the read commands, `image t2i`, and the video commands
      with the submit aborted before it leaves the browser.
      t2v/i2v/r2v measured; extend/edit/upscale not measured (see the spike's Not measured list)
- [x] Decision record in `docs/superpowers/spikes/` with the counts: one cache port, keyed by
      profile, host, RPC id and a canonical hash of the request, with writes invalidating by
      RPC id and project id; or aligned TTL rules for the existing per-read caches. No cached
      value feeds a `--max-credits` decision beyond the staleness it tolerates. An
      implementation, if warranted, gets its own plan.

## Task 5: Measure direct project creation on a second account (#1798)

- [ ] On a Flow account other than the one in the 2026-12-05 spike: at least ten timed direct
      `jHPbke` creates with a title (one non-ASCII, one ZWJ emoji), each read back through
      `ngNC2` and deleted.
- [ ] One attempt after the `__Secure-1PSIDTS` window. It is expected to stop before the
      request is sent (signed-out shell) or get HTTP 401, as #1222 measured; record which. That
      outcome is a known session limit and does not stop Task 6.
- [ ] Capture the request header names (no values) of a page-issued `jHPbke` and of the direct
      one, and compare them.
- [ ] Spike note. A refusal inside the window, or a header difference Flow enforces, stops
      Task 6 and goes back to `/gflow:predict`.

## Task 6: Direct project creation, off by default (#1798)

**Depends on:** Task 2, Task 5

- [ ] `/gflow:scenario` on the reshaped slice.
- [ ] Red: a lost reply after the send ends in `RpcResponseUnavailableError` (`charged: no`,
      `next_action: reconcile`) and never in a browser create; a pre-send failure and a
      definite refusal fall back to the browser path; a host pinned to labs skips the direct
      tier; a 429 on `jHPbke` names project creation, not the credit balance.
- [ ] `jHPbke` on `flow_wire._ALLOWED_RPCIDS` (split into reads and writes there), never on
      `_gateway.WRITE_RPCIDS`; a post-send timeout is its own reason, apart from the pre-send
      `NETWORK`; its own write timeout; a per-RPC throttle message; `--json` gains `route` like
      `media trash`. Only standalone `project create` uses it.
- [ ] e2e on a probe profile (0 credits); docs in `docs/FLOW_WIRE_RPCS.md` and the
      `flow_wire` docstring, `docs/CONFIGURATION.md` (the switch), CHANGELOG.

## Task 7: Sync project titles from Flow (#1799)

**Depends on:** Task 4, Task 8

- [ ] Red: a project renamed in Flow shows its new title after `gflow data sync --names` on an
      account served flow.google.com; every other column keeps its COALESCE rule (#1022);
      projects not in the catalog are not inserted; paging stops at the last page, on a
      repeated token, and at a page cap.
- [ ] `UpteDb` on `flow_wire._ALLOWED_RPCIDS` (reads), paged directly. When the direct read is
      unavailable (outside the session window) the command says so and changes nothing.
      Refresh rules follow Task 4's decision; never on a generation's critical path.
- [ ] e2e (0 credits), MCP mirror per step 1b, docs and CHANGELOG.

## Task 8: Inventory the `projectInitialData` callers (#1802)

- [ ] For each caller (`fetch_project_listing` and its users, character reads, the agent brief,
      extend's model resolution): the host it runs on, whether a `flow.google.com` path
      exists, and what the user sees without one, measured on the served host.
- [ ] Record the table on #1802 and in `docs/FLOW_WIRE_RPCS.md`; open one issue per caller
      without a path.

## Task 9: Predict and scenarios for `gflow feedback` (#1803)

- [ ] `/gflow:predict` with the security persona on the allow-list schema, then
      `/gflow:scenario` for the redaction edge cases.

## Task 10: `gflow feedback` (#1803)

**Depends on:** Task 9

- [ ] Red (Task 9's scenarios): the draft renders only the incident manifest's allow-listed
      fields, each checked by type or pattern; a bare `ya29.` token, a cookie, an e-mail, local
      paths, a prompt, project and media ids and a character name seeded into the failure never
      appear in the body or the URL; the default run makes no network call and starts no
      subprocess; an unsafe incident id or a linked incidents folder is refused before any read;
      no bundle gives a non-zero exit naming `GFLOW_CLI_INCIDENT_CAPTURE`.
- [ ] `gflow feedback [INCIDENT_ID] [--json]` reads the newest complete bundle that
      `IncidentRecorder` wrote, prints the body and a prefilled `issues/new` URL, and sends
      nothing. Command arguments appear as flag names only. The manifest gains an optional
      served-host field. MCP twin `gflow_feedback` returns `{title, body, url}` and cannot file.
- [ ] e2e: the installed wheel against a bundle staged by `IncidentRecorder` (0 credits, no
      account); docs (`docs/DEBUGGING.md`, `docs/MCP.md`), CHANGELOG.

## Task 11: Release

**Depends on:** Task 2, Task 3, Task 4, Task 7, Task 8, Task 10

- [ ] `/gflow:release`: changelog, check, live-verify, doc-review. Task 6 ships in it when it
      is merged; when Task 5 stopped it, the release records that and goes ahead.
