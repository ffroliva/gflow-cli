# Issue wave for v0.110.0

**Goal:** resolve the open issues below on `develop` and release them as v0.110.0.

**Selection.** Issues were triaged with `issue-assessment` on 2026-11-30 and ordered cheapest
first. Work that can be verified at zero Veo credits comes first; billed runs are limited to the
balance available on the e2e profiles. Issues that need no code are closed with evidence (an e2e
run or a cited audit), not skipped. Deferred after triage: #1604 (needs `/gflow:predict` on the
error envelope, 8-12 h), #1555 (needs measured debits on several plan tiers), #1459 and #1213
(billed verification on surfaces not ported to flow.google.com), #897 and #1352 (need a wire
spike first), #1266 (no user-facing change), #1412 (waiting on the reporter's log).

**Method.** Every task follows the project's lifecycle: a bug walks the Bug Lane
([`skills/issue-resolve/SKILL.md`](../../../../skills/issue-resolve/SKILL.md) § The Bug Lane), a
change to a transport, selector or schema is run through `/gflow:predict` first, and every change
is test-first (red, green, refactor). Each task is one pull request into `develop`, and a task is
done only when all of the following hold:

1. A failing test written before the fix and seen red for the right reason.
2. `/gflow:check` green on the branch.
3. The e2e test that covers the touched Flow surface run against a live profile, or the external
   blocker named. A change that touches no Flow surface says so.
4. Two independent reviews (`/code-review` and `ponytail-review`, xhigh) with each finding fixed or
   declined with a reason on the pull request.
5. SonarCloud green, CI green, merged to `develop`, issue closed.

Shared file note: every task adds a line under `## [Unreleased]` in `CHANGELOG.md`. Pull requests
are rebased on `develop` before merge; that conflict alone is not a dependency.

---

## Task 1: A zero balance reads as 0 credits, not a wire-format error (#1632)

**Files:** `src/gflow_cli/api/dto.py`, `src/gflow_cli/api/flow_wire.py`, the browser-side balance
read, `tests/api/test_dto.py` (or the module that tests `from_nzlxg`), `tests/e2e/` credits test.
**Tier:** complex (billing honesty: the credit cap reads this balance).

- [ ] Red: `from_nzlxg([None, 1, 2, 2, None, None, [1, 2]])` raises today; it must return 0.
- [ ] Keep refusing a frame that is not the measured shape (an empty list, a string at `[0]`, a
      negative number).
- [ ] A balance read failure reports `charged: no`.
- [ ] The credit cap refuses a billed submit on a zero balance with its own typed error.
- [ ] e2e: `gflow credits user --json` on a profile at 0 credits returns `credits: 0` (0 credits).

## Task 2: README tool-count test checks every count (#1627)

**Files:** `tests/mcp/test_readme_counts.py`.
**Tier:** mechanical.

- [ ] Red: a README whose comparison-table count differs from the hero row passes today.
- [ ] Check every tool count in `README.md` and `README.zh-CN.md`.
- [ ] No Flow surface.

## Task 3: The moved-account t2i e2e asserts the route it took (#1624)

**Files:** `tests/e2e/test_migrated_host_e2e.py`.
**Tier:** standard.

- [ ] Assert `direct.image_post` on the default transport and the composer event under
      `GFLOW_CLI_TRANSPORT=ui_automation`.
- [ ] e2e: run the test on a profile served flow.google.com, both transports (0 credits, image
      quota).

## Task 4: Chinese README follow-ups (#1511, Refs)

**Files:** `README.md`, `README.zh-CN.md`, `pyproject.toml`.
**Tier:** mechanical.

- [ ] The language switch points at the `main` branch copy.
- [ ] `[project.urls]` lists the Chinese README.
- [ ] Doc-link gates green. The issue stays open for the steps only the owner can take.

## Task 5: Film-library image recipe (#1533, PR #1625 by rayw-lab)

**Files:** `docs/FILM_IMAGE_RECIPE.md`, `docs/INDEX.md`, skill pointers, website mirror.
**Tier:** mechanical.

- [ ] Run the recipe once on Windows (one t2i, two i2i; 0 credits) and record the result on the PR.
- [ ] Reviews; merge with the contributor's authorship kept.

