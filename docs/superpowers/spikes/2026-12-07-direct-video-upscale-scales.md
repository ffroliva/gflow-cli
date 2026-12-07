# Spike: can every video upscale scale go over direct HTTP? (#1554)

**Date:** 2026-12-07 · **Host served:** flow.google.com · **Profile:** one account, not on the
Ultra plan · **Script:**
[`scripts/dev/spike_direct_video_upscale_scales.py`](../../../scripts/dev/spike_direct_video_upscale_scales.py)
· **Cost:** 0 credits (balance read before and after every arm; no arm lowered it)
· **Raw evidence:** `scripts/dev/_spike_out/spike_upscale_scales_{a,b}_20261207_*.jsonl` (gitignored)

## Question

`gflow video upscale` offers 4K, 1080p, 720p and a 270p GIF. Only 1080p skips the download
menu, and only for an Omni 1.2 Flash 4 s 16:9 catalogued clip
(`generation_route._measured_upscale_source`, `src/gflow_cli/api/generation_route.py:105-106`,
`:345`). Which RPC and payload does each scale send, and can each one be sent directly, with
the browser kept only for the reCAPTCHA mint?

## Method

Readings were pre-registered in the script's docstring before each phase ran (the GIF replay's
reading was added after phase A, before phase B, and says so).

- **Phase A** drives the download menu through gflow's own transport
  (`upscale_video_migrated`) with a recorder on every POST, every `batchexecute` reply and every
  media response. The 720p, 1080p and GIF arms are let through. The 4K arm installs a route
  handler (`_guard_4k`, script line 264) that aborts, as its first statement, every POST that is
  not a read seen in an earlier arm or whose body names an upsampler key or `4k`.
- **Phase B** replays each captured shape once with `httpx` through the `direct_http` session
  helpers (shell tokens, cookies, `direct_http._mint` for the token), on a clip the menu arm did
  not touch, after a control: the derived export record must read as absent (the `jwpduf` stub,
  status 4, no media id) or nothing is sent (`_upscale_arm`, script line 428). The output is read
  with `as29s`, downloaded, and its MP4 track size or GIF header is checked.

Clips used: Omni 1.2 Flash 4 s 16:9 (four clips), 4 s 9:16 (three), 5 s 16:9 (one); Veo 3.1 Lite
16:9 (two) and 9:16 (two); Veo 3.1 Fast 16:9 (one).

## Results

### Per scale

