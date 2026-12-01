# Issue wave for v0.111.0

**Goal:** resolve the open issues below on `develop`, leaving it green and releasable as v0.111.0.
The release itself is a separate step.

**Selection.** Issues were triaged on 2026-11-30 after v0.110.0 and ordered cheapest first. Work
verifiable at zero Veo credits comes first. Profile state at triage: one profile reaches Flow at
a zero balance, one reaches Flow with 50 credits but is refused text-to-video as unusual activity,
and one reads its balance but cannot reach Flow (exit 39). Billed Veo verification is therefore
blocked for this wave and recorded as such. Deferred: #1541 (Turkish README, awaiting a
maintainer decision), #1379 (due only after 2026-12-05), and the billed items #1412, #1459, #1352.

**Method.** Every task follows the project's lifecycle: a bug walks the Bug Lane
([`skills/issue-resolve/SKILL.md`](../../../../skills/issue-resolve/SKILL.md) § The Bug Lane), a
change to a transport, selector or schema is run through `/gflow:predict` first, and every change
is test-first. Each task is one pull request into `develop`; external pull requests are reviewed,
verified and merged with credit to their authors. A task is done only when all of the following
hold:

1. A failing test written before the fix and seen red for the right reason.
2. `/gflow:check` green on the branch.
3. The e2e test that covers the touched Flow surface run against a live profile, or the external
   blocker named. A change that touches no Flow surface says so.
4. Two independent reviews (`/code-review` and `ponytail-review`, xhigh), each finding fixed or
   declined with a reason. Review loops stop after the third round; the rest is filed.
5. SonarCloud green (fork pull requests through a mirror branch), CI green, merged to `develop`,
   and a `CHANGELOG.md` entry under `## [Unreleased]`.

---

## Task 1: Close #987

Portable characters shipped in three slices; the pull request is closed with a closing comment.

## Task 2: Drift-probe hardening (#1643, external PR #1649)

- [ ] Review: picker open detection on `aria-expanded` or a mounted menu, a failed close keeps a
      good read, a failed read grades entries as not evaluated.
- [ ] e2e: the zero-credit selector-drift probe on a live profile.

## Task 3: A held profile is reported as unavailable, not signed out (#1640, external PR #1648)

- [ ] Review: the lease around the migrated-host fallback and the Playwright error mapping.
- [ ] e2e: `gflow auth status --json` while another Chrome holds the profile (0 credits).

## Task 4: Entity-only reference-to-video (#1213)

- [ ] `video r2v` accepts `--reference-entity` with no `--ref`; neither is exit 2.
- [ ] `video gen --reference-entity` resolves to r2v; routing table updated.
- [ ] e2e: entity-only r2v exists under `e2e_video`; the billed run is blocked (no funded profile).

## Task 5: Lifecycle log contract and surviving mutants (#1266)

- [ ] Pin the launch-diagnostic log fields that incidents and `gflow doctor` read.
- [ ] Record the remaining mutants as equivalent. No Flow surface is touched.

## Task 6: A late bonus-credit promo blocks clicks in the editor (#1641)

- [ ] Red: a promo that opens after the editor gate's dialog check is never closed.
- [ ] The gate installs a page-lifetime handler on the promo's close button (the #1557 anchor),
      once per page, and a scoped #1557 block does not remove it.
- [ ] e2e: `tests/e2e/test_video_extend_migrated_e2e.py` zero-credit cases on the affected profile.

## Task 7: Character removal moves to Trash (#1445, external PR #1646)

- [ ] Rebase, review, fix the failing check.
- [ ] e2e: remove a throwaway character at 0 credits and see it in Trash.

## Task 8: Spike: does a `[Lower Priority]` model generate at a zero balance? (#1639)

- [ ] On the zero-balance profile, check whether the model picker offers a `[Lower Priority]`
      entry; if it does, generate once by hand and record the quote and the balance after.
- [ ] Outcome recorded on the issue; a code change only if Flow accepts the submit at 0 credits.

## Task 9: Extend with a landscape local reference (#1581)

- [ ] After Task 6, run the extend e2e's project/landscape and upload cases on the affected
      profile; close #1581 citing #1626 if they pass.

## Task 10: `gflow image upload` on flow.google.com (#1200)

- [ ] `/gflow:predict` (CAUTION): reuse `DirectHttpTransport.upload_reference`, honour
      `--project` and `--json`, validate locally, map a Flow rejection to exit 27.
- [ ] The MCP exemption reason matches the new behaviour.
- [ ] e2e: a zero-credit upload on a live profile, and the returned id accepted by `--ref`.

## Task 11: Verification ledger for the release

- [ ] Start `docs/LIVE_VERIFICATION_v0.111.0.md` with the e2e and live evidence gathered above;
      every unverified item names its blocker or issue.
