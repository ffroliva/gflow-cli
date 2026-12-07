# Audio sources: Flow Music terms and host, Openverse, open-weights licences (#1539, #1797)

**Question.** The free half of the [audio spikes plan](../plans/2026-12-05-audio-spikes/PLAN.md),
Tasks 1–4. Do Flow Music's terms allow automated access? Which host serves it, and does its
public bundle carry an anti-bot loader? Can Openverse supply a film's library sounds at full
length with complete licensing? Which open-weights sound models may be used commercially?

**Method.** All reads on 2026-12-05, signed out, no account and no credits.

- Task 1: the terms page linked from Flow Music's landing page, Google's service-specific terms
  list, and `robots.txt` on Flow Music and on Flow.
- Task 2: [`scripts/dev/spike_flow_music_bundle.py`](../../../scripts/dev/spike_flow_music_bundle.py),
  readings pre-registered in its docstring.
- Task 3: [`scripts/dev/spike_openverse_audio.py`](../../../scripts/dev/spike_openverse_audio.py),
  readings pre-registered in its docstring: three anonymous searches restricted to
  `license_type=commercial,modification` (door slam, wind, crowd), one download per source.
- Task 4: the licence file or licence section published with each model (Hugging Face model
  API and repository READMEs), not third-party summaries.

## Task 1 — Flow Music terms

| Observed | Source |
|---|---|
| Flow Music's terms link (`flowmusic.app/terms`) redirects to `policies.google.com/terms`, the general Google Terms of Service | landing page, redirect |
| Those terms prohibit "using automated means to access content from any of our services in violation of the machine-readable instructions on our web pages (for example, robots.txt files ...)" and reverse engineering "to extract trade secrets or other proprietary information" | Google Terms of Service |
| `www.flowmusic.app/robots.txt`: `User-agent: *`, `Allow: /`, `Content-Signal: search=yes,ai-train=no,use=reference` | robots.txt |
| `flow.google.com/robots.txt`: `User-agent: *`, `Allow: /` | robots.txt |
| Neither Flow nor Flow Music has its own entry on the service-specific terms list; `Labs.google` lists the Terms of Service plus the Generative AI Prohibited Use Policy | service-specific list |

**Reading:** the pre-registered row "silent on automation, same terms as Flow" applies. The
automation clause is tied to robots.txt, which allows all paths on both hosts; the
`ai-train=no` signal concerns training models, which this work does not do. #1539 proceeds, and
its user-facing docs carry the same caveat as Flow's.

## Task 2 — Flow Music host and public bundle

| Observed | Result |
|---|---|
| `https://flowmusic.google/` | 200 after `flowmusic.app` → `www.flowmusic.app` |
| `https://flowmusic.app/` | 200 after → `www.flowmusic.app` |
| Canonical host | **`www.flowmusic.app`** |
| Script chunks read | 21 |
| `/__api/` routes named in the bundle | only the catch-all `/__api/:path` |
| reCAPTCHA, Turnstile, hCaptcha, Arkose strings | **0 each** |
| `supabase`, `lyria`, `instrumental`, `stem(s)` strings | present (106, 106, 62, 78 matches) |
| Public clips embedded in the landing page | `audio_url` (`.m4a`) and `wav_url` (`.wav`) on `storage.googleapis.com/producer-app-public/` |

**Reading:**
- `flowmusic.google` redirects to `www.flowmusic.app`, so the client targets
  `www.flowmusic.app` and follows redirects.
- No anti-bot string was found. By the pre-registered reading this **settles nothing**: a
  missing string is not absence, and Task 7 decides.
- The specific REST routes reported on #1539 are not named in the public bundle. The bundle
  only proxies `/__api/:path`, so the routes are unconfirmed until Task 7 captures them.
- Published clips are offered as WAV as well as M4A on a public storage bucket. Whether a
  user's own private generations are delivered the same way is for Task 7.

