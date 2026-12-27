---
description: "Where to look when gflow-cli breaks: HTTP-layer logs, automatic incident bundles, gflow feedback, and the tools for inspecting Google Flow's live interface."
---

# Debugging, testing & troubleshooting

> Where to look and which tool to reach for when something breaks. Per-release
> evidence (e.g. live verification runs) lives in sibling docs like
> [`LIVE_VERIFICATION_v0.7.0.md`](https://github.com/ffroliva/gflow-cli/blob/develop/docs/LIVE_VERIFICATION_v0.7.0.md). This file is
> evergreen.

## Quick reference

| Symptom | First thing to try | Read |
|---|---|---|
| Any operational failure (crash, drift, timeout, WAF, lock) | Open the incident bundle path printed with the error | [Automatic incident bundles](#automatic-incident-bundles) |
| Filing a bug after a failure | `gflow feedback` prints an issue draft and a URL to the prefilled Bug report form, and sends no incident data | [Filing an issue from a bundle](#filing-an-issue-from-a-bundle-gflow-feedback) |
| `gflow image t2i` hangs ≥ 3 min then fails with `TimeoutError` | Re-run with `--verbose` and grep for `batch_response_seen` | [Listener log keys](#listener-http-layer-debugging) |
| `aspect_ratio_set_failed` warning then wrong-aspect output | The aspect-tab selector cascade missed; capture a DOM snapshot of the gen-settings panel | [Inspecting Flow's live UI](#inspecting-flows-live-ui) |
| `UnicodeEncodeError: 'charmap' codec can't encode` on Windows | Set `PYTHONUTF8=1` (PowerShell: `$env:PYTHONUTF8="1"`) before any `gflow` invocation | [Windows console](#windows-console-encoding) |
| `AuthBrowserRejectedError` / exit 14 | Raised only from the internal browser (used when Google Chrome is not installed, or with `--browser internal`): install Chrome, then `gflow auth login --browser chrome` with the same `--profile` | [`AUTHENTICATION.md`](AUTHENTICATION.md), `/gflow:known-issues` |
| `BrowserSessionClosedError` / exit 15 in a long-lived worker | Recreate the `FlowApiClient` via its async context manager | [Lifecycle errors](#lifecycle-browser-state) |
| Test suite OOMs / sandbox crashes | Run dirs separately (`tests/api`, `tests/auth tests/cli`, `tests/features`, then the rest with `--ignore`) | [Test suite memory](#test-suite-memory) |
| New Flow UI label breaks a selector | Add a candidate to `_ASPECT_TAB_CANDIDATES` (or the relevant cascade) and live-verify | [Selector cascades](#selector-cascades) |

## Listener & HTTP-layer debugging

`UiAutomationTransport._attach_batch_response_listener` records every
`batchGenerateImages` response. With `--verbose` you get these structured
log events (`structlog` JSON lines):

| Event key | When it fires | Useful fields |
|---|---|---|
| `ui_automation.image_mode_entered` | After `_enter_editor` + `_dismiss_blocking_overlays`, once the editor has been switched to Image mode. Mirror on the video side: `ui_automation_video.video_mode_entered`. | _(none — presence is the signal)_ |
| `ui_automation.batch_response_seen` | EVERY `batchGenerateImages` URL observed, BEFORE the project-id filter | `url`, `status`, `filter_project_id` |
| `ui_automation.batch_response_dropped_project_id_mismatch` | URL contained `batchGenerateImages` but project-id filter rejected it | `url`, `filter_project_id` |
| `ui_automation.batch_response_captured` | Response passed all filters AND parsed cleanly | `url`, `status` |
| `ui_automation.batch_response_parse_failed` | Listener fired but `response.json()` raised | `url`, `error` |
| `ui_automation.batch_request_intercepted` | EVERY generation request the referenceEntity guard observes, on every exit including a parse error. **Its ABSENCE means no route handler saw the submit at all** — a dead route matcher, or worker delegation the registered level cannot observe (#615, #620) | `url`, `had_reference_entities`, `modified`, `outcome`, `expected_entities` |
| `ui_automation.batch_request_modified` | The guard actually STRIPPED an unrequested `referenceEntities` entry | `url`, `reason`, `expected_entities` |
| `ui_automation.batch_request_modify_failed` | The guard ran but raised (e.g. a body it could not decode); the request is forwarded unchanged | `url`, `error` |
| `ui_automation.batch_403_body` | A `batchGenerateImages` response returned HTTP 403; body prefix logged for WAF / reCAPTCHA diagnosis (subsequently raises `WafRejectionError`) | `body_prefix`, `route` |

If `prompt_submitted` is followed by NO `batch_response_seen` log within the
timeout, the network request didn't fire (or didn't return as a Playwright
`response` event). Most common cause (resolved by [PR #40](https://github.com/ffroliva/gflow-cli/pull/40)
on 2026-05-23): the editor was in Video mode and Flow fired `generateVideo`
instead — the listener filter (`batchGenerateImages` URL) never matched.
Confirm by checking for `ui_automation.image_mode_entered` in the log; if it
is missing, the mode switch did not run.  If `image_mode_entered` is present
but `batch_response_seen` is still missing, the remaining hypothesis is the
historical UI-flake noted in
[`LIVE_VERIFICATION_v0.7.0.md`](https://github.com/ffroliva/gflow-cli/blob/develop/docs/LIVE_VERIFICATION_v0.7.0.md#open-follow-ups-not-blocking-v070)
(transient overlay swallowed the arrow-forward click).

**Two extra artifact file names worth searching for in the out dir** when the
mode switch itself fails: `diag_mode_switch_miss.json` (crop-icon dropdown
trigger not found — a structural DOM signature; this probe writes no
screenshot) and `debug_no_image_tab.png` (Image tab missing inside the open
dropdown).

Pipe `--verbose` output through `grep` (POSIX) or `Select-String` (PowerShell) to
filter:

```bash
export PYTHONUTF8=1
uv run gflow --verbose image t2i "prompt" --profile <name> --out tmp/debug 2>&1 |
  tee tmp/debug/run.log |
  grep -E 'batch_response|aspect_ratio|prompt_submitted|error_unhandled'
```

```powershell
# PowerShell
$env:PYTHONUTF8 = "1"
uv run gflow --verbose image t2i "prompt" --profile <name> --out tmp\debug 2>&1 |
  Tee-Object tmp\debug\run.log |
  Select-String 'batch_response|aspect_ratio|prompt_submitted|error_unhandled'
```

## Automatic incident bundles

Since v0.43.0, relevant operational failures automatically write a **private
incident bundle** (`GFLOW_CLI_INCIDENT_CAPTURE`, default `true` — see
[CONFIGURATION § GFLOW_CLI_INCIDENT_CAPTURE](CONFIGURATION.md#gflow_cli_incident_capture)).
The human error output prints the bundle path; `--json` carries it as the
`error.incident` object; remote surfaces (MCP/HTTP/worker) receive only an
opaque `{id, capture_status}`.

An error of type `https://gflow-cli.dev/errors/unknown` means gflow could not
classify the exception. By default the CLI and MCP outputs report the exception
class, the privacy-safe crash signature, and the incident bundle reference (local
bundle path on CLI; opaque `{id, capture_status}` on MCP) when one was written —
never the raw exception message, which may contain tokens or signed URLs. Run
`gflow feedback` (or MCP `gflow_feedback`) to draft a bug report from the bundle
without running the command again; with no bundle, report the signature instead. Only enable `GFLOW_CLI_DEBUG_TRACEBACK=1` for
local debugging, and remember that re-running a generation command repeats the
generation and may spend quota again. Check the project in Flow before repeating
a generation whose billing status is uncertain.

### Layout

The directory name embeds the **incident id** (`<correlation-id>-<fingerprint>`,
the same value in `manifest.json`'s `incident_id` and the CLI's `incident`
object) between the UTC timestamp and a collision-resistant random suffix:

```text
<GFLOW_CLI_HOME>/incidents/<YYYY-MM-DD>/<UTC-stamp>-<incident-id>-<rand>/
├── manifest.json             # allowlisted facts: version/env, error class + exit
│                             # code + retryable, safe crash fingerprint, sanitized
│                             # route, phase, artifact classifications, HAR state
│                             # and suppression count
├── ui.json                   # structural DOM only: Material-Symbol ligatures,
│                             # signal booleans, tag counts, viewport/scroll,
│                             # bounded overlay geometry — never raw text/HTML
├── network.json              # last ≤100 responses/failures: method, host
│                             # category, canonical route, status, duration
├── browser.json              # last ≤100 console warn/error + ≤50 page errors —
│                             # class/category + length only, never message text
├── report.md                 # pre-filled Markdown bug report: version/platform,
│                             # error class + exit code, artifact pointers — fill
│                             # in "What I was doing" and attach when filing
├── sensitive/screenshot.png  # UI-state failures only — REVIEW BEFORE SHARING
└── .pending                  # present only while a capture is still staging
```

`manifest.json` is written last and marks the bundle complete; a directory
with only `.pending` is a crash leftover and is pruned automatically after
24 h. Retention keeps at most 50 complete bundles / 250 MiB (oldest pruned
at command startup).

### What triggers a capture (and what never does)

Captured: `FlowAppError` (31), `FlowAgentUiError` (25),
`FlowHostMigratedError` (36), `UiModeUnavailableError` (28),
`UiSelectorDriftError` (23), `FlowAccountChooserError` (38),
`TransportTimeoutError` (9), `BrowserSessionClosedError` (15),
`WireFormatError` (7), `WafRejectionError` (10), `NetworkError` (6),
`MediaUploadRejectedError` (27, [#770](https://github.com/ffroliva/gflow-cli/issues/770)) and its
`UploadConsentRequiredError` (46, [#1496](https://github.com/ffroliva/gflow-cli/issues/1496)),
unexpected exceptions while a page is alive, and `ProfileLockedError` (11)
as a **metadata-only** bundle (no Chrome is launched; the local human output
also shows the recorded lock owner's PID/start-time evidence — advisory
only, the kernel lock stays authoritative and nothing is ever reclaimed).

Never captured: expected `ContentPolicyError`, ordinary `AuthExpiredError`,
`FlowAccessUnavailableError` (39), usage/config validation, cancellation (Ctrl-C).
`FlowAccessUnavailableError` is excluded **by falling through** rather than by a named
exclusion: it is a direct `GFlowError` subclass and is not in `_capture_triggers()`, so
`should_capture()` returns `False` on its generic-`GFlowError` arm. That is the wanted
answer — the account cannot open Flow (age, country, or a plan some features need), the
remediation is Google's eligibility page, and a
DOM dump of Flow's unavailable screen tells nobody anything. If Flow ever renames
`<flow-pinhole-unavailable-screen>` the class stops firing entirely and the failure
reverts to `UiSelectorDriftError` (23), which *is* captured — so the evidence path for
the case where we need evidence is already open. **That `AuthExpiredError` exclusion
now covers one more path than it used to:** since
[#756](https://github.com/ffroliva/gflow-cli/issues/756), landing on one of Flow's
OAuth/sign-in routes raises `AuthExpiredError` where it previously raised
`UiSelectorDriftError`, which *is* captured. The change is deliberate — the remediation
is `gflow auth login` either way, and a bundle there would put a DOM dump and a
full-page screenshot of a Google auth surface into the artifact users are prompted to
attach to issues. It is recorded here because swapping a class silently switches
capture off, which is exactly the trap `docs/PROJECT_STATUS.md` records. Successful commands write
nothing. At most 3 bundles per command; repeats of the same failure
fingerprint increment `suppressed_count` in the manifest instead.

Capture is **observation-only** (it never retries, navigates, or submits)
and best-effort: the original error, exit code, and traceback always win,
and a capture problem surfaces only as an `incident.capture_failed` log
event.

### Filing an issue from a bundle: `gflow feedback`

`gflow feedback` drafts a GitHub issue from the newest complete bundle, or from
`gflow feedback <incident-id>`. It prints a title, a Markdown body for copy-paste and a URL
that opens the repository's **Bug report** form, prefilled
(`https://github.com/ffroliva/gflow-cli/issues/new?template=bug_report.yml&title=...`, one
query parameter per text field: version, OS, command, expected vs actual, problem
details; GitHub does not prefill the form's dropdowns, so the Flow host is in the problem
details and the install method, surface and host are chosen in the form). It sends no incident data, starts no process for the draft and does not open a browser (as with any command, the weekly usage upload may run when telemetry is on and one is due): opening the URL
shows the form, where everything is reviewed and edited before anything is filed. `--json`
returns `{status, title, body, url}`; the MCP tool `gflow_feedback` returns the same draft
and has no parameter that files it. Both spend 0 credits and need no Flow account.

The draft carries allow-listed manifest fields only, and each value is checked against what
gflow itself writes, not only its shape: a closed enum (OS, provider, host, transport,
phase), an error class and problem type gflow defines (or a builtin exception class), a
command path from gflow's own command tree, the incident id format, a PEP 440 version. A
flag renders only if it is an option of that command; any other flag is dropped. A crash
fingerprint renders only if every frame names a gflow module and a function or class that
module defines, or an installed package. A value that fails its check renders `unknown`, so
a hand-edited manifest cannot carry a prompt, a path, an id or a name into the draft.

| Section | Fields |
|---|---|
| Environment | gflow-cli and Python versions, OS family, headless or headed, provider, the Flow host served (`labs`, `flow` or `unknown`) |
| Failure | the command path and its flag **names** (never values), transport, error class, problem type, exit code, retryable, phase, crash fingerprint, incident id and time |

The exception text never reaches the draft, redacted or not: it can hold a prompt, a local
path, a project or media id or a character name. Nor do artifacts: attach `ui.json`,
`network.json` or a screenshot only after reviewing them. The incident id is shown: it is a
local correlation id that names the bundle on this machine, not a project or media id.

| Exit | Meaning |
|---|---|
| 0 | Draft printed |
| 2 | The incident id is not 1-80 letters, digits, `_` or `-`; nothing was read |
| 11 | No complete bundle (or none with that id), or `<GFLOW_CLI_HOME>/incidents` is a link, which is not followed. The message names `GFLOW_CLI_INCIDENT_CAPTURE` |

Bundles written before `gflow feedback` existed have no `host` or `flags` field; they render the
host as `unknown` and say no flags were recorded.

### Escalation path

The automatic bundle answers "what state was Flow in?". When you need raw
payloads (wire-format surprises, WAF forensics), escalate explicitly to
[`GFLOW_CLI_HAR_PATH`](CONFIGURATION.md#gflow_cli_har_path) — the manifest's
`har_state` field records honestly whether that session's HAR demonstrably
finalized (`disabled` / `pending_flush` / `complete` / `possibly_incomplete`).
Raw HAR is never enabled or copied automatically.

### Assessing a bundle's quality

To score how *useful* a bundle is — not just that it exists —
`scripts/dev/incident_bundle_quality.py` grades any bundle directory against
the five diagnostic questions above plus completeness/fidelity/actionability,
with a hard privacy gate (any leaked identifier → grade F). Reusable on a
bundle a user emails you:

```bash
uv run python scripts/dev/incident_bundle_quality.py <bundle-dir> [known-secret ...]
```

It prints a scorecard (grade, per-question YES/NO/N/A, privacy verdict). The
live e2e benchmark (`tests/e2e/test_incident_quality_e2e.py`, credit-free)
enforces quality floors on real bundles so a regression that hollows out the
evidence is caught even though the artifacts still exist.

**It is an opt-in gate, not a CI one** — it needs `-m e2e` and
`GFLOW_CLI_E2E_PROFILE`, so nothing runs it on a pull request. And until #792 it
graded only bundles captured deliberately on a *healthy* page, which is how a bug
that hollowed out every **failure** bundle on the migrated host survived it. The
file now also drives a real failed generation and asserts the DOM capture is not
blank; run it before shipping anything that touches capture or page lifecycle.

### Worker / daemon correlation

In the worker daemon each task rebinds a per-task correlation id (`wk-<task_id>`),
so an incident bundle's id (`<correlation>-<fingerprint>`) is unique per task and
joinable to the queue row and the task's structured-log events — two tasks that
fail the same way no longer collide on one incident id.

## Inspecting Flow's live UI

When a selector breaks, the cheapest path is a DOM snapshot of the page
state at the moment of failure.

### 1. Browser DevTools (manual, free)
Open Flow in real Chrome → DevTools → Elements. Click the gen-settings
panel button (crop icon), then inspect the aspect-ratio tabs. Capture the
`role`, `aria-label`, and exact text content of each tab. Copy that into
the appropriate `_*_CANDIDATES` constant.

### 2. Chrome DevTools MCP (`mcp__chrome-devtools__*`)
Available in this session. Lets an agent drive a Chromium instance
programmatically — click, evaluate JS, take snapshots, list network
requests, run Lighthouse, etc. Useful when you want a snapshot saved
without manual copying. Caveats verified during the v0.7.0 work:
- Launches its own browser; it does NOT share your local `--profile` /
  Chrome user data. Authentication has to happen inside the MCP browser.
- `https://labs.google/fx/tools/flow` returns "quota exceeded, error code
  253" to unauthenticated probes (Flow rate-limits anonymous calls), then
  redirects to Google OAuth. Public marketing pages like `labs.google/fx`
  work fine.
- The accessibility tree (`take_snapshot`) is more reliable than the raw
  DOM for asserting tab labels.
- For authenticated UI inspection, prefer (4) [Playwright trace viewer]
  or ad-hoc DOM-dump instrumentation inside `UiAutomationTransport` —
  both reuse our existing logged-in profile without a parallel sign-in.

### 3. Firecrawl (`firecrawl-scrape` / `firecrawl-interact`)
Best for unauthenticated docs (e.g., Material Symbols icon names, third-
party API references). Not ideal for Flow itself — Flow requires a
logged-in Flow session that Firecrawl's hosted browser doesn't
share with your local profile.

### 4. Playwright trace viewer
For deep diagnosis of a single failed run, switch the transport to record
a Playwright trace, then open `playwright show-trace path/to.zip`. This is
not currently wired into `UiAutomationTransport`; add it ad-hoc when
diagnosing a specific failure and remove after.

## Selector cascades

Long-lived UI selectors should be a CASCADE of likely labels, not a
single match. Pattern:

```python
_ASPECT_TAB_CANDIDATES: dict[str, tuple[str, ...]] = {
    "1:1": ("1:1", "Square", "1×1", "1x1"),
    ...
}
```

For each CLI value, try each candidate with `:text-is(label)` (exact
match — avoids substring collisions like the v0.7.0 `1:1` regression).
First visible-and-clickable wins. Log:
- `matched_label=` when one wins (so you can see WHICH variant Flow is
  currently rendering — useful when triaging future drift).
- `candidates_tried=` on total failure (so the next debug pass knows
  what was attempted).

## Lifecycle & browser state

| Error class | Exit code | What it means | Recover by |
|---|---|---|---|
| `BrowserSessionClosedError` | 15 | Playwright page/context/browser was closed mid-call (translated from `TargetClosedError`) | Recreate `FlowApiClient` via `async with` |
| `RelaunchFailed` | 15 | The browser could not be relaunched for the refusal retry or a UI fallback; nothing was charged (`charged: "no"`) | Re-run; check that Chrome can start (see [BROWSER_MODES.md](BROWSER_MODES.md)) |
| `AuthExpiredError` | 3 | Session cookies no longer valid | `gflow auth login --profile <name>` |
| `AuthBrowserRejectedError` | 14 | Google's sign-in rejected the browser for advertising automation; only the `internal` strategy surfaces it | Install Google Chrome, then `gflow auth login --browser chrome` with the same `--profile`: the `chrome` strategy signs in again on a no-automation path |
| `AuthLoginTimeoutError` | 12 | User did not finish the OAuth flow in time | Run `gflow auth login` again; raise `GFLOW_CLI_AUTH_LOGIN_TIMEOUT` |
| `IdentityRecheckPendingError` | 12 | Login ended while Flow was still sending the account to `/about` because Google wants it to "Confirm it's you" (#902) | Run `gflow auth login` again, press the page's main button, and finish Google's check until the Flow app loads |
| `TransportTimeoutError` | 9 | A single API call exceeded its timeout | Retry; check Flow status. When `retryable` is `false` the submit was already clicked (#1010): check the project in Flow before re-running |
| `WafRejectionError` | 10 | reCAPTCHA / WAF blocked the request (`PUBLIC_ERROR_UNUSUAL_ACTIVITY`) | Stop on that profile — each rejected request can raise its score. Wait hours or switch profile; see [ACCOUNT_SAFETY § When Google does push back](ACCOUNT_SAFETY.md#when-google-does-push-back) |

For health probes from a worker process, use
`FlowApiClient.health_check()` — it returns `bool` and never raises.

## Reproducing image gen end-to-end

See [`LIVE_VERIFICATION_v0.7.0.md`](https://github.com/ffroliva/gflow-cli/blob/develop/docs/LIVE_VERIFICATION_v0.7.0.md) for the
canonical example. Short form:

```bash
export PYTHONUTF8=1          # Windows PowerShell: $env:PYTHONUTF8 = "1"
mkdir -p tmp/debug

uv run gflow --verbose image t2i "<prompt>" \
  --profile <your-profile-name> \
  --count 1 \
  --aspect <9:16|16:9|1:1|4:3|3:4|8:1|4:1|21:9|3:2|5:4|1:8|1:4|2:3|4:5> \
  --out tmp/debug
```

On PowerShell the flags are the same; only the line-continuation character differs
(a backtick instead of `\`), and `tmp\debug` may be spelled with backslashes.

## Test suite memory

The full smoke set (`-m "not e2e and not live"`) with `--cov=gflow_cli`
runs cleanly in a plain shell (~90 s on a developer laptop, ~700 tests).
Inside the **context-mode MCP sandbox**, coverage instrumentation crosses
the sandbox's memory ceiling and the MCP sidecar exits with
`Connection closed`. Workarounds when running inside MCP:
- Run dirs separately: `tests/api` → `tests/auth tests/cli` →
  `tests/features` → `tests --ignore=...` (everything else).
- Or drop `--cov` while iterating; re-enable for the final pass in a
  plain shell.

## Windows console encoding

PowerShell defaults to cp1252. Rich/structlog output that includes the
`●` glyph (used in `gflow auth` profile tables) will crash with
`UnicodeEncodeError`. Always export UTF-8 before `gflow` calls:

```powershell
$env:PYTHONUTF8 = "1"
```

Bash users on Git Bash / WSL inherit a UTF-8 locale and don't need this.

## WAF cadence

> Operating guidance for account risk as a whole — what the tool does to stay
> unremarkable, what it does not do, and what a 403 does and does not mean — is in
> [ACCOUNT_SAFETY.md](ACCOUNT_SAFETY.md). This section is the cadence evidence
> behind it.

Flow's WAF reacts to **cumulative submission cadence**, not individual
requests, and the rate tolerated after a refusal can be lower than the rate that
passed before it. None of the numbers below are limits Flow publishes; they are
observations from individual profiles.

Field data — one profile (labs.google, issue
[#241](https://github.com/ffroliva/gflow-cli/issues/241), 2026-07-05):

- 3-prompt multi-prompt runs spread 30–60 min apart all passed.
- A burst of ~14 image submissions in ~10 min ended in a **403**
  (`Flow returned 403; blocked by WAF or fingerprint check`,
  `PUBLIC_ERROR_UNUSUAL_ACTIVITY` — see
  [KNOWN_ISSUES § batchGenerateImages HTTP 403](KNOWN_ISSUES.md)).
- After ~30 min of cooldown on that profile, individually-paced calls
  (45–120 s apart) on the same profile and project passed 4/4.

Field data — one user-reported profile (`flow.google.com`, `gflow-cli 0.120.0`,
text-to-image, issue [#2284](https://github.com/ffroliva/gflow-cli/issues/2284),
2026-12-20 to 2026-12-21):

- Recovery after `PUBLIC_ERROR_UNUSUAL_ACTIVITY` (exit 10) took hours, not
  30–60 min: refused at 10:19:34 UTC, still refused at 12:54:51 UTC (**2 h 35**
  later), and accepted on a single-prompt, single-image probe at 13:55:09 UTC
  (**3 h 35** after the first refusal, 1 h after the second).
- A rate that passed before a refusal was refused after it: ~340–350 s spacing
  (about 5 submits per 30 min; the report calls it 4) passed 9 images (07:51–08:38 UTC) and 7 more before the
  8th submit (5th inside a 30-min window) was refused at 10:30:24 UTC. After
  a silence (reported as 3 h 33; the timestamps are 4 h 33 apart), one probe at
  15:03:12 UTC passed, 3 images ~5 min 45
  apart passed (15:03, 15:09, 15:15 UTC), and the 4th at 15:20:33 UTC (4 images
  inside 17 min) was refused.
- Working cadence reported since on that profile (a working data point, not a
  published limit): at least 600 s between submits, at most 2 per 30 min, at
  most 4 per hour, and at least 3 h 30 of silence followed by one single-image
  probe after a refusal.

Practical guidance:

- **Pace multi-prompt runs — escalate only when needed.** All multi-prompt
  image paths (`image batch`, `image t2i --prompts-file` / `--stdin` /
  multiple prompts, `gflow run` image batches) apply a small random
  0.5–1.5 s pause between submissions by default — enough to break a
  perfectly uniform burst signature without wasting wall-clock. If runs
  start returning 403s, widen with `--jitter 10-30` or
  `GFLOW_CLI_JITTER_RANGE` ([CONFIGURATION § GFLOW_CLI_JITTER_RANGE](CONFIGURATION.md#gflow_cli_jitter_range)),
  then dial back once the score decays. `--jitter 0` disables pacing.
- **Wait for recovery after a refusal, then send one small probe.** Recovery
  time varies and has been measured to take hours (2 h 35–3 h 35 on one
  user-reported profile, ~30 min on another). Wait before retrying, send **one**
  small probe first, and resume at a lower rate than before the refusal.
- **Account for the single internal retry on `direct_http`.** When Flow refuses
  a direct submit as `PUBLIC_ERROR_UNUSUAL_ACTIVITY` with no generation record,
  gflow retries it **once** from a fresh browser process (`headless` under
  `auto` or `headless`, `headed` under `headed`; direct `image upscale` under
  `auto` retries `headed`), so one refused direct run that ends with
  `retryable: false` has sent **two** rejected submits. There is **no setting to
  disable this single retry** on `direct_http` (`GFLOW_CLI_TRANSPORT=ui_automation`
  switches off direct HTTP altogether and drives Flow's UI instead, where a
  refused submit is not retried).
- **Reuse a project.** Repeated project churn (`project.createProject` calls
  between generations) adds to the bot-like signature. For repeated
  single-prompt runs (`t2i`, `i2i`), pass `--project` to reuse a standing
  project. Multi-prompt runs already create only **one** shared project per
  run (never one per prompt), and `t2i` / `gflow run` take `--project` to
  create none.

## Common failure modes

See [`KNOWN_ISSUES.md`](KNOWN_ISSUES.md) for the canonical list and
remediations. The most-hit categories:
- **Flow UI drift** → selector cascade needs a new candidate
  ([selector-cascades](#selector-cascades))
- **Session expiry on a long-running worker** → use `health_check()`
  + recreate on `BrowserSessionClosedError`
- **reCAPTCHA score too low** (generation, *not* sign-in) → must use real Chrome
  (`--browser chrome`). Sign-in is a separate question: the 2026-09-08 spike measured
  `navigator.webdriver`, not the binary, as what Google's sign-in rejects.

## See also

- [`KNOWN_ISSUES.md`](KNOWN_ISSUES.md) — canonical bug list
- [`AUTHENTICATION.md`](AUTHENTICATION.md) — sign-in flow details
- [`DEVELOPMENT.md`](DEVELOPMENT.md) — branching, PRs, quality gates
- [`USAGE.md`](USAGE.md) — CLI surface
- [`LIVE_VERIFICATION_v0.7.0.md`](https://github.com/ffroliva/gflow-cli/blob/develop/docs/LIVE_VERIFICATION_v0.7.0.md) —
  per-release end-to-end evidence
- `/gflow:known-issues` — surface open known issues from the CLI
- `/gflow:check` — local quality gate (lint, format, types, tests)
