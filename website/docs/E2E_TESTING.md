---
description: "How gflow-cli tests against the live Google Flow API: the layered strategy, the cost of each end-to-end marker, how to run each layer and how to add tests."
---

# E2E Testing Strategy

`gflow-cli` tests the real Google Flow API by necessity — the project drives a
live browser session and there is no publicly-documented mock API. This document
explains the layered testing strategy, how to run each layer, what it costs, and
how to extend it.

---

## Layer model

Rather than a flat test pyramid, gflow-cli uses a **Cost–Risk Matrix** with five
layers. The dominant constraint is not developer time or CI compute but
**external credit burn + API fragility**.

```
Layer 0 — Static Analysis     ruff · pyright · detect-secrets
Layer 1 — Unit Tests           pure logic, no I/O
Layer 2 — Integration Tests    real Provider plumbing, mocked HTTP/browser
Layer 3 — Smoke Tests          image gen only — ZERO credits, golden path (post-release)
Layer 4 — Full E2E Tests       real Veo credits (video only), all strategies (pre-release gate)
```

**Only Layers 3 and 4 ever hit the real Flow API.**

### Principle: error paths must be free

Any test that covers an error response (HTTP 401, timeout, missing profile,
malformed payload) should live at Layer 1 or 2. Never spend a real credit to
assert that an error is returned. The canonical example: `C5` (transport timeout
budget) was moved from the e2e suite to `tests/api/transports/test_transport_timeout.py`
because it patches all I/O — no browser, no credits.

---

## Markers

Every test file in `tests/e2e/` carries `pytest.mark.e2e`. The root `conftest.py`
enforces this automatically via `pytest_collection_modifyitems` even if a test
author forgets the `pytestmark` declaration.

Tests in `tests/smoke/` carry `pytest.mark.smoke`.

Installed-surface tests that use synthetic local data and never contact Flow may
carry a cost sub-marker. Local-media tests must carry `pytest.mark.e2e_media`;
select them alone with `pytest -m e2e_media` (`pytest -m e2e` runs them too). For example, `tests/e2e/test_video_assemble_e2e.py` builds and installs
the wheel, then runs the CLI and MCP stdio tool against generated media files.
It needs no profile, browser or Flow credits.

### Cost sub-markers (Layer 4)

Each e2e test also carries **one or more cost sub-markers** so you can run
exactly the cost tier you can afford:

> **Image generation costs ZERO Flow credits.** Only video (Veo) spends credits.
> Images are limited by a **daily cap**, not billed — hitting it is a rate limit,
> not a charge. This table said "~1 Imagen credit" for years, which discouraged
> running tests that were always free; that stale claim is what left the #615
> `referenceEntity` guard unverified while it silently did nothing. Confirmed with
> the maintainer 2026-09-02.

| Marker | Credit cost | Typical wallclock | When to use |
|---|---|---|---|
| `e2e_auth` | 0 | < 30 s | auth/session/health-check — always safe to run |
| `e2e_telemetry` | 0 | < 60 s | usage telemetry against an installed wheel — zero credits, no browser, no Flow account |
| `e2e_update` | 0 | < 120 s | `gflow update` through real installers in tmp venvs (needs the network for index dependencies, keeps pip and uv caches under tmp) — zero credits, no browser, no Flow account |
| `e2e_config` | 0 | < 60 s | `gflow config` against an installed wheel — zero credits, no browser, no Flow account |
| `e2e_media` | 0 | < 120 s | Local media commands (`video assemble`, `video captions`) against an installed wheel on generated H264/AAC clips — zero credits, no browser, no Flow account |
| `e2e_tts` | 0 Flow credits; provider network use may apply | 1–5 min | Edge or Gemini narration through installed CLI/MCP, followed by local voiceover assembly (paid ElevenLabs narration is under `e2e_audio`) — no browser or Flow account |
| `e2e_audio` | 0 Flow credits; ~20 ElevenLabs credits per ElevenLabs test, Flow Music credits per Flow Music test, nothing for Openverse | 1–3 min | `gflow audio generate` of one sound through installed CLI/MCP, checked against the file and the manifest — opt in with `GFLOW_CLI_E2E_RUN_AUDIO=1`; the ElevenLabs tests also need `ELEVENLABS_API_KEY` (narration also `GFLOW_CLI_E2E_ELEVENLABS_VOICE`) and the sound tests `ffprobe` on `PATH` (checked before their paid request), the Flow Music test `GFLOW_CLI_E2E_FLOW_MUSIC_PROFILE`; the Openverse tests need only the network; no browser |
| `e2e_gemini` | 0 Flow credits; about 10 US cents on the Gemini key | 1–3 min | `--provider gemini` through installed CLI/MCP: t2i, an edit that continues the stored interaction, and a refused key — opt in with `GFLOW_CLI_E2E_RUN_GEMINI=1` and `GFLOW_CLI_GEMINI_MEDIA_API_KEY`; not run in CI, which has no paid key; no browser or Flow account |
| `e2e_image` | **0** (daily cap) | 30–120 s | text-to-image or image-to-image golden path |
| `e2e_batch` | **0** (daily cap) | 2–10 min | batch image generation |
| `e2e_video` | ~1 Veo | 1–10 min | text-to-video or image-to-video |
| `e2e_data` | (same as above); 0 for `test_catalog_aliases_e2e.py` | +0 s | DB persistence check — combined with image/video, or against a seeded catalog |

`e2e_data` is combined with `e2e_image` or `e2e_video` when its
data-layer assertions depend on a real generation having run first. It also marks
`test_catalog_aliases_e2e.py`, a $0 test that seeds the catalog itself. The marker
does not mean $0: `-m e2e_data` also selects tests that generate or download billed
media, so run the $0 test by its path (`pytest tests/e2e/test_catalog_aliases_e2e.py -m e2e`).

### Marker inheritance diagram

