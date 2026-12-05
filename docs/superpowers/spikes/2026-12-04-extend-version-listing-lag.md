# Spike: how long Flow takes to list an extension's version on the clip route (#1769)

**Date:** 2026-12-04 · **Cost:** two billed extends (about 4 credits each), one free read.
**Script:** `scripts/dev/spike_1352_as29s_records.py`, with a timestamp per `as29s` reply.

## Question

After `gflow video extend` finishes, `MigratedComposer.clip_bytes` falls back to the clip
route's `as29s` replies when the finished reply has no video URL, and waits for the
extension's own workflow (#1352). How long after the extend's reply does the route list
that workflow, and does reloading the route make it appear sooner?

## Observations

| Run | Wait budget | Route loads | Outcome |
|---|---|---|---|
| Measured run, reload on an unlisted version | 240 s | not recorded | Saved the extension; 106.5 s end to end, about 50 s after the reply |
| Run 3, same code with a 120 s budget | 120 s | 16 | Extension never listed; exit 6 (`MediaDownloadError`) |

- About three minutes after run 3's reply, `gflow data download <media-id>` saved workflow
  `a04042e3…` (2,284,923 B), the version before run 3's extension.
- About 27 minutes after it, the project listing's current-workflow pointer named
  `8813f7dd…` (2,644,317 B), run 3's extension. One clip-route load then returned two
  `as29s` replies, 0.1 s apart (+2.3 s and +2.4 s after navigation): `8813f7dd…` and
  `a04042e3…`, both with a served URL whose length matched the reported size.

## Findings

1. On the one load measured with reply timestamps (about 27 minutes after run 3), the
   versions it listed arrived together, 0.1 s apart. Run 3's reloads were not timed, so
   whether a reload there cancelled a pending reply is not measured.
2. The delay before the clip route lists a new version varies: about 50 s in one run, and
   in run 3 more than 120 s and at most about 27 minutes. A wait inside the run that
   covers the slow case could hold the command for many minutes.
3. For the same reason, `gflow data download` run shortly after an extend can save the
   previous version: the project listing still points at it.

## Consequence

Retrying the read inside the run (the fix #1769 proposes) recovers the fast case only.
The slow case needs a different contract, such as ending with a typed, resumable error
that names the extension's workflow so a later `gflow data download` can wait for that
version. That is not decided here. Further measurement needs extend credits on an account
with Extend enabled.
