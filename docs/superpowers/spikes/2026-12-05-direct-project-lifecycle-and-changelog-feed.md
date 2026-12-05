# Spike: direct project lifecycle, project listing paging and the changelog feed (#1229)

**Date:** 2026-12-05 · **Profile:** `denon82` (Flow served `flow.google.com`) · **Base:** `develop` fa402f8e
· **Cost:** $0. One project was created, renamed and deleted; no generation was submitted.
· **Scripts:** [`scripts/dev/spike_direct_writes_1227.py`](../../../scripts/dev/spike_direct_writes_1227.py),
[`scripts/dev/spike_project_listing_paging.py`](../../../scripts/dev/spike_project_listing_paging.py),
[`scripts/dev/spike_changelog_feed.py`](../../../scripts/dev/spike_changelog_feed.py)
· **Depends on:** [direct project writes](2026-11-10-direct-project-writes.md),
[page-free reads](2026-11-09-page-free-reads.md)

## Questions

1. Do the direct project writes measured on 2026-11-10 (`jHPbke` create, `o8DA4` rename,
   `QI2zvc` delete) still work on the build Flow serves today?
2. How does the project listing (`UpteDb`) page, and how many calls does reading every
   project title cost? Project-title sync needs the answer.
3. Where do the entries of `https://flow.google.com/changelogs` come from, and can they be
   read without a profile or a browser? A changelog watcher needs the answer.

## Method

All three use the profile's saved cookies and the shell's `at` token over `httpx`, as
`src/gflow_cli/api/flow_wire.py` does. The changelog question also loads the page in headless
Chromium: once in a fresh context with no cookies, and once on the profile. The scripts print
only shapes, counts, 8-character id prefixes and public page text, never a title, cookie or token.

## Results

### 1. Direct project lifecycle

`spike_direct_writes_1227.py`, re-run unchanged, 25 days after the first run:

| Call | Status | Read back |
|---|---|---|
| `jHPbke` create | 200 | the `ngNC2` title matches; the project is in the `UpteDb` listing |
| `o8DA4` rename | 200 | the reply title, the `ngNC2` title and the listing all match |
| `QI2zvc` delete | 200, `[]` | the project is gone from `ngNC2` and from the listing |

The direct writes still hold on the current build.

### 2. Listing paging

`spike_project_listing_paging.py`, read only:

- The `UpteDb` argument the app sends is `["projects/*", 21, null, null, null, null, [1]]`. The
  reply frame is `[rows, next_token (28-character string), 26-character string]`.
- A page size of 100 is honoured and returns 100 rows.
- Sending the next token in slot 2 (the `null` after the page size) returns the next page with
  no overlap with the first.
- `ngNC2` on one project returns `[project_id, [title]]`.

Reading every project title costs one direct call per 100 projects.

**Page size limit and the last page ([#1799](https://github.com/ffroliva/gflow-cli/issues/1799), same day, same account).**
[`scripts/dev/spike_project_listing_page_size.py`](../../../scripts/dev/spike_project_listing_page_size.py),
read only:

- Page sizes 200, 500 and 1000 answer HTTP 200 with an error frame (code 3) and no rows; 100 is
  the largest size measured to work. Sizes between 101 and 199 were not tried.
- Paging at 100 from the first page read 2,198 projects in 22 pages with no repeated id. The
  next token is 28 or 24 characters long, so its length is not fixed.
- The last page is `[rows]`, with no token slot. Sending a token that is not one Flow issued
  returns an empty frame, `[]`.
- Flow answers each 100-row page in about 3 s (the cookie read takes about 0.1 s), against the
  5 s budget of the direct credits read.
- Untitled projects: over the same 2,198-project listing, a read-only count found every row's
  title slot a non-blank string; none was null, empty, whitespace, equal to or containing its
  project id, or contained "untitled" in any case. No untitled placeholder was observed, so the
  title sync keeps skipping a missing or blank title and needs no placeholder filter.

### 3. Changelog feed

`spike_changelog_feed.py`:

- **Cookieless context:** `/changelogs` redirects on the client to `/about?returnUrl=/changelogs`
  and renders no entries.
- **Profile context:** the page renders 17 dated entries. The page also calls `o30O0e`,
  `Yizz8d`, `NfrxTb`, `nzlxg`, `cPZSdc`, `KV2T2d`, `QLXvEd` and `RaYiHf`.
- **Carrier:** the marker is the text after the first entry's date. It appears in exactly one
  response, a JavaScript bundle under `/_/mss/boq-labs-ai-sandbox/_/js/`. A cookieless
  `httpx` GET of that bundle returns 200 and contains the marker.
- **Void first run:** the first run used "Google Flow" as its marker. That is page chrome found
  in every bundle, so the run is recorded as void, and the marker was changed to the entry text.

The changelog entries ship inside a public bundle. A watcher can read them without a profile,
the way `scripts/canary/rpc_drift.py` reads RPC ids from bundles, so it can run on hosted CI.

## Consequences

- A direct tier for project create, rename and delete is supported by current evidence. The
  browser path stays as the fallback.
- Project-title sync can list titles directly, at one call per 100 projects. The reply shape
  is pinned by the readings above.
- A changelog watcher needs no account. **Not measured:** whether the cookieless shell names
  that bundle directly, as it names the `/_/js/` script `rpc_drift.py` reads, or whether the
  page loads it later as a separate module. The bundle URL is versioned, so the watcher's plan
  has to settle how it finds the URL on each run.
- **Not measured:** how many Flow reads a typical command makes. That number sets the size of
  a read cache, and the cache's implementation plan measures it.
