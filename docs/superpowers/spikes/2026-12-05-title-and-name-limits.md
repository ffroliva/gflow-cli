# Spike: project title and character name limits (#1808)

**Date:** 2026-12-05 · **Host:** Flow served `flow.google.com` · **Base:** `develop` 7d06ea14
· **Cost:** $0. Four projects were created and deleted, and six characters were created and moved
to Flow's Trash; no generation was submitted.
· **Script:** [`scripts/dev/spike_direct_writes_1227.py`](../../../scripts/dev/spike_direct_writes_1227.py)
`--limits`, `--create-limits`
· **Depends on:** [direct project lifecycle](2026-12-05-direct-project-lifecycle-and-changelog-feed.md)

## Questions

1. How long a project title does Flow keep, and does it cut or refuse a longer one?
2. Does Flow count a title in code points, UTF-16 units or UTF-8 bytes?
3. The same two questions for a character name.

The title input carries no `maxlength` and the public bundle has no client-side length check
([plan](../plans/2026-12-05-wire-platform-phase-2/PLAN.md), decision log), so any limit is
server-side.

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

**Titles, direct create.** `--create-limits` creates one project with `jHPbke` carrying a
10,000-code-point title (ASCII, then ending in the ZWJ sequence) and compares the title in the
reply, in `ngNC2` and in the `UpteDb` listing with the request for string equality. Each project
is deleted with `QI2zvc` before the next create, and `ngNC2` then answers with error code 5 and
no title.

**Character names, browser path.** `gflow character create --image` (a local PNG, so nothing
is generated) creates one character per length in a scratch project, and `gflow character list`
reads the names back from Flow. Every character was then moved to Flow's Trash with
`gflow character rm`. The scratch project is the one `--limits --keep` leaves behind;
`--cleanup-only` deletes it (and any other `spike1227-` project the listing shows).

```bash
python scripts/dev/spike_direct_writes_1227.py --profile <profile> --limits --keep
# the kept project id is in scripts/dev/_spike_out/1227/kept_project_id.txt
gflow character create --project <project_id> --name <name> --image <local.png> --profile <profile>
gflow character list --project <project_id> --json --profile <profile>
gflow character rm --project <project_id> --id <character_id> --yes --profile <profile>
python scripts/dev/spike_direct_writes_1227.py --profile <profile> --cleanup-only
```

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

Every reply was HTTP 200 with no error frame. The title read back through `ngNC2` equals the
request, and the title in the `o8DA4` reply has the same length in all three units (the reply
text was not compared for equality). Flow cut nothing, refused nothing, and did not normalise
the emoji or ZWJ sequences. No title above 10,000 code points was sent, so there was no
bisection. The largest request in UTF-16 units and bytes was 10,010 and 10,030.

### Project titles (`jHPbke` create)

| Title sent | Code points | UTF-16 units | UTF-8 bytes | `jHPbke` reply | `ngNC2` | `UpteDb` listing |
|---|---:|---:|---:|---|---|---|
| ASCII | 10,000 | 10,000 | 10,000 | equal | equal | equal |
| ZWJ sequence at the end | 10,000 | 10,002 | 10,008 | equal | equal | equal |

Both creates answered HTTP 200 with no error frame. "Equal" means string equality with the
request.

### Character names (`character create --image`, read back through `character list`)

| Name sent | Code points | UTF-16 units | UTF-8 bytes | Outcome |
|---|---:|---:|---:|---|
| ASCII | 50 | 50 | 50 | whole |
| ASCII | 255 | 255 | 255 | whole |
| ASCII | 1,000 | 1,000 | 1,000 | whole |
| ASCII | 10,000 | 10,000 | 10,000 | whole |
| 3 astral emoji + ZWJ sequence at the end | 1,000 | 1,005 | 1,017 | whole |
| 3 astral emoji + a mangled tail (U+00E2 U+0080 U+008D, see below) | 999 | 1,004 | 1,017 | whole |

Every create exited 0, and every name read back equal to the request. The sixth row was meant
to be the ZWJ case: its shell quoting turned U+200D into the three characters U+00E2 U+0080
U+008D, so it shows only that astral emoji survive. The fifth row repeats the case with the tail built from
`chr()`.

### Anomaly

Each `character create` logged `migrated.promo_not_dismissed` (#1557): a close click on
`flow-g1-promo-dialog` timed out after 3 s. It did not stop the create.

## Conclusions

- **Project title:** no limit observed up to 10,000 code points on the direct create and the
  direct rename (largest rename: 10,010 UTF-16 units, 10,030 UTF-8 bytes). A created title is
  stored verbatim in the reply, `ngNC2` and the `UpteDb` listing; a renamed title reads back
  verbatim through `ngNC2`. The unit question is moot: no unit is enforced in the range tested.
- **Character name:** no limit observed up to 10,000 code points through the editor path. Names
  with astral emoji and a ZWJ sequence round-trip verbatim.
- **Consequence for #1808 (Task 2):** gflow caps project titles and character names at **255
  code points**, counted with Python `len` after stripping surrounding whitespace. Flow
  enforces no limit within the tested range; this is gflow's own cap, not Flow's. The cap
  uses the common filename-component limit, since gflow derives slugs and output names from
  these values. It is far inside the 10,000 code points Flow was measured to store verbatim,
  and keeps each value to one readable line in CLI and MCP output. Task 2 (#1808) enforces it.

## Not measured

- Titles and names above 10,000 code points.
- `project create` and `project rename` through the browser composer.
- A long renamed title in the `UpteDb` listing (only the created titles were read there).
- A character name through the direct wire (only the editor path was measured).
- Whether very long titles or names render or truncate in Flow's own UI. This spike reads only
  the stored values.
- Accounts served `labs.google`.
