# Spike: do the 720p export and the 270p GIF export spend credits? (#1574)

**Date:** 2026-11-29 · **Cost:** 0 credits measured · **Script:**
[`scripts/dev/spike_1574_export_billing.py`](../../../scripts/dev/spike_1574_export_billing.py)

## Question

`video upscale` offers 4K, 1080p, 720p and a 270p GIF. 4K bills (50 credits measured on Omni 1.2
Flash, 2026-11-23) and 1080p measured 0 credits (2026-10-07, 2026-11-27). 720p and the 270p GIF
had no measurement, so their refusals and failures read `charged: "maybe"`. Does either change
the Veo credit balance?

## Method

The CLI, unchanged, run from the script's environment: `gflow credits user --json` before, then
`gflow video upscale <id> --scale <scale> --project <id> --json` on a catalogued clip, then the
balance again at once and 30 s later. Each arm takes the newest clip Flow offers the scale for;
`--skip N` starts further back in the catalog to reach a clip not exported before. A drift control
reads the balance twice, 60 s apart, with no export. The readings were
pre-registered in the script's docstring.

## Observations

| Run | Script arm | Export | Clip | Balance (before → after → +30 s) | Reading |
|---|---|---|---|---|---|
| 1 | A | 720p of an Omni 1.2 Flash clip (360p original, so Flow upscales) | O1 | 64 → 62 → 62 | confounded (below) |
| 1 | B | 720p of a Veo 3.1 Lite clip (720p original: a download) | L1 | 62 → 62 → 62 | 0 credits |
| 1 | C | 270p GIF of a Veo 3.1 Lite clip | L2 | 62 → 62 → 62 | 0 credits |
| 2 | drift | drift control | none | 62 → 62 | balance stable |
| 2 | A | 720p of clip O1 again (now a stored render) | O1 | 62 → 62 → 62 | 0 credits |
| 3 | drift, A `--skip 1` | 720p of another Omni clip | O2 | 62 → 62 → 62 | 0 credits |
| 4 | drift, A `--skip 2` | 720p of a third Omni clip | O3 | 62 → 62 → 62 | 0 credits |

One account, served flow.google.com, Windows 11, Chrome stable, the download-menu route.

**The 2-credit drop in run 1 is confounded.** Run 1 had no drift control, and a billed
video e2e (a Veo start-and-end-frame generation) ran on the same Google account shortly
before it. The same export on two other fresh Omni clips (runs 3 and 4), each after a stable
drift control, spent nothing.

## Readings

- **720p:** 0 credits in two controlled fresh upscales (Omni 1.2 Flash) and one original
  download (Veo 3.1 Lite). Re-exporting a stored 720p render also spent nothing.
- **270p GIF:** 0 credits in one export. That fits Flow rendering the GIF in the page (an
  inference from the 2026-10-07 timing notes, not measured here).
- These are few observations on one account and one model each. They support treating 720p and
  270p like 1080p (a refusal reads `no` / `wait`, a timeout `no` / `retry`). That change belongs
  in its own pull request, with this note as its evidence (#1599).

## Not measured

- 720p of a Veo 3.1 Fast or Quality clip, and a 270p GIF of an Omni clip.
- Whether a refused 720p or 270p export bills (no refusal could be provoked); #1575 asks the
  same question for 4K.
