# Scenario: deterministic upscale refusal contract

Scope: what `gflow video upscale` and `gflow image upscale` (and their MCP twins) report when
Flow refuses an upscale or export with `PUBLIC_ERROR_UNUSUAL_ACTIVITY`, and how that answer
relates to the other upscale failures. The contract is expressed in the three agent-facing
fields every `GFlowError` carries: exit code, `charged`, `next_action`.

Before this change, a refusal on the video export RPCs (`p0UkFb`, `jwpduf`) on the menu path
and on the image upscale RPC (`SPrCad`) surfaced as `WireFormatError` (exit 7, `maybe` /
`reconcile`), and the shared submit helper `_mc_common._submit_refusal` raised
`WafRejectionError` with the class defaults (`maybe` / `retry`) while its hint stated that
nothing was charged.

## Target contract

| Failure | Exit | `charged` | `next_action` | Evidence |
|---|---|---|---|---|
| `UNUSUAL_ACTIVITY` on `p0UkFb`, 1080p | 10 | `no` | `wait` | 1080p export measured free (2026-10-07 menu, 2026-11-27 direct) |
| `UNUSUAL_ACTIVITY` on `p0UkFb`, 720p / 270p | 10 | `maybe` | `wait` | unmeasured: billing of these exports has not been observed |
| `UNUSUAL_ACTIVITY` on `p0UkFb`, 4K | 10 | `maybe` | `reconcile` | 4K bills on click; refusal billing unmeasured |
| `UNUSUAL_ACTIVITY` on `jwpduf` (any scale) | 10 | `maybe` | `reconcile` | the status poll runs after the export was accepted |
| `UNUSUAL_ACTIVITY` on `as29s` during an export (stored render) | 10 | per scale, as `p0UkFb` | per scale | a rendered clip sends no `p0UkFb` (#1570) |
| `UNUSUAL_ACTIVITY` on `SPrCad`, 2K image | 10 | `no` | `wait` | 2K image upscale measured free (e2e) |
| `UNUSUAL_ACTIVITY` on `SPrCad`, 4K image | 10 | `maybe` | `reconcile` | unmeasured; 4K is the paid tier |
| `UNUSUAL_ACTIVITY` on a generation submit (`_submit_refusal`) | 10 | `no` | `wait` | refused submit without a generation record is not billed (spike 2026-09-27, #1548) |
| Direct submit refused twice (`waf_final`) | 10 | `no` | `wait` (was `none`) | as above; the refusal decays with time |
| Scale not offered by Flow | 22 | `no` | `none` | unchanged (#1338) |
| Other export RPC error, timeout or wrong bytes, free scale (menu path) | 7 / 9 | `no` | `retry` | 1080p video and 2K image measured free (#1571) |
| Other export RPC error, timeout or wrong bytes, 4K | 7 / 9 | `maybe` | `reconcile` | 4K may bill; never retryable (#1571) |
| Other export RPC error, timeout or wrong bytes, 720p / 270p | 7 / 9 | `maybe` | class default (`reconcile` / `retry`) | billing unmeasured; the hint says so (#1571) |
| Any failure after the send, direct 1080p route | 7 / 9 | `maybe` | `reconcile` | the direct path never resends |

`retry_after` is never set: no cooldown has been measured, so no number is promised. The
remediation hint points at the cooldown section of `docs/ACCOUNT_SAFETY.md` and never
suggests switching profiles automatically.

## Coverage map

Active dimensions: D2 (WAF scoring: the refusal itself), D5 (page pool: a refused page is
returned to the pool), D7 (exit codes and Problem Details fields), D9 (transport routes:
direct, menu, fallback), D12 (log events), D13 (MCP and `serve` surfaces).

Skipped: D1 (no auth change), D3 (no selector change), D4 (upscale is not a batch), D6 (no
catalog write on a refusal), D8 (no paths), D10 (route choice is independent of
visibility), D11 (scale validation is unchanged).

## Scenario table

Axes: scale x route x failure stage x retry state x surface. Tag: **measured** (observed on
the live wire), **unmeasured** (inferred; a spike is filed).

| # | Dimension | Scale / route / stage / retry / surface | Severity | Expected behaviour | Tag | Test category |
|---|---|---|---|---|---|---|
| 1 | D2 D7 | 1080p / menu / `p0UkFb` reply / none / CLI | High | `WafRejectionError`, exit 10, `no` / `wait`; hint says nothing was charged and names the cooldown | refusal frame measured on submits; on `p0UkFb` unmeasured | Unit + E2E (`e2e_auth`, route-fulfilled) |
| 2 | D2 D7 | 720p, 270p / menu / `p0UkFb` / none / CLI | High | exit 10, `maybe` / `wait`; hint does not claim nothing was charged | unmeasured | Unit |
| 3 | D2 D7 | 4K / menu / `p0UkFb` / none / CLI | Critical | exit 10, `maybe` / `reconcile`; hint says check the project and balance before re-running; never "nothing was charged" | unmeasured | Unit |
| 4 | D2 D7 | any / menu / `jwpduf` reply / none / CLI | Critical | exit 10, `maybe` / `reconcile` | unmeasured | Unit |
| 5 | D7 | any / menu / `p0UkFb` other reason / none / CLI | Medium | `WireFormatError`, exit 7, unchanged | measured (#1014 era) | Unit (existing) |
| 6 | D9 D2 | 1080p / direct / `p0UkFb` / first attempt / CLI | High | `RefusedNotBilled`, retried once from a new headless process (unchanged) | measured on generation submits | Unit (existing) |
| 7 | D9 D2 D7 | 1080p / direct / `p0UkFb` / after retry / CLI | High | `waf_final`: exit 10, `no` / `wait` | measured on generation submits | Unit |
| 8 | D9 | 1080p / direct / `jwpduf` HTTP-200 error frame / after submit / CLI | High | today: waits the 600 s poll budget. Target: exit 10, `maybe` / `reconcile` | unmeasured | Deferred (PR B) |
| 9 | D9 | 1080p / fallback (direct `NotSent` -> menu) / `p0UkFb` / none / CLI | High | same as row 1 | unmeasured | Unit (row 1 covers the shared listener) |
| 10 | D2 D7 | 2K image / menu / `SPrCad` / none / CLI | High | exit 10, `no` / `wait` | unmeasured | Unit |
| 11 | D2 D7 | 4K image / menu / `SPrCad` / none / CLI | High | exit 10, `maybe` / `reconcile` | unmeasured | Unit |
| 12 | D2 D7 | n/a / submit / `_submit_refusal` / none / CLI | High | exit 10, `no` / `wait`; facts agree with the hint | measured | Unit |
| 13 | D13 | rows 1-4, 10-12 / MCP `gflow_upscale_video`, `gflow_upscale_image` | High | tool error carries the same `charged` / `next_action` (one error object, no adapter mapping) | n/a | Unit (existing MCP error mapping) |
| 14 | D13 | rows 1-4 / `gflow serve` | Medium | same as MCP (same server) | n/a | covered by row 13 |
| 15 | D5 | any / menu / refusal / page checked back into the pool | High | a refused page should be retired, not reused | measured (#1548: refusal sticks to the page) | Deferred (PR B) |
| 16 | D7 | free scale / menu / timeout or wrong bytes | Medium | `no` / `retry` | measured free (1080p) | Delivered (#1571) |
| 17 | D7 | any / CLI / no `--json` on upscale commands | Medium | agents cannot read `charged` / `next_action` from the CLI | n/a | Deferred (PR D) |
| 18 | D12 | rows 1-4, 10-11 | Low | `upscale.refused` log event with `rpc`, `scale`, `charged` | n/a | Unit |
| 20 | D9 | 1080p / menu / clip already rendered at 1080p | Medium | Flow sends no `p0UkFb` or `jwpduf`; it serves the stored file through `as29s`. A refusal on `as29s` there is not mapped and ends as the capture timeout | measured 2026-11-28 (no `p0UkFb`, identical bytes on two runs) | Deferred (PR B) |
| 21 | D3 | any / menu / Flow's bonus-credit promo over the clip editor | High | the promo (#1557) covers the download button; both upscales close it with the same handler as Create | measured 2026-11-28 (menu click timed out behind `g1-promo-dialog-backdrop`) | Unit + E2E |
| 19 | D7 | `GFLOW_CLI_EXIT_CODES=2` | Medium | refusal exit stays 10 (was 43 as `WireFormatError`) | n/a | Unit (existing exit-map tests) |

## Must-cover before merge (Critical + High)

1. Rows 1-4: the video export listener maps `UNUSUAL_ACTIVITY` per scale and RPC.
2. Rows 10-11: the image `SPrCad` listener maps it per resolution.
3. Rows 7, 12: `waf_final` and `_submit_refusal` facts agree with their hints.
4. One mapping function in `src/gflow_cli/api/refusal.py`; no raise site builds its own.
5. Row 1 as a $0 e2e: a positive control with a pass-through route first (clip A must send
   `p0UkFb` and write the file), then `p0UkFb` route-fulfilled at 1080p with a refusal frame
   on a second clip. Never 4K. Two clips are needed because a successful export renders the
   clip, after which Flow sends no `p0UkFb` for it (row 20).
6. CHANGELOG `### Changed`: exit 7 -> 10 (43 -> 10 under `GFLOW_CLI_EXIT_CODES=2`) and
   `waf_final` `next_action` `none` -> `wait`; `docs/ERRORS.md` updated.

## Deferred (follow-up PRs and spikes)

1. PR B: retire a refused page instead of returning it to the pool (row 15); direct-path
   `jwpduf` error frame (row 8); a refusal on `as29s` for an already-rendered export (row 20).
2. PR C: timeout and wrong bytes on free scales read `no` / `retry` (row 16), delivered by #1571.
3. PR D: `--json` on `gflow video upscale` and `gflow image upscale` (row 17).
4. Spike: scope of an export refusal (page, process, profile) on `p0UkFb`.
5. Spike: billing of the 720p and 270p exports on the wire.
6. Spike (paid, owner approval required): whether a refused 4K upscale is billed.

## Suggested BDD scenarios

```gherkin
@e2e @e2e_auth
Feature: Upscale refusal contract
  Scenario: A 1080p export whose p0UkFb reply is a refusal frame reads not charged, wait
    Given a clip whose 1080p export with no interception sends p0UkFb and writes the file
    When another clip's 1080p export has its p0UkFb reply replaced with a PUBLIC_ERROR_UNUSUAL_ACTIVITY frame
    Then gflow raises a WAF rejection with exit code 10
    And the refusal reads charged "no" and next_action "wait"
```

## Known-issues cross-reference

- KNOWN_ISSUES: `PUBLIC_ERROR_UNUSUAL_ACTIVITY` (WAF / reCAPTCHA). This change aligns the
  upscale surfaces with it; it does not change how often the refusal happens.
- `docs/ACCOUNT_SAFETY.md` cooldown: the single place the hint refers to.
