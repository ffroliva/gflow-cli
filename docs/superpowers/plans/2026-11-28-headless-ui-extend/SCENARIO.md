# Scenario: headless by default for `video extend` on flow.google.com (#1554, first surface)

**Change.** Under the default browser visibility (`auto`), `gflow video extend` on an account
served flow.google.com launches Chrome **headless** instead of headed. The same applies to the
MCP twin (`gflow_extend_video`) and its queued worker path. An explicit `headed` or `headless`
setting still wins, and `GFLOW_CLI_TRANSPORT=ui_automation` keeps its documented meaning
(every request through Flow's UI, headed). Nothing about the extend itself changes: the page
still builds and mints its own `fZytfe`, and the route guard still judges it.

**Why extend first.** It is the only UI surface with a billed headless run measured
([spike, round 2](../../spikes/2026-11-28-direct-video-extend.md)): exit 0, Flow's quote read
headless and enforced by `--max-credits`, a valid mp4. The other UI surfaces in #1554 stay
headed until each is measured.

**Where visibility is decided today.** `plan_visibility` (`api/generation_route.py:368`)
returns headed under `auto` whenever a planned route is `Route.UI`. The extend callers
(`cli_video.py:2097` and `worker/daemon.py:853`) build `FlowApiClient` without a visibility,
and `_flow_session.py:449` defaults that to the UI route, so the result is headed.

## Coverage map

| Dimension | Active? | Why |
|---|---|---|
| D1 Auth & session | yes | a signed-out or re-verify profile must fail the same way headless; a headless launch cannot show a sign-in window |
| D2 WAF / reCAPTCHA | **yes, main risk** | the page mints in a headless browser that announces `HeadlessChrome`; one sample was accepted |
| D3 Selectors & locale | yes | the same selectors must hold headless (layout, occlusion, menu animation timing); locale unchanged |
| D4 Batch & resume | no | extend has no batch; `--resume-from` is the labs scene path, which stays headed |
| D5 Concurrency | light | one extend per profile lease; no pool change |
| D6 Data layer | light | the catalog row must be the same as a headed run's |
| D7 Errors & exit codes | yes | a headless-specific refusal must map to a typed exit, never a timeout |
| D8 Cross-platform | yes | the gain is largest on Linux without a display; macOS and Linux are unmeasured |
| D9 Transport | no | the transport is unchanged (UI); no new request |
| D10 Headless vs headed | **yes, the subject** | |
| D11 Input validation | yes | which extend inputs are measured headless (local source, `--ref`, durations) |
| D12 Observability | yes | the planned visibility must be visible in the result and the log |
| D13 MCP parity | yes | MCP direct and queued paths decide visibility in different code |

## Scenario table

| # | Dimension | Scenario | Severity | Expected behaviour | Test category |
|---|---|---|---|---|---|
| 1 | D10 | `auto`, extend an in-project clip on flow.google.com | High | launches headless; extend completes; `--json` reports `visibility: "headless"` | Unit (routing) + E2E live `e2e_video` |
| 2 | D10 | `--browser-visibility headed` / `GFLOW_CLI_BROWSER_VISIBILITY=headed` | High | headed, as today | Unit + E2E (headed row, needs a display) |
| 3 | D10 | `GFLOW_CLI_TRANSPORT=ui_automation` (the documented kill switch) | High | headed under `auto`, as documented in BROWSER_MODES | Unit |
| 4 | D10 | deprecated `GFLOW_CLI_HEADLESS=false` | Medium | resolves to `auto` (headless now), as BROWSER_MODES already states; `gflow doctor` still flags it | Unit |
| 5 | D10 | labs.google host (`extend_chain`, `--out-file`, `--scene`, `--resume-from`) | High | stays headed under `auto` (unmeasured, no account can reach labs) | Unit |
| 6 | D11 | local `--source-video` upload, headless | High | measured at $0 before inclusion (`test_e2e_local_upload_duration_and_ref_reach_the_submit_at_zero_cost` under `auto`); headed until then | E2E live `e2e_auth` |
| 7 | D11 | `--ref` image(s), headless | High | same $0 measurement as #6 | E2E live `e2e_auth` |
| 8 | D11 / D3 | `--duration` other than the default (slider driven headless) | Medium | the zero-cost e2e at 5 s passes under `auto` | E2E live `e2e_auth` |
| 9 | D2 | Flow refuses the page's submit as unusual activity in a headless page | **Critical** | typed exit naming reCAPTCHA, `charged` stated as measured (unbilled only if shown), never an automatic second `fZytfe` (the guard's one-billed-submit cap holds); remediation says to retry with `--browser-visibility headed` | Integration (fake page) + E2E refusal (`GFLOW_CLI_E2E_RUN_REFUSAL`, probe profile) |
| 10 | D2 | a profile with an elevated score refuses headless but not headed | High | as #9; no silent fallback to headed, because a headed relaunch would re-drive a billed submit | Integration |
| 11 | D3 | the disabled Extend item (#1334), headless | High | the same typed refusal (exit 37/35) before any click; the existing e2e row runs under `auto` where an account allows | E2E live `e2e_auth` (skips where Extend is enabled) |
| 12 | D3 / D7 | the credit quote under a cap, headless | **Critical** | Flow's quote is read and enforced (measured: `quoted_credits: 4` under `--max-credits 6`); an unreadable quote still fails closed with exit 45 | E2E live `e2e_auth` (`test_e2e_cli_a_zero_cap_is_exit_45_and_nothing_is_submitted` under `auto`) |
| 13 | D3 | an anchor misses only in headless (occlusion, menu not yet rendered) | High | exit 23 `UiSelectorDriftError`, never a 30 s generic timeout; the incident capture records the headless state | Integration + E2E zero-cost suite under `auto` |
| 14 | D1 | signed-out or Google re-verify profile, headless | High | the same typed auth error as headed (the `/about` landing check); no hung headless window waiting for a sign-in | E2E live `e2e_auth` |
| 15 | D7 | browser teardown warnings after a headless run (observed: `browser_teardown.context_close_error`) | Medium | exit code and result unchanged; warnings stay at warning level, not error | Integration |
| 16 | D12 | the `--json` result | Medium | gains `visibility` (and `route: "ui"`) like the direct shapes, so an agent can tell which launch ran | Unit |
| 17 | D12 | structlog | Low | the launch event carries the planned visibility and its reason (`auto` + measured UI surface) | Unit |
| 18 | D13 | MCP `gflow_extend_video`, `browser_visibility` omitted | High | headless, same as the CLI | Integration + E2E `test_video_extend_mcp_e2e.py` under `auto` |
| 19 | D13 | MCP `browser_visibility="headed"`, queued worker path | High | the payload key reaches `with_browser_visibility` (`worker/daemon.py:74`) and wins | Unit (codec round trip) |
| 20 | D13 | MCP tool docstring and `docs/MCP.md` | Medium | no claim that extend is headed; states the override | Doc review |
| 21 | D8 | Linux with no display server, `auto` | Medium | extend runs (today it cannot launch headed) | E2E (unmeasured; named in docs as unmeasured) |
| 22 | D8 | macOS | Medium | unmeasured; docs say so | — |
| 23 | D6 | the catalog row after a headless extend | Low | identical fields to a headed run | Integration |
| 24 | D10 | `--dry-run` | Low | no browser launches at all, as today | Unit |

## Must-cover before merge (Critical + High)

1. #1, #2, #3, #5: the routing rule. `auto` → headless only for the migrated extend; explicit
   settings and the kill switch win; labs stays headed.
2. #6, #7, #8: the input shapes included in the headless default, each backed by a $0 headless
   e2e run, or excluded (headed) until measured.
3. #9, #10: a headless reCAPTCHA refusal is typed, states `charged` truthfully, and is never
   retried automatically.
4. #11, #12, #13, #14: the existing zero-cost extend e2e suite passes under `auto`.
5. #18, #19: the MCP direct and queued paths decide visibility the same way as the CLI.
6. One billed `e2e_video` extend under `auto` (about 4 credits).

## Deferred (Medium + Low)

1. #15: teardown warnings after a headless run (track if they recur).
2. #21, #22: Linux and macOS measurements.
3. #16, #17: observability fields (should land with the change if small; otherwise a follow-up).
4. The remaining #1554 surfaces (r2v, edit, end-frame i2v, upscale 4K/720p/GIF, scene and
   character create, instructions, agent composer, media trash/restore, local `--ref` i2i,
   credit-capped video), each after its own headless measurement.