```
e2e ─┬─ e2e_auth      (auth/session, health check — zero credits)
     ├─ e2e_telemetry (usage telemetry against an installed wheel — zero credits)
     ├─ e2e_update    (gflow update in tmp venvs — zero credits)
     ├─ e2e_config    (gflow config in an installed wheel — zero credits)
     ├─ e2e_media     (local media commands — zero credits)
     ├─ e2e_tts       (network TTS providers; zero Flow credits)
     ├─ e2e_audio     (ElevenLabs, Flow Music or Openverse sounds; provider credits except Openverse, zero Flow credits)
     ├─ e2e_gemini    (Gemini API images; paid key, zero Flow credits, not in CI)
     ├─ e2e_data      (DB assertions without a generation marker; see above for which cost credits)
     ├─ e2e_image     (t2i, i2i — ZERO credits, daily cap only)
     │   └─ e2e_data  (+ DB assertions)
     ├─ e2e_batch     (batch t2i — ZERO credits, daily cap only)
     └─ e2e_video     (t2v, i2v — 1 Veo credit per test)
         └─ e2e_data  (+ DB assertions)
```

---

## BDD-bound e2e

A live test can be written as Gherkin. This is the required form for a bug whose
scenario can only happen in a browser — see
[`skills/issue-resolve/SKILL.md`](https://github.com/ffroliva/gflow-cli/blob/develop/skills/issue-resolve/SKILL.md) § The Bug Lane,
step 5. It needs **no new machinery**: pytest-bdd (already a dependency) converts every
Gherkin tag into a pytest marker, so a tagged scenario is filtered by the same
`addopts` and selected by the same `-m <tier>` as a hand-written e2e test.

**The three moving parts:**

```gherkin
# tests/features/landing_state_diagnosis.feature
@e2e @e2e_auth                                   # ← tags become pytest markers
Feature: A known landing state is named, never reported as selector drift
  Scenario: the labs gallery is answered with a NextAuth sign-in error
    Given the labs Flow gallery URL
    When Flow answers it with a NextAuth sign-in error page
    Then the failure says the session is signed out
    And the failure does not blame the New project anchor
```

```python
# tests/e2e/test_landing_state_diagnosis_bdd.py
from pytest_bdd import given, scenarios, then, when

scenarios("../features/landing_state_diagnosis.feature")
# step defs here; tests/e2e/conftest.py fixtures (e2e_profile_dir, …) apply
```

**Feature-level tags propagate to every scenario** — measured on pytest-bdd 8.1, not
assumed: a scenario carrying no tags of its own was still selected by `-m e2e_auth` from
its Feature's tags. So tag the Feature once; per-scenario tags are for narrowing a single
scenario to a different tier (an `@e2e_video` case inside an otherwise `@e2e_auth`
feature), not for repeating the feature's own.

| Rule | Why |
|---|---|
| Feature file stays in `tests/features/` | one home for Gherkin; the guard scans one directory |
| Step module lives in `tests/e2e/` | inherits `tests/e2e/conftest.py` — profile gating, `e2e_env`, `skip_on_migrated_host` |
| `@e2e` **plus** a cost tier | a bare `@e2e` cannot be selected by `-m e2e_auth`, so the nightly canary never runs it |
| One feature file, one binding module | bound from two modules, every scenario runs twice |

**Enforced offline** by `tests/features/test_e2e_binding_guard.py` (no browser, normal
CI), in four directions: an `@e2e` feature with no binder under `tests/e2e/` fails; so
does one with no cost tier; so does the dangerous inverse — a feature bound from
`tests/e2e/` but left untagged, which carries no `e2e` marker, escapes `addopts`, and
makes hosted CI try to drive Chrome; and so does a feature bound from **both**
directories, whose scenarios would run twice.

> **What this does and does not prove.** The guard proves the test **exists and is
> wired**, and runs anywhere. Proving it **passes** needs a warm profile and a real
> browser — that is the nightly canary's job (`scripts/canary/`), on a machine that has
> one. Hosted CI cannot run the live tiers and never could.

**Two worked examples, deliberately different in kind:**

| Feature | Binder | What only a browser could prove |
|---|---|---|
| `landing_state_diagnosis.feature` | `test_landing_state_diagnosis_bdd.py` | Flow's hop to `/about` is a **client-side** redirect, so `goto` returns before it runs (#639). A mocked page whose `url` the test assigns cannot fail that way |
| `click_attribution.feature` | `test_click_attribution_bdd.py` | Playwright's **actionability** gate — visible, stable, receives-events, enabled (#776). Each scenario breaks a different one *for real*: a stacked `div` that intercepts pointers, and a CSS animation that never lets the box settle while visibility and the hit test stay healthy |

Both are route-intercepted and cost **$0** — real Chromium, `page.route(...).fulfill(...)`,
no Google, no profile, no credits. That combination is what makes a browser-only scenario
cheap enough to be non-negotiable: if a scenario needs a browser, the answer is an e2e
test, not a mocked proxy — the Bug Lane's step 5.

---

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `GFLOW_CLI_E2E_PROFILE` | *(unset)* | Master gate: name of a logged-in Chromium profile. **Required for Layers 3–4.** |
| `GFLOW_CLI_E2E_PROJECT` | *(unset)* | An existing Flow project id on that profile. Tests that need a project read it; several skip without it. In `tests/e2e/test_mcp_wait_false_bdd.py` it is optional: set, the completing `wait=false` job generates into it instead of creating a project (the run prints which, with `-s`); the mid-job close scenario always creates one. The same file's zero-cost scenario checks the `wait` description in `tools/list` against `tests/mcp/_wait_contract.py` (#481). |
| `GFLOW_CLI_E2E_CHARACTER_MEDIA_ID` | *(unset)* | Existing character image media id used by `tests/e2e/test_worker_log_signed_link_e2e.py` (#2276). With `GFLOW_CLI_E2E_PROFILE` and the image's `GFLOW_CLI_E2E_PROJECT`, it measures whether a failed real-host download leaks the signed link in the character warning. Zero credits; skips when unset. |
| `GFLOW_CLI_E2E_UNCAPTIONED_PROJECT` | *(unset)* | A Flow project id on that profile whose catalog holds an image without a caption (an image generated on the UI route), recent enough for Flow's frame picker to list it and among the 200 newest images of the profile. Read by the uncaptioned scenario of `tests/e2e/test_migrated_i2v_uuid_frames_bdd.py` (#2280); zero credits, the submit is aborted. |
| `GFLOW_CLI_E2E_RUN_TELEMETRY_UPLOAD` | `"0"` | Set to `"1"` to run the usage telemetry upload e2e against the live Cloudflare endpoint (requires `CLOUDFLARE_ACCOUNT_ID`, an endpoint checkout, and `npx wrangler`). |
| `GFLOW_CLI_E2E_TELEMETRY_ENDPOINT_DIR` | `C:\development\github\gflow-telemetry-endpoint` | Path to a local `gflow-telemetry-endpoint` checkout for `tests/e2e/test_telemetry_upload_e2e.py` (used by `test_410_stops_the_client_for_good` and live D1 queries). If the directory or `npx wrangler` is absent, `test_410_stops_the_client_for_good` skips. |
| `GFLOW_CLI_E2E_RUN_VIDEO` | `"0"` | Set to `"1"` to include video generation in the data-layer e2e run. Video is opt-in because Veo credits are the most expensive. With `1`, a skip that names a missing fixture variable (profile, project, source media, character, cast, storage URI) or a missing profile directory is reported as a **failure**: a skip exits 0 and reads as a pass. Skips for account capabilities, opt-ins and missing local catalog data stay skips. |
| `GFLOW_CLI_E2E_MAX_CREDITS` | `60` | Credit cap the paid `video edit --count` tests send; a higher quote is refused before submit (exit 45). |
| `GFLOW_CLI_E2E_VIDEO_ASPECT` | `"landscape"` | Aspect ratio for video e2e: `landscape` or `portrait`. |
| `GFLOW_CLI_E2E_VIDEO_MODEL` | `"veo-lite"` | Video model for the chain and transport i2v tests: a Veo 3.1 alias such as `veo-lite` (chains refuse Omni models). |
| `GFLOW_CLI_E2E_VIDEO_DURATION` | `"4"` | Seconds of video to generate in i2v tests (minimum credit unit). |
| `GFLOW_CLI_E2E_RUN_REFUSAL` | `"0"` | Set to `"1"` to run the migrated refusal e2e (`e2e_image`): one image submit goes out with its reCAPTCHA token corrupted so Flow refuses it, proving the refusal is reported as `WafRejectionError`. Zero credits, but a refused token can raise the profile's WAF score for hours, so run it **alone** and on a probe profile, never before other image tests in the same session. |
| `GFLOW_CLI_E2E_RUN_DROPDOWN` | `"0"` | Set to `"1"` to run the MCP dropdown-ratio e2e (#1967, `e2e_image`) on a profile served Flow's aspect dropdown; other accounts refuse the ratio before submit. Zero credits. |
| `GFLOW_CLI_E2E_RUN_CONSENT` | `"0"` | Set to `"1"` to run the upload consent e2e (#1496, `e2e_auth`, `tests/e2e/test_upload_consent_e2e.py`): with Flow's video consent key set to `"false"` an upload exits 46, then `gflow auth accept-upload-terms` records it and a second upload leaves the page. Zero credits (every upload request is aborted); needs `GFLOW_CLI_E2E_PROJECT` and `ffmpeg`. Opt-in because it changes the profile's consent; it restores the original value. |
| `GFLOW_CLI_E2E_RUN_SLOW_LINK` | `"0"` | Set to `"1"` to run the slow-link project-create e2e (#1037, `e2e_auth`, `tests/e2e/test_project_create_slow_link_e2e.py`): it holds back Flow's create reply and checks that gflow returns the project it made, or exits 7 (not retryable) when it cannot tell. Zero credits; opt-in because each test leaves one empty project (`e2e-1037-*`, one untitled) and there is no delete route. |
| `GFLOW_CLI_E2E_ZERO_BALANCE` | `"0"` | Set to `"1"` only on a profile whose Veo balance is exactly 0 to run the zero-balance credits e2e (#1632, `e2e_auth`, `tests/e2e/test_credits_mcp_e2e.py`): `gflow_get_credits` must report `credits: 0` on the direct and browser reads, and the pre-submit balance check must refuse with exit 37 before sending. Reads only, zero credits; opt-in because it fails on any funded profile. |
| `GFLOW_CLI_E2E_RUN_ENTITY_PROV` | `"0"` | Set to `"1"` to run the entity-provenance e2e (#402) — asserts a generation Flow actually accepted records its `entity_ids` / `entity_names` in `operations.metadata_json`. Opt-in because it drives a real browser generation (no credit cost — images are free). |
| `GFLOW_CLI_E2E_BATCH_MANIFEST` | `test_assets/sample_batch.tsv` | TSV manifest for the batch image e2e. |
| `GFLOW_CLI_E2E_BATCH_JITTER` | `"1"` | Set to `"0"` to disable inter-request jitter in batch tests. |
| `GFLOW_CLI_E2E_RPC_IMAGE` | *(unset)* | Path to an image you own, for `tests/e2e/test_migrated_rpc_readback_bdd.py` (#1009: a lost reply body is read back). Unset, that test **skips**. It creates one project, renames it and uploads this file; it spends no credits and no quota. |
| `GFLOW_CLI_E2E_PROMPT` | *(safe default)* | Prompt override for the smoke test. |
| `GFLOW_CLI_E2E_STALE_PROFILES` | *(unset)* | Comma-separated profiles whose session has **lapsed** (the credits read lands on a Google sign-in page, exit 3). Used by the session-renewal e2e (`e2e_auth`): index 0 drives `gflow_get_credits(refresh=true)`, index 1 drives `gflow credits user --refresh`, and index 2 drives `gflow auth renew`. Each is consumed by its first successful renewal, because a renewed session stays fresh for a while. A test whose profile is fresh **skips**; it never passes on a read that needed no renewal. `GFLOW_CLI_E2E_PROFILE` must also be set. |
| `GFLOW_CLI_E2E_ABOUT_PROFILE` | *(unset)* | A profile Flow holds at its public `/about` page (see [KNOWN_ISSUES](KNOWN_ISSUES.md)). `tests/e2e/test_auth_renew_e2e.py` asserts that `gflow auth renew` does **not** report it renewed. It skips if the profile reads a balance. |

---

## Run commands

### Layer 0–2 (free — run on every commit)

```bash
# All fast tests; excludes e2e, smoke, and live
uv run pytest -m "not e2e and not smoke and not live" -q --cov=gflow_cli
```

### Layer 3 — Smoke

> **Requires a real authenticated profile.** Smoke tests will skip automatically
> if `GFLOW_CLI_E2E_PROFILE` is not set or the named profile directory does not
> exist. They cannot be run in CI or any sandbox environment — a live Google
> Flow session on a workstation or server with a headed browser is required.

```bash
export GFLOW_CLI_E2E_PROFILE=<profile-name>

# All smoke tests (includes the golden-path image test — zero credits)
uv run pytest -m smoke -v

# Zero-credit only — account persistence check, no generation
uv run pytest -m smoke tests/smoke/test_profile_account_smoke.py -v
```

| Smoke test | Credits | Notes |
|---|---|---|
| `test_real_flow.py` | **0** (daily cap) | Full golden path; use `GFLOW_CLI_E2E_PROMPT` to override the prompt |
| `test_profile_account_smoke.py` | **0** | Auth verification only; backfills `.gflow_account` for pre-v0.10 profiles |

### Layer 4 — Cost-stratified e2e runs

```bash
export GFLOW_CLI_E2E_PROFILE=<profile-name>

# Zero-credit sanity check (auth, health, DB not-found)
uv run pytest -m "e2e_auth or (e2e and e2e_data and not e2e_image and not e2e_video)" -v

# Cheapest live generation: single image only
uv run pytest -m "e2e_image and not e2e_batch" -v

# Add batch (zero credits; consumes more of the daily image cap — see sample_batch.tsv for row count)
uv run pytest -m "e2e_image" -v

# Add video (1 Veo credit per test)
GFLOW_CLI_E2E_RUN_VIDEO=1 uv run pytest -m "e2e_video" -v

# Full regression (everything)
GFLOW_CLI_E2E_RUN_VIDEO=1 uv run pytest -m e2e -v
```

### Pre-release gate (develop → main)

```bash
export GFLOW_CLI_E2E_PROFILE=<profile-name>
GFLOW_CLI_E2E_RUN_VIDEO=1 uv run pytest -m e2e -v -p no:cov
```

See [DEVELOPMENT.md § E2e gate](DEVELOPMENT.md#e2e-gate-before-merging-develop-main).

---

## Nightly canary (#502)

Between releases the live tiers are invisible, so Flow-side drift (cohort flaps,
selector renames, auth rot) surfaces ad-hoc during feature work instead of on a
schedule. The canary closes that gap.

It runs **locally, not in hosted CI** — the live tiers need a real authenticated
Chrome profile, and Google bot-detection plus reCAPTCHA make hosted auth
infeasible. Results are published to a single **rolling issue**; the canary never
opens new ones (issue spam trains red-blindness) and **gates nothing** (a gate on
a machine that might be off is self-DoS).

### Four states

| State | Meaning | Action |
|---|---|---|
| `GREEN` | every selected $0 tier passed | none |
| `RED` | auth healthy, a $0 tier failed | **real drift or regression** — triage |
| `AUTH-EXPIRED` | session rot (expected) | `gflow auth login` |
| `DEFERRED` | nothing conclusive ran | fix the profile / config — says nothing about Flow |

Splitting the last two out of `RED` is the point: `RED` must always mean "code or
Flow drifted", never "please re-login" or "you had Chrome open". The classifier is
a pure function with all four states covered in
`tests/scripts/test_canary_classify.py`.

**Rot vs. drift is decided by a second probe, not by error names.** When a tier
fails for a reason other than a profile precondition, the canary re-runs
`gflow auth status`. Session still valid ⇒ the failure is
drift (`RED`); session now dead ⇒ genuine rot (`AUTH-EXPIRED`). An exit 11 from
`gflow auth status` (a held profile lock or another configuration error) is no verdict
either way: before the run it makes the run `DEFERRED`, after it the run stays `RED`. The first live run
proved why this matters: an `AuthExpiredError` on `project.createProject`
*looked* exactly like session rot, but the session verified clean seconds later —
so it was a real divergence between two auth surfaces, and a name-matching
classifier would have buried it. The extra probe costs up to ~2 min and only runs after a
failure.

> The route is `labs.google/fx/api/trpc/project.createProject` — the NextAuth
> **cookie** surface — not the aisandbox Bearer path. #561 originally recorded it
> as an `uploadImage` failure because the failing test is named for an upload;
> the traceback dies one line earlier, on the project-creation call. Corrected
> here so the next reader does not re-investigate the wrong host.

`DEFERRED` covers every run that **exercised nothing**: a held `ProfileLease`, a
`ProfileEngineDowngradeError` (profile written by a newer Chromium than the bundled
engine), a refused `--pull`, or a run where every selected test skipped. All fail
before reaching Flow, so none can evidence drift. Failures are judged per test from the
JUnit: a run is `DEFERRED` only when every failing test stopped at a precondition, and any
other failure makes it a verdict about Flow, with the precondition tests listed apart under
**Not run (profile precondition)**. Only a `GREEN`, or a `RED` with no precondition test,
updates the failure streak; a locked test is missing from the fingerprint, so comparing would
reset the count and call an unchanged red new.

Two subtleties, both found by council review and both regression-tested:

- **A precondition is matched on the raised exception, never a substring.** Two
  `e2e_auth` tests mention `ProfileLockedError` in ordinary source — one in an
  assertion message, one in a comment — and pytest echoes the failing function's
  source into its traceback. Substring matching therefore published a genuine
  regression in those tests as `DEFERRED`, the one label that says "ignore me".
- **A green run that executed nothing is not green.** pytest exits 0 when every
  test skips, and every e2e test skips on a missing profile directory. `GREEN`
  requires `passed > 0`.

Because the issue carries a last-updated timestamp, a machine that was off is
*visibly stale* — unlike a lingering green commit status, which lies. A stale title
while `Get-ScheduledTaskInfo gflow-canary` shows recent runs with a non-zero
`LastTaskResult` means the canary itself broke before publishing. A clone that lost
its `.git` reports `DEFERRED` ("not a git checkout"), and the `gh` calls name the
repository, so a broken checkout cannot silence the report. Re-cloning (then `uv sync`,
since the task runs the clone's `.venv`) is the remedy, and it is safe: the canary's history
(streak state, RED evidence, RPC archive) lives in `~/.gflow-canary/`, outside the checkout.
A clone set up before this location existed keeps that history in its `tmp/`
(`canary-state.json`, `canary-red-*.xml`, `rpc-inventory/`); move those into
`~/.gflow-canary/` once, before re-cloning. A `--dry-run` writes nothing there.

**A RED preserves its own evidence, logs included.** The run's JUnit is copied to
`~/.gflow-canary/canary-red-<stamp>.xml` (the live one is overwritten nightly), and pytest runs
with `-o junit_logging=all` so that copy carries the captured structlog output, not
just a traceback. This is not optional detail: the canary's failures reproduce only
unattended, so whatever the run does not record cannot be recovered afterwards. For
an auth 401 the deciding line is `client.context_cookie_state` — the #222
diagnostic, which reports whether the launched browser context actually loaded the
Flow session cookie. That single boolean separates "the browser never got the
cookie" from "the session was genuinely refused"; without it a 401 traceback is the
same shape either way. The copy stays **local** — it carries raw tracebacks and
profile paths, which the sanitization contract keeps off the public issue.

**A pytest that crashes may write no JUnit.** A native crash of the test process (on
Windows, exit `0xC0000005`, an access violation) can end the session before pytest writes its
result, so the run has no counts. When pytest exits non-zero with no failing test recorded, the
**Reason:** names the exit code, and a RED keeps the run's output, which holds pytest's
faulthandler traceback, as `~/.gflow-canary/canary-red-<stamp>.log` (beside the `.xml` when
one was written). Such a RED records no failing test, so like AUTH-EXPIRED and DEFERRED it
leaves the streak state untouched: the next run still compares its failing set with the last
run that recorded one.

### Scope

`-m "e2e_auth or canary"`, $0. `e2e_auth` never mints a reCAPTCHA token, so the
`canary` marker adds a pinned **image probe**: one plain `image t2i`, one
`image generate --ref <local file>` (image-to-image), and one MCP
`gflow_generate_image`. That is three images a night against the account's daily image
cap and zero credits, and it exercises the headless reCAPTCHA mint and the direct
request that every generation depends on. A probe failure is a `RED` like any other.
`tests/scripts/test_canary_selection.py` pins the list, so adding a test to it is a
deliberate edit. Whatever `--markers` says, the runner appends
`and not (e2e_video or e2e_batch or e2e_character or smoke)`, so a test tagged `e2e_auth`
beside a credit tier is never selected, and it drops `GFLOW_CLI_E2E_RUN_VIDEO` from the
run's environment. The tier is capped at 95 minutes (the scheduled task's limit is two
hours, so a capped run still publishes). A run that reaches the cap reports no counts, and
its **Reason:** says it was stopped. Every other generation test (`e2e_image`,
`e2e_video`, `smoke`) stays **strictly manual** via `/gflow:live-verify`: no unattended
credit spend on a personal account.

### Run it

```bash
# dry run — executes for real, prints the payload, touches nothing on GitHub
uv run python scripts/canary/run_canary.py --profile <name> --dry-run
```

Generation markers (`e2e_image`, `e2e_video`, `e2e_batch`, `e2e_character`,
`smoke`) are **refused outright** in `--markers` — the canary never runs a whole
generation tier unattended. (Only `e2e_video` spends credits; the image tiers are
refused because 100+ tests would exhaust the daily image cap, not because they bill.)
The three-image `canary` probe above is the only generation it runs. Run the rest
manually via `/gflow:live-verify`.

### Schedule it

```powershell
.\scripts\canary\register_task.ps1 -CanaryProfile <name> -Issue <n> `
    -RepoRoot C:\path\to\dedicated\clone -Project <project-id>
```

`-Project` runs the pinned project tests in a separate short run; the main tier never gets it.
The pinned list currently contains `tests/e2e/test_data_sync_captions_e2e.py` and runs with
`GFLOW_CLI_E2E_PROJECT` set. The main tier continues to report project-gated tests as skipped
when they need a project. The id is machine-local configuration, held only in the scheduled task's
arguments (`(Get-ScheduledTask gflow-canary).Actions.Arguments`), because project ids are
account data and are not committed. When no project is given, each canary comment lists
the tests that skipped for want of one under
**Skipped (no `GFLOW_CLI_E2E_PROJECT`; register with `-Project`):**, so a task registered
without it is visible rather than a bare skip count (#1904). The captions test fails, rather
than skips, when the project it is given lists no named media or Flow returns its listing
incomplete.

Point `-RepoRoot` at a **dedicated clone**, never your working tree: the runner's
`--pull` refuses a dirty checkout rather than resetting over uncommitted work, and
reports that refusal as `DEFERRED` rather than exiting silently. `--pull` also
re-syncs dependencies and installs the synced Playwright's Chromium build
(`playwright install chromium`, a no-op when already present, capped at 4 minutes),
after any self-reexec so the step runs once with the pulled runner and Playwright. A
sync or browser-install failure reports `DEFERRED`, so a lockfile or Playwright bump on
`develop` cannot masquerade as a `RED`.

Publishing uses your already-authenticated local `gh` — **no new secrets or
tokens**. Published content is sanitized for a public repo: SHA, pass/fail
counts, duration, failure class, and failing test *names*, plus the `RPC-DRIFT`
section's Flow build label, RPC ids and counts — never raw logs, profile paths,
prompts, URLs, or anything else from the served JavaScript.

## RPC drift check (#1218)

Every canary comment ends with an `RPC-DRIFT` section. It checks that each id in
[FLOW_WIRE_RPCS.md](https://github.com/ffroliva/gflow-cli/blob/develop/docs/FLOW_WIRE_RPCS.md) is still in the JavaScript flow.google.com serves.
It fetches the public shell with **no cookies and no browser**, swaps the shell's
`/_/js/` module list for the four feature modules, and looks for each id as a quoted
literal. No RPC is sent, so billed submits are covered at $0. It needs no profile, so it
runs on `AUTH-EXPIRED` and `DEFERRED` nights too. It never changes the run's state or
title.

| Outcome | Meaning | Action |
|---|---|---|
| `OK` | every catalogued id is present. An id found only in the shell's base bundle is listed as "not in the feature modules", never as gone | none |
| `ID-GONE` | the bundle parsed (it holds descriptors) and catalogued ids are missing from it, even if all of them are | the named ids are missing from the four modules. First load a project page (the spike's `--page` arm) to rule out an id that moved to another module; if it is still absent, it was renamed or removed: update its row |
| `MODULES-CHANGED` | the feature-module bundle answered 404 | the feature module names moved; relearn them from a project page (the spike's `--page` arm). Says nothing about any single id |
| `PARSE-CHANGED` | the bundle answered 200 with no `{<key>:"<id>",…}` descriptor. The key is a minified name the check learns from where the catalogued ids sit (build `20261110.00_p0` renamed it `Xa` to `Wa`), so only a change of shape reads here: the 20260929 build held its ids in a constructor, `new _.Gx("<id>",…)`, which this check does not parse | the bundle format changed; the descriptor pattern needs re-deriving ([#1223 spike](https://github.com/ffroliva/gflow-cli/blob/develop/docs/superpowers/spikes/2026-11-10-rpc-descriptor-churn.md)). Never reads as `OK` |
| `INCONCLUSIVE` | nothing was measured: offline, a shell or bundle HTTP error other than a bundle 404 (429, 5xx), a redirect to a page without the app, no build label, a catalog that lost rows or has no `live` row, or the 120 s budget ran out | none; says nothing about Flow |

One renamed module cannot pass for a missing id. On 2026-11-10 the server answered the
four modules plus one unknown name with HTTP 404 for the whole bundle, not a bundle
with that module left out, so any module rename reads `MODULES-CHANGED`.

**Per-build archive (S3, #1223).** On the first real nightly run that sees a build label,
the check writes `~/.gflow-canary/rpc-inventory/<build>.json`: the build's full
descriptor id list, the modules used, and the ids added and removed since the previous
first-seen build. The comment carries the same diff. The archive is local and lives
outside the checkout, so re-cloning the canary never deletes it.
Only `OK` and `ID-GONE` runs are archived and an existing build's file is never
overwritten, so a module-rename night leaves no file and its date is in the canary
comments. A failed write is named in the section's reason. A `--dry-run` and a standalone
`rpc_drift.py` run show the diff but write nothing, so they cannot use up a new build's diff
before a published comment reports it. A hand-run `run_canary.py --issue N` is a real run:
it archives the build and publishes the diff to that issue itself. Only rows whose `Status` is `live` (any case) are checked.

Run it alone, $0, writing nothing: `uv run python scripts/canary/rpc_drift.py`. The
comment publishes only the build label, ids and counts, and an error by its class name.

## Selector drift check (#563, moved to the canary in #1083)

The canary answers *"does gflow still work on the maintainer's cohort?"*; the drift check
answers *"which Flow DOM selector moved?"*. It grades the structured selector inventory in
`gflow_cli.flow_selectors` against a live editor: **$0**, never submits, never selects a
model.

**Where it runs.** `tests/e2e/test_migrated_selector_drift_e2e.py` (`e2e_auth`) grades the
registry's `migrated_editor` surface (flow.google.com) with the probe's own `resolve` and
report, so the nightly canary runs it with every other `$0` tier. Give the canary a project
the profile owns: `run_canary.py --project <id>` (or `register_task.ps1 -Project <id>`);
without one the test skips.

It also grades the settings pane's video model picker entry by entry (#622), with the
driver's own matchers. To read the picker it briefly switches the pane to Video mode when
it was in Image mode and restores it; it clicks no model, closes the menu with Escape, and
compares the settings label before and after on every path, so the selection is
unchanged. An unreadable picker fails as `migrated.model_menu.picker` and a label that
changed (a failed restore) as `migrated.model_menu.restore`. Quality, the `[Lower Priority]`
tier, and any picker model from one day before its date in `model_catalog.RETIRES_ON` are
optional: their absence is not drift. Only `[Lower Priority]`, matched by its tag, may
match several entries; any other entry matching two is ambiguous, as the driver refuses it.

**Why it moved.** It used to run from `.github/workflows/selector-probe.yml` against the
labs.google editor with one NextAuth cookie. labs answers 308 to flow.google.com for every
account we hold, so that workflow exited 2 ("no recognizable editor") on every run from
2026-08-21 until it was retired, about two months in which nothing watched for drift
(#1083). Running it in GitHub would now need a full Google session in repository secrets;
the canary already holds a warm profile on the maintainer's machine.

### Reading the report

| Grade | Meaning | Action |
|---|---|---|
| `ok` / `FALLBACK[n]` | the selector resolved (a later candidate held for `FALLBACK`) | none; a FALLBACK says how far the page drifted |
| `n/a` | a mode-scoped entry is absent on the arm Flow served (e.g. the agent-only composer's anchor on a classic account) | none |
| `DRIFT` / `AMBIGUOUS` | the selector matched nothing, or more than one element where one is expected | the canary turns RED and names the key; re-derive that selector and edit the registry |

`scripts/probe/run_probe.py` still holds `resolve` and `render_report`; its labs `editor`
surface is kept for an account that is served labs, which none of ours is today.

---

## File map

```
tests/
├── conftest.py                           # install_log_capture; auto-marker hook
├── smoke/
│   ├── test_real_flow.py                 # [smoke] golden path, ZERO credits
│   └── test_profile_account_smoke.py     # [smoke] profile account persistence — 0 credits
└── e2e/
    ├── conftest.py                       # e2e_profile_dir, e2e_nosession_profile,
    │                                     #   e2e_env (shared fixtures)
    ├── test_auth_verification_e2e.py     # [e2e, e2e_auth]
    ├── test_migrated_selector_drift_e2e.py # [e2e, e2e_auth] registry vs flow.google.com — 0 credits
    ├── test_auth_renew_e2e.py            # [e2e, e2e_auth] `gflow auth renew` leaf — 0 credits
    ├── test_credits_refresh_e2e.py       # [e2e, e2e_auth] `--refresh` on CLI + MCP — 0 credits
    ├── test_credits_wire_bdd.py          # [e2e, e2e_auth] credits read with no browser, fallback (#1229) — 0 credits
    ├── test_transports_e2e.py            # [e2e, e2e_{auth,image,batch,video}]
    ├── test_image_batch_e2e.py           # [e2e, e2e_batch]
    ├── test_video_t2v_e2e.py             # [e2e, e2e_video]
    ├── test_incident_quality_e2e.py      # [e2e, e2e_auth] incident-bundle quality benchmark — 0 credits
    ├── test_retired_labs_route_diagnosis_e2e.py  # [e2e, e2e_auth] #875 — 0 credits, no project fixture
    └── test_data_layer_e2e.py            # [e2e, e2e_{image,video,data}]
```

### When an account cannot reach Flow at all (`/about`)

`tests/e2e/conftest.py` carries a `pytest_runtest_makereport` hook that reports an
e2e failure as a **SKIP** when it was caused by Flow serving its public `/about`
landing. That is a missing precondition — the account cannot reach Flow, so no
browser-driving test can exercise anything — and it is *account-scoped*, not a
product failure. Measured 2026-09-20: `gflow project create` succeeded on two
profiles and failed only on the canary's in the same minute (#888).

It is a hook rather than a decorator because the affected tests fail in three
different shapes — a subprocess exit code, an in-process raise, and an MCP result
dict — and `skip_on_migrated_host` can only catch the second.

Two constraints keep it from becoming a way to hide regressions:

- **It matches a marker we emit ourselves**, from `raise_if_known_landing`, never
  anything Flow says. `tests/test_about_landing_guard.py` asserts that marker
  against the real raise site and lives *outside* `tests/e2e/` on purpose — the
  root conftest auto-marks that directory `e2e`, so a tripwire placed beside the
  guard would be deselected in ordinary CI, which is exactly when it must fire.
- **It covers the `public` landing kind only.** It deliberately does not catch
  `AuthExpiredError` from the `signin` kind: two transports tests fail that way and
  are left red, because silencing them would suppress the signal an e2e exists to
  raise.

### Diagnosing a surface Flow has retired

`test_retired_labs_route_diagnosis_e2e.py` (marker `e2e_auth`, **0 credits**,
one read-only GET) guards what gflow *says* when a labs tRPC route answers
`404 "Flow RPCs have been deprecated and disabled"` — that it names the retired
route instead of telling the user to check a payload that is fine, simplify a
prompt that does not exist, or file a bug for a condition Flow documents in the
body being classified (#875).

It is the rare case where the offline test genuinely cannot substitute. The unit
tests in `tests/api/test_client_errors.py` feed the classifier a *captured* body;
they stay green if Flow changes the wording, un-retires the route, or switches to
401, while the user-facing diagnosis silently goes wrong again.

Two deliberate choices make it runnable on any profile in the nightly canary:

- **No project fixture.** The route is retired before any project lookup, so the
  diagnosis is project-independent and a syntactically valid id suffices.
- **It skips rather than passes** when the account is still served the labs tRPC
  API, because a silent green would let a cohort change retire the test without
  anyone noticing — the `skip_on_migrated_host` failure mode in reverse.

Verified by falsification on 2026-09-20: with detection disabled it fails with
the pre-fix message verbatim, so it is a guard rather than a test that can only pass.

### Incident-bundle quality benchmark

`test_incident_quality_e2e.py` (marker `e2e_auth`, **0 credits**) is not a
generation test — it drives a real UI-state failure plus real two-process
profile contention and **grades the resulting incident bundles' diagnostic
quality**, asserting hard floors so a regression that hollows out the captured
evidence (empty journals, hosts all reduced to `other`, a null command, a
leaked identifier) fails CI even though the artifacts still exist. It reuses the
standalone scorer `scripts/dev/incident_bundle_quality.py` (also runnable on any
field bundle a user emails), which is unit-covered offline by
`tests/scripts/test_incident_bundle_quality.py`. See
[DEBUGGING § Assessing a bundle's quality](DEBUGGING.md#assessing-a-bundles-quality).

### Smoke test inventory

| File | Credits | What it verifies |
|------|---------|-----------------|
| `test_real_flow.py` | **0** | Golden path: open Flow, submit prompt, save PNG, check dimensions |
| `test_profile_account_smoke.py` | 0 | `.gflow_account` file present + valid email; `list_profiles()` surfaces `google_account`; `gflow auth list --json` includes the field |

> **Real environment required.** Both smoke tests require a profile that has been
> authenticated with `gflow auth login` against real Google Flow. They cannot run in
> a sandbox, CI, or any environment without a live Google session.
> Set `GFLOW_CLI_E2E_PROFILE=<name>` to the name of a logged-in profile before running.
> See [AUTHENTICATION.md § Session storage](AUTHENTICATION.md#session-storage) for
> where profile directories live on each OS.

Tests that were previously misclassified as e2e:

| Test | Old location | New location | Why moved |
|---|---|---|---|
| `test_transport_raises_timeout_error_when_io_hangs` (C5) | `test_transports_e2e.py` | `tests/api/transports/test_transport_timeout.py` | Fully mocked — no browser, no credits |

---

## Shared fixtures

All fixtures live in `tests/e2e/conftest.py` unless noted.

| Fixture | Description |
|---|---|
| `e2e_profile_dir` | Resolves `GFLOW_CLI_E2E_PROFILE` → `Path`. Skips if unset or absent. Use in all tests that need a live authenticated session. |
| `e2e_nosession_profile` | Creates a fresh UUID-named empty profile dir inside gflow home. For testing the "no session" path without spending credits. Tears down in `finally` with Windows-lock delay. |
| `e2e_env` | Builds an isolated subprocess environment: temp SQLite DB + temp output dir + active profile. Use for tests that drive `gflow` via subprocess. It sets no log level or format, so the child logs at the CLI's default, WARNING, unless the developer's environment says otherwise. A test that reads INFO events from the child's stderr adds `"GFLOW_CLI_LOG_LEVEL": "INFO"` and `"GFLOW_CLI_LOG_FORMAT": "json"` to its env. `tests/test_e2e_log_level.py` checks the common form, a module that splits the child's stderr into lines and reads their `"event"` (#1332). |
| `install_log_capture` | *(in `tests/conftest.py`)* Installs a fresh `structlog.LogCapture` + `merge_contextvars`. Use instead of defining a local `log_capture` fixture. |

---

## Cost minimization patterns

1. **Single model, minimum parameters** — always use `--model narwhal`, `--count 1`
   for image tests; `--model veo-lite`, `--count 1` and no `--duration` for video (omitting it keeps the editor's current length, which is not always the shortest; where the account shows a duration control, `--duration 4` is cheapest. a test about one model's own behaviour pins that model instead, and a test about a model Flow retires skips from that date with `until_retired`, #1375).
2. **Video is always opt-in** — `GFLOW_CLI_E2E_RUN_VIDEO` defaults to `"0"`. A
   developer running `pytest -m e2e` will not burn Veo credits by accident.
3. **Shared project for batch** — `--same-project` (always-on in the batch runner)
   shares one project across all rows. One project creation instead of N.
4. **HAR replay for error paths** — do not spend a live credit to assert that a
   4xx response is handled correctly. Use Playwright's HAR replay (see roadmap).
5. **`e2e_data` is free if generation succeeded** — the DB assertions in
   `test_data_layer_e2e.py` add zero additional credits on top of the generation.
6. **`e2e_auth` tests are always free** — run them before anything else to verify
   the profile is still valid before committing to credit-spending tests.

---

## Isolation

Every e2e test that writes output or touches a database uses an isolated
environment:

- **Output files** → `tmp_path` (pytest-managed, auto-cleaned)
- **SQLite database** → `tmp_path / "gflow.db"` via `e2e_env` fixture
- **Empty profile** → UUID-named dir inside gflow home via `e2e_nosession_profile`
- **Authenticated profile** → read-only borrow via `e2e_profile_dir`; tests must
  never write to the real profile directory

**No parallel execution with `-n`.** Chrome refuses two persistent contexts on
the same `user-data-dir`, and the cross-process `ProfileLease` now enforces
that fail-fast: a second test (or a leftover daemon/task) touching an
already-leased profile is rejected immediately with `ProfileLockedError`
(exit code 11) instead of racing Chrome into a corrupted profile. That's a
clean failure, not a crash — but it still means two e2e runs against the same
profile can't proceed concurrently. Always run e2e single-threaded against a
given profile.

---

## Roadmap: contract/replay layer (future)

The gap between Layer 2 (fully mocked) and Layer 4 (fully live) is wide.
A **Layer 3 contract layer** using Playwright HAR replay would close it:

1. **Record** real API responses once:
   ```python
   ctx = await browser.new_context(record_har={"path": "tests/contract/cassettes/t2i.har"})
   ```
2. **Commit** the HAR file. Sanitize: strip bearer tokens, signed URLs, reCAPTCHA
   tokens before committing (use the same redaction logic as `redact_metadata`).
3. **Replay** in CI without credentials:
   ```python
   ctx = await browser.new_context()
   await ctx.route_from_har("tests/contract/cassettes/t2i.har", not_found="fallback")
   ```

For the pure-HTTP transports (`BearerTransport`, `SapisidhashTransport`), use
`pytest-recording` (VCR.py) to record/replay HTTPX interactions.

**Benefits:** error-path tests move from "spend a credit" to "replay a 401
cassette". Transport contract drift is caught the next time cassettes are
regenerated. CI gains confidence that the API shape hasn't changed without
spending credits on every PR.

This work is tracked in the project backlog.

---

## Catalog sync on `flow.google.com` — `tests/e2e/test_data_sync_captions_e2e.py`

`gflow data sync --names` syncs captions and presence from each project's `Zzl0ze` listing
(#1815). The test reads one project's real listing, seeds an isolated catalog with nameless
rows plus one id Flow cannot list, and checks the captions, the ghost mark and a no-op second
run. Zero credits, no browser. It uses the same project variable as the migrated-host tests
and skips without it:

```bash
GFLOW_CLI_E2E_PROFILE=<profile> GFLOW_CLI_E2E_PROJECT=<project-uuid>     uv run pytest -m e2e_auth tests/e2e/test_data_sync_captions_e2e.py -v
```

## Settling lost jobs — `tests/e2e/test_reconcile_e2e.py`

`gflow reconcile` and `gflow_reconcile_task` settle a queued job from its project's `Zzl0ze` listing
(#1199). The test takes the newest finished clip and the newest image of the profile from its local
catalog, seeds an isolated queue with jobs that name them, and checks that they settle, that an
abandoned job keeps its state, and that a job naming an id Flow never issued stays unknown. Zero
credits, no browser. It skips when the catalog has no finished clip or no image:

```bash
GFLOW_CLI_E2E_PROFILE=<profile> uv run pytest -m e2e_auth tests/e2e/test_reconcile_e2e.py -v
```

## Migrated host (`flow.google.com`) — `tests/e2e/test_migrated_host_e2e.py`

Google is moving accounts onto `flow.google.com` (#639). Under the default
`GFLOW_CLI_FLOW_HOST=auto` every `video t2v` with an existing project runs on the
new host, on moved and unmoved accounts alike, so these tests hold for any
logged-in profile. They need a project id on that host:

```bash
GFLOW_CLI_E2E_PROFILE=<profile> GFLOW_CLI_E2E_PROJECT=<project-uuid> \
    uv run pytest -m e2e tests/e2e/test_migrated_host_e2e.py -v
```

| Test | Marker | Cost | Proves |
|---|---|---|---|
| `test_e2e_migrated_host_serves_this_account` | `e2e_auth` | 0 | a direct load of `flow.google.com/project/<id>` renders the migrated editor for this account |
| `test_e2e_kill_switch_keeps_exit_36_on_a_moved_account` | `e2e_auth` | 0 | `GFLOW_CLI_FLOW_HOST=labs.google` still yields the distinct exit 36 on a moved account (skips on an unmoved one) |
| `test_e2e_t2v_runs_on_flow_google_com_by_default` | `e2e_video` | 1 clip (12 credits measured) | `migrated.dispatch` → `submit_observed` → `result`, a real mp4 (`ftyp`), recorder-visible ids |

`GFLOW_CLI_E2E_FLOW_HOST` overrides the routing for the paid test (e.g.
`flow.google.com` to force it). `GFLOW_CLI_E2E_VIDEO_DURATION` is honoured when set,
but on the migrated t2v and i2v tests an unset value sends **no** duration, so the editor
keeps the length it currently holds. Cohorts whose settings pane shows no duration row for the default model
refuse a forced length with a $0 exit 11 (#650, #948).

`tests/e2e/test_video_t2v_e2e.py::test_t2v_on_flow_google_com_uploads_to_the_configured_storage_uri`
(`e2e_video`, 1 clip, `GFLOW_CLI_E2E_RUN_VIDEO=1`) also needs
`GFLOW_CLI_E2E_STORAGE_URI`. Point it at a bucket you control, for example
`s3://gflow-test/gflow/` on the local RustFS stack with `AWS_ENDPOINT_URL`,
`AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` exported. The test checks that a
flow.google.com clip lands in that bucket (#1003).

## See also

- [CONTRIBUTING.md § Test categories](https://github.com/ffroliva/gflow-cli/blob/develop/CONTRIBUTING.md#test-categories)
- [DEVELOPMENT.md § E2e gate](DEVELOPMENT.md#e2e-gate-before-merging-develop-main)
- [docs/DATA_LAYER.md](DATA_LAYER.md)
- [docs/ARCHITECTURE.md § Testing topology](ARCHITECTURE.md#testing-topology)
