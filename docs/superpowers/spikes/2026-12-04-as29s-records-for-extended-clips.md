# The clip route of an extended clip answers with more than one version (#1352)

**Date:** 2026-12-04 · **Cost:** $0 (page loads, status reads and one-byte ranged GETs; nothing generated)
**Script:** `scripts/dev/spike_1352_as29s_records.py` · **Account:** the maintainer profile, served flow.google.com

## Question

`gflow data download`, `gflow data media --check`, and the download fallback of a finished
generation (`MigratedComposer.clip_bytes`) read a clip through its own route
(`/project/<project>/edit/<media>`) and took the first `as29s` record naming the media id
(`migrated_recover._collect`). An extended clip has one workflow record per version under
the same media id ([#1346](2026-11-18-extend-twice-current-workflow.md)). Does the route's
`as29s` reply list more than one of them, and which comes first?

## Method

The script opens the project page and reads its `Zzl0ze` listing: the workflow records
under the media id, the media entry's current-workflow pointer (payload slot 1, entry slot
3, item 4) and what `source_record` returns. It then reads the clip route through the
production `migrated_recover._watch_clip_route`, keeps every `as29s` and `Zzl0ze` reply of
that load for a further 15 s, and for every record naming the media id prints the workflow
id, whether it carries a clip URL, Flow's reported size, and the total length the URL
serves (a one-byte ranged GET, `Content-Range`). Signed URLs are not printed; the saved
capture cuts them to their host.

Subject: a clip extended more than once, whose listing holds three workflow records.
Run twice, minutes apart.

Positive control: the listing named the media id, and an `as29s` reply named it, on both
runs.

## Evidence

Identical on both runs:

| | Workflow (prefix) | Clip URL | Reported size | Served length |
|---|---|---|---|---|
| `as29s` reply 1 | `633c7385` | yes | 5,672,682 B | 5,672,682 B |
| `as29s` reply 2 | `49634578` | yes | 7,257,567 B | 7,257,567 B |

1. The clip route sent **two** `as29s` replies, each with **one** record for the media id,
   each with its own signed `flow-content.google` URL serving a file of the size the record
   reports. The listing's third record (`d5af51b4`, the workflow the local catalog records
   for the clip's original generation) was not in any `as29s` reply.
2. The first reply named an **older version**: the record the listing's media entry named
   as current after the clip's first extend
   ([#1184](2026-11-08-omni-extend-grows-source-in-place.md)).
3. The media entry's pointer named `49634578`, the larger file, on the project page's
   listing and on the `Zzl0ze` listing the clip route itself loads (one per load).
   `source_record` returned the same workflow.
4. The production read took `633c7385`: `gflow data download` saved the older, shorter
   version. The file passed the size check, because the check compares against the size
   in the record that was picked.

## Conclusion

More than one record is listed, and the first is not the current version. The clip's
current version is the one its media entry names, the same pointer `source_record` uses
since #1346, and the clip route delivers that listing itself, so no extra request is
needed.

## Change

- `migrated_recover` keeps the first record per workflow and takes the one for the clip's
  current version: the workflow the caller names, otherwise the one the route's `Zzl0ze`
  listing names. A named version that never arrives is the no-URL error, not another
  version.
- `MigratedComposer.clip_bytes` names the workflow of the run that produced the record, so
  the download fallback after an extend reads the extend's output.
- With no pointer read within 5 s of the first record (not observed), the first record is
  taken, as before, and `migrated.recover_version_unresolved` is logged.

## Verification

`gflow data download <media> --profile <profile> --out <dir> --json` on the same clip,
with the change: exit 0, `workflow_id` `49634578…`, 7,257,567 B written. The same read
before the change picked `633c7385…` (5,672,682 B) on both spike runs.

## Re-run

```bash
python ~/.agents/skills/multi-agent-dev/scripts/agentctl.py join --title "<title>" --role "#1352 spike"
python ~/.agents/skills/multi-agent-dev/scripts/agentctl.py lease browser-session --id <id>
uv run python scripts/dev/spike_1352_as29s_records.py --profile <profile> --project <uuid> [--media <uuid>]
python ~/.agents/skills/multi-agent-dev/scripts/agentctl.py release browser-session <id> --id <id>
```

Without `--media` the clip with the most workflow records in the listing is used.