## Task 3 — Openverse audio

| Observed | Result |
|---|---|
| Anonymous rate limit (response headers) | **100 per minute burst, 1,000 per day sustained** |
| Results per query | 240 each |
| Sources in 30 results | Freesound 29, Jamendo 1 |
| Licences in 30 results | CC0 1.0: 12, CC BY 4.0: 12, CC BY 3.0: 5, **CC BY-SA 3.0: 1** |
| Missing `license`, `creator`, `attribution`, `foreign_landing_url`, `duration` or `url` | **none** |
| `attribution` | a ready-made credit line, e.g. `"Door slam 1.wav" by bennstir is licensed under CC BY 4.0. ...` |
| Freesound download vs reported | 1.296 s vs 1,295 ms; bytes equal `filesize` |
| Jamendo download vs reported | 226.94 s vs 227,000 ms |
| Freesound `url` | `cdn.freesound.org/previews/.../..._hq.mp3`, Freesound's high-quality **preview MP3**, while the original is often WAV or AIFF |

**Reading:**
- Both sources deliver the full length.
- For Freesound, the file is a full-length lossy preview, not the original recording. A library
  source can use it as-is, with the provenance record saying so, or fetch originals through
  Freesound's own API, which requires its own sign-in.
- Licensing is complete on every result.
- CC BY-SA requires a derivative to carry the same licence, which a film cannot easily do. A
  library source should refuse BY-SA or require explicit acceptance.
- At the anonymous limit, a plan of about 20 sounds fits in one minute, so no registration is
  needed to start.

## Task 4 — open-weights sound models

| Model | Weights licence (primary source) | Commercial use |
|---|---|---|
| Stable Audio Open 1.0 and Small | Stability AI Community License; Hugging Face access gated (auto-approved) | allowed while the user and affiliates earn **under USD 1,000,000** in annual revenue |
| MMAudio | Weights **CC BY-NC 4.0** (Hugging Face card); code MIT; the README states it does not guarantee the models are suitable for commercial use | not allowed |
| Woosh (Sony AI) | Weights **CC BY-NC** (README, releases page); code MIT, video-to-audio code Apache 2.0 | not allowed |

**Reading:** no model allows commercial use without a cap, so the pre-registered "under a cap or
not at all" row applies. Stable Audio Open is the only commercial candidate, under its revenue
cap, and an adapter would name the licence in its docs and in each file's provenance record.
MMAudio and Woosh, the video-to-audio models, are non-commercial only. No open-weights adapter
is planned now; the sound-generation port keeps room for one.

## Not measured

- Flow Music's commercial-rights terms per plan. The general terms do not state them; Flow
  Music's help pages were not read here.
- Whether Flow Music generation needs an anti-bot token, and its actual REST routes (Task 7).
- Sources other than Freesound and Jamendo, which these queries did not return.
- Quality of any model or library file. No listening check was recorded.

## Addendum, 2026-12-06: the `length` filter

One anonymous query (`q=rain`, `page_size=20`) per value, plus a control without the filter, compared
with each result's reported `duration`:

| `length` | Durations in the 20 results |
|---|---|
| none (control) | 37.4–334 s |
| `shortest` | 1.3–28.3 s |
| `short` | 30.2–113 s |
| `medium` | 122–358.6 s |
| `long` | 600.4–12,173 s |
| `bogus` | HTTP 400: `Allowed values: {'medium', 'shortest', 'short', 'long'}` |

The filter selects by duration bucket: under 30 s, 30 s to about 2 minutes, about 2 to 10 minutes,
over 10 minutes (bounds inferred from the samples, not documented). It combines with `license`
(`q=door slam&length=short&license=cc0,by`: 30.9–100 s). `result_count` stayed at 240 with and
without the filter, so the count is not a reliable size of a filtered result set. A library source
can narrow candidates with the bucket and then pick by the reported `duration`; exact fitting to a cue
is a trim or loop after download.