| Scale | RPC and payload the menu sends | Key / slots that differ from the 1080p item | Direct replay | Cost | Route recommendation |
|---|---|---|---|---|---|
| 1080p | `p0UkFb` `[[item], ctx, [uuid]]`, then `jwpduf` and `as29s` on `<wf>_upsampled`, then a GET (2026-11-27 capture; on the Veo 3.1 Fast clip the export already existed, so the menu sent only `as29s` on `<wf>_upsampled` and a GET) | the reference shape: `item[31] = "veo_3_1_upsampler_1080p"`, `item[6] = 2`, `item[2]` = aspect (`1` 9:16, `2` 16:9) | **3/3**: Omni 4 s 9:16 → 1080x1920, Omni 5 s 16:9 → 1920x1080, Veo 3.1 Lite 16:9 → 1920x1080 | 0 | direct for any catalogued clip with a workflow id and a known aspect |
| 720p, upscale of a 360p clip (Omni 1.2 Flash) | `p0UkFb`, then `jwpduf` and `as29s` on **`<wf>_720p_upsampled`**, then a GET; token action `VIDEO_GENERATION` | `item[31] = "omni_upsampler_360p"`, **`item[6] = 1`**; every other slot as at 1080p | **2/2**: Omni 4 s 16:9 → 1280x720, Omni 4 s 9:16 → 720x1280 | 0 | direct, same path as 1080p with another key, slot and suffix |
| 720p, original of a 720p clip (Veo) | no submit: `as29s [<wf>]`, then a GET of `flow-content.google/video/<wf>`; no token minted | none (not an export) | **1/1**: Veo 3.1 Lite 16:9 → 1280x720 | 0 | direct read; no token, no browser needed for the request itself |
| 270p GIF | `QZasKb [null, <workflow id>]`; the reply is one base64 string holding the whole GIF; no token minted | none (another RPC) | **1/1**: Omni 4 s 9:16 → GIF89a, 135x240, 1.45 MB, 1.6 s | 0 | direct read; no token |
| 4K | **not observed**: the item is listed and disabled on this account; nothing was clicked | unmeasured (`veo_3_1_upsampler_4k` is in the `HTrJv` fixture, absent from this account's `yBhWQ` list) | not attempted (billed) | about 50 credits (2026-11-23) | stays on the menu until a 4K capture exists |

### Details

**720p upscale (H1 confirmed).** The captured item, token elided:
`[[null,"<wf>"], null, 2, null, [null,"<media id>",null,null,"<uuid>"], null, 1, null×24, "omni_upsampler_360p"]`,
sent with `source-path=/project/<id>/edit/<media id>`. The reply created
`<wf>_720p_upsampled` at status 6; the page polled `jwpduf` four times, read
`as29s` on that id and fetched `flow-content.google/video/<wf>_720p_upsampled` (1280x720,
1,080,628 bytes). The new record echoes the item's last two slots:
`["omni_upsampler_360p", 4, [6], null, <aspect>, <item[6]>]`. The Veo 3.1 Fast 1080p record reads
`["veo_3_1_upsampler_1080p", 4, [6], null, 2, 2]`.

**270p GIF (H2: server-side render).** After `as29s`, the menu sent `QZasKb [null, <wf>]`. The
payload's id is the clip's **workflow id**, not its media id as recorded on 2026-11-10. The reply
was one string of 14,439,092 characters, which is the base64 of the 10,829,318-byte GIF the page
handed to its download link (270x480 from a 720x1280 Veo 3.1 Lite clip). No response with a GIF
content type was seen, and the source MP4 GETs that appear in the same window are the clip
player's. The direct `QZasKb` on an Omni clip, sent with cookies and `at` and no token, answered
a GIF in 1.6 s. Its size was 135x240 from a 360x640 source. The "270p" label is therefore not a
fixed height: both GIFs are 37.5 % of the source's size.

**720p original (H5 confirmed).** The menu sent `as29s [<wf>]` and fetched the record's
`flow-content.google/video/<wf>` URL (7,903,131 bytes, 720x1280). The direct read of another
Lite clip returned 1280x720.

**1080p on other shapes (H4).** Every direct `p0UkFb` sent was accepted, rendered (`jwpduf`
status 3 after 21.8 s, 22.1 s and 49.3 s) and downloaded at full 1080p. This includes a Veo 3.1
Lite clip, for which the menu lists no 1080p item (2026-11-18 spike). The control on a second
Lite clip found a finished `<wf>_upsampled` record already there (1080x1920, created before this
spike), so a second Lite clip carries a 1080p export. The menu's offer is therefore not
Flow's limit for 1080p.

**4K (H3 unmeasured).** On the Veo 3.1 Fast clip the menu lists `270p Animated GIF`,
`720p Original size`, `1080p Upscaled` and `4K Upscaled`, the last disabled. gflow raised
`UpscaleUnavailableError` before any click. The guard aborted only four telemetry POSTs (an
account widget, analytics and two `play.google.com/log`); no `batchexecute` call was aborted.

**Controls.** Two controls stopped a submit: an Omni clip that already had a
`_720p_upsampled` record (an earlier 720p export), and the Lite clip
above. Neither was resent; each arm moved to the next candidate clip.

**Credits.** The CLI read 5 before the spike. The in-session read rose to 50 between the start
and the end of the GIF arm and stayed at 50 through every later arm and the final CLI read. A
rise is not a charge. Its cause (a grant or a refill) was not identified.

## Reading against the pre-registered tables

| Hypothesis | Observation | Reading |
|---|---|---|
| H1 720p = `p0UkFb` + `omni_upsampler_360p` | yes, plus `item[6] = 1` and suffix `_720p_upsampled`; 2/2 direct | same RPC, another key |
| H2 GIF | `QZasKb` answers the GIF inline; direct 1/1 with no token | server-side render, direct is possible |
| H3 4K = `p0UkFb` + `veo_3_1_upsampler_4k` | item disabled, nothing sent | unmeasured on this account |
| H4 1080p on other shapes | 3/3 accepted and rendered at 1080p, 0 credits | aspect, duration and model (Omni, Veo Lite) are not limits |
| H5 720p original = `as29s` + GET | yes, menu and direct 1/1 | a page-free read |

Each arm ran once. A pass means "observed once", not a rate.

## Verdict

Three of the four scales go over direct HTTP, observed: 1080p and the 720p upscale through
`p0UkFb`, and the 720p original and the 270p GIF through page-free reads (`as29s` + GET,
`QZasKb`). Only the two `p0UkFb` scales need a reCAPTCHA token (`VIDEO_GENERATION`); the
original and the GIF need no token. 4K is unmeasured and stays on the menu. One direct route can
cover 1080p, 720p and 270p. It is one route with three request shapes, not one request:

| Scale | Request | Derived record | Token |
|---|---|---|---|
| 1080p | `p0UkFb`, `veo_3_1_upsampler_1080p`, `item[6] = 2` | `<wf>_upsampled` | yes |
| 720p of a 360p clip | `p0UkFb`, `omni_upsampler_360p`, `item[6] = 1` | `<wf>_720p_upsampled` | yes |
| 720p of a 720p clip | `as29s [<wf>]` + GET | none | no |
| 270p GIF | `QZasKb [null, <wf>]` | none (inline) | no |

What a follow-up implementation would change (not done here; this PR changes no production code):

- `generation_route.choose_upscale_route` (`src/gflow_cli/api/generation_route.py:345`): accept
  `720p` and `270p` as well as `1080p`, and drop the model and duration gate
  (`MEASURED_UPSCALE_SOURCES`, `MEASURED_UPSCALE_DURATION_S`, lines 105-106). Keep the workflow-id
  and aspect requirements. Square clips remain unmeasured.
- `direct_http/_upscale.py`: replace the fixed `_UPSAMPLER_1080P` (line 51), `item[6] = 2`
  (line 129) and `_LANDSCAPE_SLOT` (line 55) with a per-scale table (key, `item[6]`, suffix,
  expected short side) and the catalog's aspect. Poll the derived id by exact match (the
  production `_poll` already does; the spike's own record pattern missed `_720p_upsampled`).
  Choose the 720p shape by the source resolution: a 360p source (Omni 1.2 Flash, a
  `…_360p` generation key in the `as29s` record) is upscaled, and a 720p source is read as the
  original. Add a `QZasKb` read for the GIF that decodes the base64 and checks `GIF8`. Generalise
  the 1080p wording in `_RECONCILE_HINT` and `_unavailable`.
- Read the derived record first and skip the submit when it already exists. The menu does this
  (`as29s` on `<wf>_upsampled` with no `p0UkFb`, observed on the Veo 3.1 Fast clip), and the
  spike's controls found two such records.

## Not measured

- 4K: the request, the key, whether it bills when refused, and its derived suffix. This needs an
  Ultra account and a capture with the submit aborted.
- The menu's own `p0UkFb` frame for a Veo clip at 1080p (the only Veo 3.1 Fast clip already had
  its export). The Veo 3.1 Lite direct replay used the Omni-captured shape and was accepted.
- 1080p of a Veo 3.1 Quality or Fast clip by direct POST; 720p upscale of a 9:16 clip through the
  menu (only the direct replay); square clips; clips longer than 5 s (Omni) or of unknown length
  (the Veo clips' durations are not catalogued).
- A GIF of a Veo clip by direct `QZasKb` (the menu arm covered the Veo GIF, the direct arm an
  Omni one), and a GIF of a clip longer than 8 s (reply size grows with the GIF).
- Whether `QZasKb`, the original read and the derived-record reads work with no browser at all
  (cookies and `at` from a saved session). They were sent from a session with a browser open.
- A second account. Every observation is from one account, N = 1 per arm.
