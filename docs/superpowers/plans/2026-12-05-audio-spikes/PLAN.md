# Audio spikes: sound effects, a sound library and Flow Music (#1797, #1539)

**Goal:** measure every surface the audio work depends on before any of it is specified, so
`gflow audio generate` (#1797), Flow Music support (#1539) and a library source for recorded
sounds are designed from observed behaviour, not from documentation or third-party claims.

**Target.** A film's sound is part of the movie spec and is produced by the movie pipeline, the
same way its picture is. #1722 gives each take's effects and each score cue a `source`. The
pipeline resolves every `source` to an audio file through an adapter, and every file carries
the same provenance record wherever it came from:

| `source` | Adapter | Example |
|---|---|---|
| `generated` (music) | Flow Music (#1539) | A score cue: "tense strings, 40 s, instrumental" |
| `generated` (effect) | ElevenLabs sound generation (#1797); an open-weights model if Task 4 allows | "door kicked open, 2 s" |
| `library` | Openverse (Task 3) | A CC0 crowd recording |
| `foley` | Local file | A recorded take |

The provenance record holds the provider, the prompt or query, the licence and attribution, the
cost, and the duration. The existing mix in `gflow video assemble` (music under speech with
ducking) places the files. Measured against this target, each adapter is judged on four
things: **control** (can the requested length, loop and instrumental-only be set, or must the
file be cut to fit), **predictability** (cost known before the request), **completeness**
(licence and attribution recorded for every file), and **quality** (what a listening check
shows).

**Scope.** This plan contains spikes and source reads only. It writes no code under `src/`.
Each spike ends in a findings note in `docs/superpowers/spikes/` and names the next lifecycle
step it unblocks. #1722 (where sound sits in `movie.toml`) is a consumer of these results and is
not changed here.

**Evidence on file.**

| Item | Evidence | Result |
|---|---|---|
| #1539 | Flow frontend bundles in `scripts/dev/_spike_out/rpc_churn/` (2026-09-29, 2026-11-10) | Flow's menu links out to `https://www.flowmusic.app/?utm_source=flow`. No Flow `batchexecute` RPC for music was found in those bundles. |
| #1539 | Flow bootstrap capture (2026-09-04) | A message string reads "You can find Flow Music at flowmusic.google". Two hosts are named; which one is served is unmeasured. |
| #1539 | Issue comment (read-only pass on the web app) | Reports a REST surface under `/__api/`, sign-in through Supabase with Google OAuth linking, and Lyria 3.5. Not verified first-hand. |
| #1797 | ElevenLabs API reference (`POST /v1/sound-generation`) | The endpoint the first sound-generation adapter calls; its contract is measured in the [ElevenLabs spike](../../spikes/2026-12-05-elevenlabs-sound-generation.md). |
| #1797 | Published pricing pages | Disagree on the unit (per second, per minute, per generation). |
| #1539, #1797 | [spike](../../spikes/2026-12-05-audio-sources-terms-hosts-libraries-licences.md), Tasks 1–4 | Flow Music is under the general Google Terms of Service and its robots.txt allows all paths; `flowmusic.google` redirects to `www.flowmusic.app`; no anti-bot string in the public bundle (settles nothing). In a sample of 30 results from Freesound and Jamendo, Openverse served full-length files with complete licensing (100/min, 1,000/day anonymously); Freesound files are HQ preview MP3s; other sources are not measured. No open-weights model allows uncapped commercial use: Stable Audio Open under USD 1M revenue, MMAudio and Woosh non-commercial. |
| #1539 | [spike](../../spikes/2026-12-06-flow-music-signin-and-direct-reads.md), Task 5 and Task 7 reads | A gflow profile signs in to Flow Music once (Google account chooser and consent); the session is a Supabase bearer token (3,600 s) plus a refresh token, stored in cookies. `/__api/billing/credits` and `/__api/models` answer 200 outside the browser with the bearer token alone (401/403 with cookies only). The refresh token renews the session with no browser (rotated), and the renewed session written back to the profile works. |
| #1539 | [spike](../../spikes/2026-12-06-flow-music-generation-wire.md), Task 7 | Generation is `POST /__api/conversation` (JSON chat message, bearer token, no anti-bot field), a server-sent event stream per job and a pollable status route. An agent calls `audio__create_song` and rewrites the prompt; no length, instrumental or seed field; 30 s asked, 59.3 s delivered. The clip's `.m4a` and `.wav` download from a public bucket with no credentials. |
| #1797 | [spike](../../spikes/2026-12-05-elevenlabs-sound-generation.md), Task 6, one free-tier account | A 2.0 s sound came back as exactly 2.0 s with `character-cost: 20`; `GET /v1/user/subscription` did not move, so it cannot be the quota pre-flight as proposed. |

**Method.** Each spike follows [`skills/spike/SKILL.md`](../../../../skills/spike/SKILL.md):
the cheapest rung that answers the question first, readings pre-registered in the spike script's
docstring (or in this plan for source reads) before anything runs, and a verdict stated as what
was observed, with what was not measured named. Captures stay in the gitignored
`scripts/dev/_spike_out/`; only redacted summaries and findings are committed.

**Cost.** Spikes 1–5 are free. Spike 6 spends a few provider credits on one 2-second sound.
Spike 7 spends the credits of the Flow Music generations recorded in its report: two songs and one music video (Google's help page puts 3,000 credits
at about 600 songs, so about 5 credits per song; the report records the measured spend). No spike spends Flow video credits.

## Order

Cheapest first. A result early in the list can stop a later spike.

| # | Spike | Rung | Cost | Unblocks |
|---|---|---|---|---|
| 1 | Flow Music terms of service | Source read | Free | Whether #1539 proceeds at all |
| 2 | Flow Music host and public bundle | Public fetch, no sign-in | Free | Spike 7's capture targets |
| 3 | Openverse audio API | Anonymous HTTP | Free | A library-source issue |
| 4 | Open-weights sound models | Licence read at the primary source | Free | A second #1797 adapter, or none |
| 5 | HAR harness on a non-Flow host | Harness dry run | Free | Spike 7 |
| 6 | ElevenLabs sound-generation contract | Direct HTTP, one call | One 2 s sound | #1797 `/gflow:scenario` |
| 7 | Flow Music wire | HAR + DOM, hand-driven | One song | #1539 `/gflow:predict` |

## Tasks

### Task 1 — Flow Music terms of service (#1539)

- [x] Read the Flow Music terms and the Google generative AI terms it incorporates.
- [ ] Record what they say about automated access, about commercial use of generated tracks on
      each plan, and about attribution.

| Outcome | Reading |
|---|---|
| Automated access prohibited | #1539 stops at a documented reply; spikes 2 and 7 are not run |
| Silent on automation, same terms as Flow | Proceed; the user-facing docs carry the same caveat as Flow |
| Commercial rights differ by plan | Proceed; the command reports the plan with each track |

### Task 2 — Flow Music host and public bundle (#1539)

- [x] Fetch `flowmusic.app` and `flowmusic.google` signed out. Record status codes, redirects and
      the final host.
- [x] Grep the public JS chunks for `/__api/` routes, and for reCAPTCHA, Turnstile and hCaptcha
      site keys or loaders.
- [x] Write `scripts/dev/spike_flow_music_bundle.py` so the read can be repeated.

| Outcome | Reading |
|---|---|
| An anti-bot loader is present | Generation probably needs a token: spike 7 must capture where it is minted |
| No loader string found | **Settles nothing**: a missing string is not absence; spike 7 decides |
| One host redirects to the other | Record the canonical host; the client follows redirects, as with Flow's own host move |

### Task 3 — Openverse audio API (library source)

- [x] Run anonymous searches on `/v1/audio/` with `license_type=commercial,modification` for three
      effect queries (a door, wind, a crowd).
- [x] For each result, record `url`, `filetype`, `duration`, `license`, `license_version`,
      `creator`, `attribution`, `foreign_landing_url` and `source`.
- [x] Download one file per `source` and check with ffprobe whether `url` is the full file or a
      preview (duration and bitrate against the reported values).
- [x] Record the anonymous rate limit from the response headers and the official documentation.
- [x] Record whether the `length` filter and the reported `duration` are precise enough to pick
      a recording that fits a cue without cutting it (addendum in the findings doc: duration
      buckets only; exact fit is a trim or loop).

| Outcome | Reading |
|---|---|
| `url` is the full file for every source | A library source downloads directly |
| A preview for some sources | The library source records the landing page and refuses those sources, or the user fetches them by hand |
| Anonymous limit too low for a plan of about 20 sounds | Registration becomes part of the setup docs |

### Task 4 — Open-weights sound models (#1797)

- [x] Read the licence file published with each model (the model card's licence, not a
      third-party summary): Stable Audio Open, MMAudio, Woosh.
- [x] Record the commercial-use terms, any revenue cap, and whether the weights are gated.

| Outcome | Reading |
|---|---|
| A model allows commercial use without a cap | A local adapter candidate; a run spike follows in the film tooling stack, not in this repository |
| Commercial use only under a cap or not at all | The adapter may still be offered, with the licence named in its docs and output metadata |
| No usable licence | No open-weights adapter now; the port stays ready for one |

### Task 5 — HAR harness on a non-Flow host (#1539)

- [x] Confirm a Chrome profile signed in to Flow Music can be observed: done in-process with
      `scripts/dev/spike_flow_music_signin.py` instead of the HAR harness. Flow Music has its own sign-in, separate from the Flow profile.
- [ ] Record any harness change needed (target URL, allowed hosts in the summary script).
- [ ] From a gflow profile already signed in to Google (repeat sign-in after the first consent is not measured; the second run reused an existing session), start Flow Music's "Sign in with Google"
      and record whether it completes without interaction after the first consent. The public
      bundle shows sign-in is Supabase `signInWithOAuth` with `provider: "google"` through
      `sb.flowmusic.app`, requesting the scope
      `https://www.googleapis.com/auth/subscriptions.thirdparty.googleone.eligibility`, and no
      SAPISID header anywhere, so Flow's own credentials are not expected to be accepted directly.
- [x] Record the session it yields (access-token lifetime, refresh token) and whether the
      refresh request renews it with no browser.

| Outcome | Reading |
|---|---|
| Sign-in completes silently in the gflow profile, refresh works without a browser | One automated sign-in per profile, then pure REST; no second login for the user |
| A consent or account-chooser screen every time | `gflow auth login` gains an interactive Flow Music step |
| Refresh needs the browser | Every session renewal opens the profile headless, like Flow's headless mint |

### Task 6 — ElevenLabs sound-generation contract (#1797)

- [x] Read the subscription (`GET /v1/user/subscription`), generate one 2-second sound with an
      explicit `duration_seconds`, then read the subscription again.
- [x] Record the credit debit, the returned media type, the ffprobe duration against the request,
      and the reply headers.
- [x] Record the refusal shapes without spending: an invalid key (401), and an out-of-range
      duration (expected 422).
- [ ] Record from the API reference which controls the endpoint documents beyond text,
      duration and prompt influence (for example a loop option), and test one only if it is
      documented.
- [x] Write `scripts/dev/spike_elevenlabs_sound.py`. The key comes from the environment and is
      never printed.

| Outcome | Reading |
|---|---|
| Debit equals 2 × the published per-second rate | The quota floor is in characters per second of sound; `--dry-run` can quote a plan |
| Debit is a flat per-generation amount | The quota floor and the dry-run quote count generations, not seconds |
| Duration within ±0.1 s | The live test's tolerance is ±0.1 s |

### Task 7 — Flow Music wire (#1539)

Runs only if Task 1 allows it, and after Tasks 2 and 5.

- [x] Drive one song generation: once by hand in a gflow profile
      (`scripts/dev/spike_flow_music_generate.py`), once scripted through CDP
      (`scripts/dev/spike_flow_music_generation_cdp.mjs`), which also captured POST bodies and
      the event stream.
- [x] Record: the generate request and its body; any anti-bot token (none seen); the job state
      (event stream plus a status route); the download URL (public, unsigned). The credit
      debit is not isolated (530 to 525 covered a song and a music video); the sign-in token's
      lifetime and refresh are in the sign-in spike.
- [x] Record the controls the composer offers a film score needs. Target length, instrumental,
      seed and stems are not request fields; the agent rewrites the prompt. Extend and stems
      were not exercised.
- [x] Measure the delivered track's duration against the requested one with ffprobe: 30 s asked,
      59.3 s delivered.
- [x] Replay the credit and model reads outside the browser (done in the sign-in spike, 200
      with the bearer token).
- [ ] Record the refusal shapes seen (expired session, quota, content policy) where they occur
      naturally. None occurred; none is provoked with spend.
- [x] Share only redacted output. Both captures redact before writing and stay in
      `_spike_out/`.

| Outcome | Reading |
|---|---|
| No anti-bot token, direct reads accepted | Pure HTTP for reads after one browser sign-in (generation outside the browser is measured in the open-questions spike, #1832); `/gflow:predict` on that transport |
| A token is required at generate | The headless-mint pattern used for Flow; `/gflow:predict` weighs it |
| Direct reads refused outside the browser | UI or in-page transport only; `/gflow:predict` decides whether #1539 is worth it |

## After the spikes

- **#1797:** `/gflow:scenario`, then a feature plan. The ElevenLabs adapter is the first adapter
  of a sound-generation port; Task 4 decides whether a second is planned.
- **#1539:** `/gflow:predict` with Task 7's verdict, then `/gflow:scenario`. Music shares the plan
  file, manifest, keep-unless-forced behaviour and quota pre-flight with #1797, behind its own
  port, because a song (lyrics, vocals, minutes) is not a sound effect (seconds).
- **Library source:** a new issue from Task 3, if its reading allows a direct download.

## Decision log

- **#1539 is not part of #1797.** Flow Music is a separate product with its own host, sign-in
  and credits; it fills the film score, not the per-take effects.
- **Sound is resolved by the movie pipeline, not only by standalone commands.** `gflow audio
  generate` and the Flow Music command are the standalone faces of the same adapters the
  pipeline calls for each `source`, so a sound made by hand and a sound made in a film run are
  recorded the same way.
- **Every adapter returns a file plus the same provenance record.** Adapters keep their own
  ports (generate and search are different contracts); only the result is shared.
- **Terms are read before any capture.** A prohibition makes every other #1539 spike moot.
- **A sound library is a separate port from generation.** Search and download, with a licence
  and attribution recorded per file, is a different contract from generate.
