# Plan: deterministic upscale refusal contract (PR A)

Goal: every `PUBLIC_ERROR_UNUSUAL_ACTIVITY` raise site on the submit, retry and upscale paths
builds its `WafRejectionError` in one place, and the error's `charged` / `next_action` agree
with its remediation hint. Scenarios: [SCENARIO.md](SCENARIO.md).

Builds on PR #1563, which first mapped the export refusal to `WafRejectionError`.

## Tasks

- [x] 1. `src/gflow_cli/api/refusal.py`: `unusual_activity_refusal()` (one hint per
      `charged` / `next_action` pair, one cooldown text) and `upscale_refusal()` (per-scale and
      per-RPC outcome). Tests: `tests/api/test_refusal.py`.
- [x] 2. `waf_refusal_final()` reads `next_action: wait` (was `none`). Test updated in
      `tests/test_errors.py`.
- [x] 3. `_mc_common._submit_refusal` uses `unusual_activity_refusal()`: `no` / `wait`, so its
      fields agree with its hint.
- [x] 4. `migrated_video_upscale._export_refusal_listener` uses `upscale_refusal()` and logs
      `upscale.refused`. Tests: per scale and RPC in `tests/api/test_migrated_video_upscale.py`.
- [x] 5. `migrated_upscale._sprcad_b64` maps the `SPrCad` refusal per resolution. Tests in
      `tests/api/test_migrated_upscale.py`.
- [x] 6. CHANGELOG `### Changed`; `docs/ERRORS.md`, `docs/MCP.md`, `docs/BROWSER_MODES.md` and
      their `website/docs/` mirrors.
- [x] 7. E2E (`e2e_auth`, $0): `tests/features/upscale_refusal_contract.feature`, bound from
      `tests/e2e/test_upscale_refusal_contract_bdd.py`. The positive control with no
      interception first on clip A, then `p0UkFb` fulfilled in the browser with a refusal
      frame on clip B. 1080p only; the balance was unchanged.
- [x] 7b. Both upscales close Flow's bonus-credit promo (#1557's handler, moved to
      `_mc_common.promo_dismissed`); the e2e found it covering the download button.
- [ ] 8. `/gflow:check`, two independent reviews, council review, SonarCloud gate.

## Out of scope (follow-ups)

PR B: retire a refused page (#1568); direct-path `jwpduf` error frame (delivered by #1569). PR C: timeout and wrong bytes on
free scales read `no` / `retry` (delivered by #1571). PR D: `--json` on the upscale commands
(delivered by #1572). Spikes: refusal scope
on `p0UkFb`, 720p/270p billing, 4K refusal billing (paid, needs the maintainer's approval).