## Suggested BDD scenarios

Offline routing, bound from `tests/features/test_headless_ui_extend_steps.py`:

```gherkin
Feature: Browser visibility for video extend
  The visibility is planned before launch. Under the default, a measured UI surface runs
  headless; an explicit setting or the UI-transport kill switch wins.

  Scenario Outline: Extend on flow.google.com plans its launch visibility
    Given browser visibility "<setting>"
    And the transport setting "<transport>"
    When video extend is planned for a clip on flow.google.com
    Then the planned launch is "<launch>"

    Examples:
      | setting  | transport     | launch   |
      | auto     | direct_http   | headless |
      | headed   | direct_http   | headed   |
      | headless | direct_http   | headless |
      | auto     | ui_automation | headed   |

  Scenario: Extend on labs.google stays headed under the default
    Given browser visibility "auto"
    When video extend is planned for a clip on labs.google
    Then the planned launch is "headed"

  Scenario: The MCP queued path honours an explicit headed request
    Given an extend task queued with browser_visibility "headed"
    When the worker plans its launch
    Then the planned launch is "headed"
```

Live, bound from `tests/e2e/test_headless_ui_extend_bdd.py`:

```gherkin
@e2e
Feature: Headless video extend against Flow
  Only a live account can show that Flow's extend page works in a headless browser.

  @e2e_auth
  Scenario: The zero-cost extend contract holds headless
    Given browser visibility "auto"
    When I extend a clip with Flow's submit aborted by the route guard
    Then the guard saw one fZytfe for the clip's current workflow
    And the run reports visibility "headless"

  @e2e_video
  Scenario: A billed extend completes headless
    Given browser visibility "auto"
    When I extend a catalogued clip by 4 seconds
    Then the JSON result reports visibility "headless"
    And the written clip is 4 seconds longer than its source
```

## Known-issues cross-reference

- `KNOWN_ISSUES.md` reCAPTCHA entries: the headless browser announces `HeadlessChrome` and is
  not stealth (AGENTS.md § Browser use). Scenario #9 is the guard; the evidence is one accepted
  billed run and the direct-video spike's headless refusal rates for other submits.
- #1334 / #1244 (disabled Extend): unchanged by this change; scenario #11 re-runs it headless.
- #1352 (download returns the original clip): unrelated to visibility and unchanged here.
- The spike also found that a direct `fZytfe` is never made the clip's current version, which
  is why extend takes this route rather than a direct one.
