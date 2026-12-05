# Spike: project title and character name limits (#1808)

**Date:** 2026-12-05 · **Host:** Flow served `flow.google.com` · **Base:** `develop` 7d06ea14
· **Cost:** $0. Two projects and six characters were created and removed; no generation was submitted.
· **Script:** [`scripts/dev/spike_direct_writes_1227.py`](../../../scripts/dev/spike_direct_writes_1227.py) `--limits`
· **Depends on:** [direct project lifecycle](2026-12-05-direct-project-lifecycle-and-changelog-feed.md)

## Questions

1. How long a project title does Flow keep, and does it cut or refuse a longer one?
2. Does Flow count a title in code points, UTF-16 units or UTF-8 bytes?
3. The same two questions for a character name.

The title input carries no `maxlength` and the public bundle has no client-side length check
(plan decision log), so any limit is server-side.

## Method

**Titles, direct path.** The script creates one project with `jHPbke`, renames it with `o8DA4`
to ASCII titles of 100, 255, 256, 1,000 and 10,000 code points, and reads each back through
`ngNC2`. A title is *whole* when the stored title equals the request, *cut* when it differs,
*unchanged* when the old title stays, and *refused* on an error frame or a non-200 status. The
plan was to bisect between the last whole length and the first other outcome, then repeat at
that limit with astral emoji (1 code point, 2 UTF-16 units, 4 bytes) and a ZWJ sequence
(U+1F469 U+200D U+1F4BB: 3 code points, 5 units, 11 bytes). The run holds the profile's
`ProfileLease`; renames are sequential, 1.5 s apart. The run was made twice; the second run
added the Unicode cases.

**Character names, browser path.** `gflow character create --image` (a local PNG, so nothing
is generated) creates one character per length in a scratch project, and `gflow character list`
reads the names back from Flow. Every character was then removed with `gflow character rm`,
which moves it to Flow's Trash.

The script prints only lengths and 8-character id prefixes; titles and names are synthetic
(`spike1227-`/`spikechar-` and ASCII filler).

## Results

### Project titles (`o8DA4` rename, read back through `ngNC2`)

| Title sent | Code points | UTF-16 units | UTF-8 bytes | Outcome |
|---|---:|---:|---:|---|
| ASCII | 100 | 100 | 100 | whole (both runs) |
| ASCII | 255 | 255 | 255 | whole (both runs) |
| ASCII | 256 | 256 | 256 | whole (both runs) |
| ASCII | 1,000 | 1,000 | 1,000 | whole (both runs) |
| ASCII | 10,000 | 10,000 | 10,000 | whole (both runs) |
| 10 astral emoji at the end | 10,000 | 10,010 | 10,030 | whole |
| 10 astral emoji at the end | 9,990 | 10,000 | 10,020 | whole |
| ZWJ sequence at the end | 9,999 | 10,001 | 10,007 | whole |
| ZWJ sequence at the end | 10,000 | 10,002 | 10,008 | whole |

Every reply was HTTP 200 with no error frame. The title in the `o8DA4` reply and the title read
back through `ngNC2` both equal the request: Flow cuts nothing, refuses nothing, and does not
normalise emoji or ZWJ sequences. As instructed, nothing above 10,000 was tried, so there was
no bisection.

### Character names (`character create --image`, read back through `character list`)

| Name sent | Code points | UTF-16 units | UTF-8 bytes | Outcome |
|---|---:|---:|---:|---|
| ASCII | 50 | 50 | 50 | whole |
| ASCII | 255 | 255 | 255 | whole |
| ASCII | 1,000 | 1,000 | 1,000 | whole |
| ASCII | 10,000 | 10,000 | 10,000 | whole |
| 3 astral emoji + ZWJ sequence at the end | 1,000 | 1,005 | 1,017 | whole |
| 3 astral emoji + a mangled tail (see below) | 999 | 1,004 | 1,017 | whole |

Every create exited 0, and every name read back equal to the request. The sixth row was meant
to be the ZWJ case: its shell quoting turned U+200D into three Latin-1 characters, so it shows
only that astral emoji survive. The fifth row repeats the case with the tail built from
`chr()`.

### Anomaly

Each `character create` logged `migrated.promo_not_dismissed` (#1557): a close click on
`flow-g1-promo-dialog` timed out after 3 s. It did not stop the create.

## Conclusions

- **Project title:** no limit observed up to 10,000 code points (10,010 UTF-16 units, 10,030
  UTF-8 bytes) on the direct rename. Flow stores the title verbatim. The unit question is
  moot: no unit is enforced in the range tested.
- **Character name:** no limit observed up to 10,000 code points through the editor path. Names
  with astral emoji and a ZWJ sequence round-trip verbatim.
- **Consequence for #1808 (Task 2):** Flow enforces no limit within the tested range, so
  validation is a gflow cap, documented as gflow's own rather than Flow's. Its unit is the
  code point (Python `len`), which matches what Flow stores and needs no grapheme dependency.
  Any value up to 10,000 is safe on the evidence; the value is Task 2's decision.

## Not measured

- Titles and names above 10,000 code points.
- `jHPbke` create with a long title (the rename was measured), and `project rename` through the
  browser composer.
- A character name through the direct wire (only the editor path was measured).
- Whether very long titles or names render or truncate in Flow's own UI. This spike reads only
  the stored values.
- Accounts served `labs.google`.
