# Spike: finding the changelog entries without a profile (#1800)

**Date:** 2026-12-05 · **Account:** none (cookieless) · **Cost:** $0, no browser
· **Script:** [`scripts/dev/spike_changelog_bundle_discovery.py`](../../../scripts/dev/spike_changelog_bundle_discovery.py)
· **Follows:** the changelog section of the 2026-12-05 spike on the direct project lifecycle and
the changelog feed (#1229), which found the entries inside one public
`/_/mss/boq-labs-ai-sandbox/_/js/` bundle by loading `/changelogs` on a signed-in profile, and
left open how a client with no profile finds that bundle.

## Question

Does the shell that `flow.google.com` serves without cookies name the bundle that carries the
changelog entries, the way it names the script `scripts/canary/rpc_drift.py` reads?

**Pre-registered reading:** if a script reachable from the cookieless shell carries the known
entry text, the watcher fetches that script and needs no profile. If none does, the entries live
in a module the shell does not name, and the next step is to find that module's name.

## Method

`httpx` GETs with no cookies and an `en-US` `Accept-Language`, for `https://flow.google.com/` and
`https://flow.google.com/changelogs`. For each page, every `/_/js/` script the shell names was
fetched as served, and again with `m=` replaced by `rpc_drift.FEATURE_MODULES`. Each response was
searched for the entry text found on the profile run.

## Results

| Shell | Script | Status | Length | Entry text |
|---|---|---|---|---|
| `/` | as served | 200 | 1,460,318 | present |
| `/` | feature modules | 200 | 6,615,641 | present |
| `/changelogs` | as served | 200 | 1,460,318 | present |
| `/changelogs` | feature modules | 200 | 6,615,641 | present |

Both shells name the same single `/_/js/` script. The entries are an object-literal array in it:

```js
var yzb=[{title:"…",date:"12/4/2026",id:"2026-12-03-v0-…"}, …]
```

- The variable name is minified and changes between builds.
- The minifier sometimes breaks the line before `id:`.
- Titles keep JavaScript escapes (`\u2026`).
- Dates are `M/D/YYYY`.

A parser that allows whitespace between the keys reads 46 entries, with 46 distinct ids, matching
every `{title:"` in the script.

Each entry's page is public at
`https://www.gstatic.com/aitestkitchen/website/flow/changelogs/<id>.html`. The script builds that
URL for the app's changelog dialog, and a cookieless GET of the newest entry's page returned 200.

The profile run of the earlier spike was served a Portuguese build of the same script (`pt`),
whose entries were in English too. The newest entry it rendered was older than the newest
entry in the `en_US` build read here. The two locale builds can carry different entry sets at
the same moment, so the watcher reads one fixed locale (`en-US`).

## Consequences

- A changelog watcher needs no account, no profile and no browser. It runs on hosted CI.
- The watcher keys entries by `id`. Titles and dates are display text.
- An empty parse means the format changed, so the watcher fails rather than report nothing new.
- **Not measured:** whether Flow edits an entry's title or date after publishing it. The
  watcher opens an issue once per `id` and does not track later edits.
