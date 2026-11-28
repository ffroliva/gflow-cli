# Spike: `video extend` over direct HTTP (`fZytfe`) with a headless mint

**Date:** 2026-11-28 · **Host served:** `flow.google.com` (build `boq_labs-ai-sandbox-frontend_20261120.00_p0`)
· **Profile:** one account, headless Chrome · **Cost:** 4 credits (22 → 18), one direct submit
· **Script:** [`scripts/dev/spike_direct_extend.py`](../../../scripts/dev/spike_direct_extend.py)

## Question

v0.108.0 sends text-to-video, image-to-video and the 1080p upscale over direct HTTP, with the
browser kept only to mint the reCAPTCHA token
([direct video spike](2026-11-27-direct-video-and-headless-mint.md)). Extend stayed on the UI
path, listed as not measured. The 2026-10-17 [UI-path spike](2026-10-17-migrated-extend-ui-path.md)
had moved extend off a replay because the mint action and several payload slots were
unmeasured. Can the extend submit be built and sent directly?

## Method

1. **Capture, $0.** The production `run_extend` click path drives Flow's own Extend control.
   Its route guard judges every request as in production; the guard's release hook is
   replaced by an abort that records the approved `fZytfe` request (URL query and decoded
   frame, token redacted). An init script records every `grecaptcha.enterprise.execute`
   action. Two runs: no duration flag, and `--duration 5`. Source: a finished 4 s, 16:9
   Omni 1.2 Flash clip.
2. **Spend, credits.** The first captured frame is sent directly through the production
   session helpers (`direct_http` cookies and shell tokens): every client-made uuid replaced,
   a token minted by gflow on the project page with the captured action, the captured
   `source-path`. Then `jwpduf` polling, `as29s`, and the mp4 download. Credits are read with
   `nzlxg` before and after. Sent once.

The readings were pre-registered in the script's docstring before either run.

## Observed

### The page's own submit

| | No duration flag | `--duration 5` |
|---|---|---|
| Requests | one `fZytfe`, unbatched | one `fZytfe`, unbatched |
| `source-path` | `/project/<pid>/edit/<media>` | same |
| Mint actions | `VIDEO_GENERATION` | `VIDEO_GENERATION` |
| Model key | `macaron_cookie_extend_4s_360p` | `macaron_cookie_extend_5s_360p` |
| Frame window | `[0, 96]` | `[0, 96]` |
| Credit quote on the page | not read (no cap, no duration set) | 5 |

The frame, with the prompt and ids shortened:

```text
[[[[null, "<source workflow>", 0, 96],
   [null, null, [[["<prompt>"]]]],
   "macaron_cookie_extend_4s_360p", 2, null,
   [null, "<source media>", null, null, "<CLIENT UUID>"],
   null, null, null, null, null, null, [4]]],
 [null, 22, null, null, null, "<project>", null, null, null, null, ["<token>", 1]],
 ["<CLIENT UUID>", 1]]
```

- Slot 1 of the entry is the clip's **current workflow** id, as the route guard expects
  ([2026-11-18](2026-11-18-extend-twice-current-workflow.md)).
- The duration changes **only the model key**. The frame window, aspect and every other slot
  are identical between the two runs.
- The context block is the same `[null, 22, …, project, …, [token, 1]]` the direct t2v and i2v
  submits use.
- Against the [2026-09-19 capture](2026-09-19-migrated-video-extend-wire.md): the frame
  window is now `[0, 96]` (it was the last second, `[73, 96]`), the source media id now sits
  in its own slot with a client uuid, the operation envelope is `[uuid, 1]` (it was
  `[uuid, 2, null, [scene, 2]]`), and no scene id appears anywhere. That matches the
  [2026-11-08 finding](2026-11-08-extend-no-scene-create-omni-key.md) that the page no longer
  creates a scene first.

### The direct submit

| Step | Result |
|---|---|
| Mint (`VIDEO_GENERATION`, headless) | 1.7 s |
| `fZytfe` POST | HTTP 200, no rpc error, 3.2 s; record names a new workflow on the **same media id**, status 6 (running) |
| `jwpduf` | status 3 (done) after 38 s |
| `as29s` | signed `flow-content.google/video/<new workflow>` URL |
| Download | 1 959 912 B, h264 + aac, 640x360, **8.04 s**; size matches the record |
| Credits | 22 → 18 |

The extended clip is the 4 s source plus a 4 s continuation, in one file. The 4 s key was
charged 4 credits; the page quoted 5 for the 5 s key.

## Verdict against the pre-registered readings

- **Capture:** one `fZytfe`, slot 1 the current workflow, action `VIDEO_GENERATION`, frames
  that differ by duration only in the key. All three rows read as registered.
- **Spend:** 200, rendered, mp4 longer than the source. **GO: extend can go direct for this
  shape** (an Omni 1.2 Flash 16:9 source, no references, default and 5 s durations; the 5 s
  key was captured, not spent).

## Also observed

- `gflow data download <media id>` on the extended clip returned the **original** 4.03 s file
  (1 521 550 B), not the extension. The source media id now carries two workflows, and the
  download picks one by media id. This is
  [#1352](https://github.com/ffroliva/gflow-cli/issues/1352), now reproduced.
- The capture and spend ran on a headless browser with no challenge or refusal.

## Not measured

- **References** (`--ref`) and a **local source** (`--source-video`, uploaded through
  `maseQ`): where their ids sit in the frame.
- A spend at any duration other than the default, and a 9:16 source.
- Veo-family sources and their extend keys.
- The disabled-Extend state ([#1334](https://github.com/ffroliva/gflow-cli/issues/1334)):
  whether a direct submit is refused where the page disables the menu item.
- Refusal rates over many submits, a second account, macOS and Linux.
- The page's quote for the default (4 s) shape. The direct path will need its own price
  source for `--max-credits`, since no page quote exists when nothing drives the page.