## Task 6: Quieter successful auth status on flow.google.com (#1400)

**Files:** `src/gflow_cli/auth/verification.py`, its tests.
**Tier:** mechanical.

- [ ] A successful flow.google.com fallback logs at info, not warning.
- [ ] e2e: `gflow auth status` on a flow.google.com profile (0 credits); close #1400 citing the
      reporter's confirmation and this run.

## Task 7: The nightly drift check watches the video model picker (#622)

**Files:** `src/gflow_cli/flow_selectors/registry.py`, the surface resolver,
`tests/flow_selectors/test_registry.py`, `tests/e2e/test_migrated_selector_drift_e2e.py`.
**Tier:** standard.

- [ ] `/gflow:predict` (light) before code.
- [ ] Register the picker trigger and one entry per video model matcher; the drift run opens the
      picker before grading and clicks nothing that bills.
- [ ] e2e: the drift test on a live profile (0 credits).

## Task 8: `character rm` on flow.google.com moves the character to Trash (#1445)

**Files:** `src/gflow_cli/api/_flow_characters.py`, `src/gflow_cli/api/transports/migrated_character.py`,
`src/gflow_cli/cli_character.py`, the character list read, tests, `docs/` character pages.
**Tier:** complex (a destructive call on the user's account).

- [ ] `/gflow:predict` before code.
- [ ] Default: Trash (`rzMKMb`, archived), which is reversible. Permanent delete (`cz8Z4b`) answers
      `[]` whether or not the id existed, so it cannot report an outcome honestly.
- [ ] `character list` and `show` skip archived characters.
- [ ] Credit rayw-lab's request capture in the pull request.
- [ ] e2e: `e2e_character`, create with `--image` then `rm` (0 credits).

## Task 9: `gflow image upload` works on flow.google.com (#1200)

**Files:** `src/gflow_cli/cli_image.py`, the upload service, `src/gflow_cli/api/transports/direct_http/_images.py`,
`tests/mcp/test_cli_parity.py`, `docs/CAPABILITIES.md`, `docs/CONFIGURATION.md`.
**Tier:** complex (transport routing).

- [ ] `/gflow:predict` before code.
- [ ] Upload through the flow.google.com upload path; add `--project` and `--json`.
- [ ] MCP twin or a recorded exemption with its reason.
- [ ] e2e: an upload-only run (`e2e_image`, 0 credits), CLI and MCP if a twin exists.

## Task 10: Extend attaches a local `--ref` image (#1581, PR #1626 by rayw-lab)

**Files:** `src/gflow_cli/api/transports/_mc_mention.py`, tests, `CHANGELOG.md`.
**Tier:** complex (a selector shared by extend, r2v and i2i reference attach).

- [ ] `/gflow:predict` on the shared mention rules.
- [ ] Review the PR; add the CHANGELOG entry and any missing tests.
- [ ] e2e: the extend `e2e_auth` tests (0 credits) and one i2i with a local `--ref` (0 credits);
      one billed extend with `--ref` only if the balance allows.
- [ ] SonarCloud checked by a maintainer (fork PR); merge with authorship kept.

## Task 11: Close the issues already fixed, with evidence

**Issues:** #1343 (fixed by #1345), #1244 (fixed by #1348), #884 (shipped in v0.107.0), #1499
(items 1-4 landed; item 5 has no behaviour gain), #796 (fixed by #793/#797), #730 (reachable parts
fixed; the rest sits on the labs UI, which no profile here can reach).
**Tier:** mechanical.

- [ ] #1244: run `test_e2e_a_disabled_extend_item_is_a_typed_refusal_not_a_timeout` on a profile
      at 0 credits.
- [ ] #884: run the zero-cost case of `tests/e2e/test_video_extend_mcp_e2e.py`.
- [ ] Each closing comment cites the commit, the test and the run.

## Task 12: Release v0.110.0

**Depends on:** Tasks 1-11.
**Tier:** complex.

- [ ] `/gflow:release` end to end: changelog, check, live-verify with
      `docs/LIVE_VERIFICATION_v0.110.0.md` (every unverified item names its blocker or issue),
      doc-review, signed tag, PyPI, merge-commit pull request to `main`, back-merge.
