# Plan: a soundtrack for every gflow movie

**Goal:** a gflow movie can carry sound: effects and ambience per take, and a film score, each from a
declared `source`, with a predictable length, a recorded provenance and licence, and the same contract
whatever the source.

**Issues:** #1797 (sound generation), #1722 (sound and score in `movie.toml`), #1539 (Flow Music), and a
library-source issue filed in Task 4.

**Evidence:** the [audio spikes plan](../2026-12-05-audio-spikes/PLAN.md) and its findings:
[sources, terms and licences](../../spikes/2026-12-05-audio-sources-terms-hosts-libraries-licences.md),
[ElevenLabs sound generation](../../spikes/2026-12-05-elevenlabs-sound-generation.md),
[Flow Music sign-in and direct reads](../../spikes/2026-12-06-flow-music-signin-and-direct-reads.md),
[Flow Music generation wire](../../spikes/2026-12-06-flow-music-generation-wire.md).

Each task is one pull request off `develop`, run through the project lifecycle (`/gflow:workflow`:
scenario, plan, test-first implementation, `/gflow:check`, review, e2e, MCP twin).

## Shared contract

Every audio source returns a file and one provenance record:

| Field | Meaning |
|---|---|
| `source` | the concrete provider that delivered the file: `elevenlabs`, `openverse`, `flow-music`, or `file` |
| `prompt` / `query` | what was asked for |
| `licence` | the licence of the delivered file (a generator's output terms, or the library item's licence) |
| `attribution` | the attribution line a licence requires, or empty |
| `cost` | the provider's own cost unit and amount, or none |
| `requested_seconds` / `delivered_seconds` | the length asked for and the length delivered after any trim or loop |
| `public_url` | set when the provider keeps the file reachable by URL |

Generation and library search are separate ports. The domain holds the record and the rules; adapters do
the I/O. A provider's own limits (ElevenLabs' 0.5–30 s range) live in its adapter, not in the domain, so a
source with other limits fits behind the same port.

In `movie.toml`, an effect's or cue's `source` names how it is obtained: `in-clip` (the generated video's own
audio), `file` (a local recording, including foley), `elevenlabs`, `library`, or `flow-music`. The
provenance record names the provider that delivered it. `in-clip` audio gets a record whose `source` is
`flow` (the video generator), whose licence is Flow's output terms, whose cost is included in the video's
own charge (none is recorded separately) and whose length is the clip's.

## Decision log

| Decision | Rationale | Consequence |
|---|---|---|
| The quota check for ElevenLabs sums the `character-cost` reply header; it does not pre-read `GET /v1/user/subscription` | The spike measured `character_count` unchanged after a billed request | #1797's proposed `--min-remaining` pre-flight becomes a cap on summed cost |
| Every billed audio command takes `--max-credits` (MCP `max_credits`), counted in the provider's own unit | One name across gflow's billed commands, as on video | The cap is checked before each request against the sum spent so far plus the next request's expected cost |
| Live audio tests are opt-in (`e2e_audio`, `GFLOW_CLI_E2E_RUN_AUDIO=1`), like `e2e_video` | They spend provider credits and need a provider key | CI runs their offline twins; the live run is recorded in the PR |
| Flow Music is a source of `gflow audio generate` as well as of a movie score | #1539 asks for music generation from the CLI and MCP directly | Task 5 adds it to the plan file's per-sound `source` |
| Flow Music sign-in is `gflow auth login --music` on an existing profile | One profile, one place for sign-in, renewal and status | No new command group |
| A Flow Music score requires `--allow-public-clips` (MCP `allow_public_clips`) | Flow Music keeps clips reachable by anyone with the URL by default | Without the flag the run refuses before any request and names the reason |
| Library results under CC0, CC BY and public domain are accepted; CC BY-SA needs `--accept-share-alike` (MCP `accept_share_alike`); NC and ND are refused | Share-alike binds the whole movie's licence; NC and ND do not permit a commercial or edited film | The provenance record carries the licence and attribution for every accepted item |
| A source whose length cannot be requested (Flow Music) is trimmed or looped to the requested length | Predictable length is part of the contract | `requested_seconds` and `delivered_seconds` are both recorded |

## Task 1 — `gflow audio generate` with the ElevenLabs adapter (#1797)

**Tier:** complex

- Domain: the sound plan (id, prompt, seconds greater than zero, optional influence, optional `source`), its validation, the provenance
  record above, the manifest statuses (`made | kept | planned | skipped | failed`).
- Application: `SoundGenerator` port and the generate-sounds use case (keep unless `--force`, `--dry-run`
  with no key and no request, `--max-credits` on summed `character-cost`, halt on an authentication, quota or
  schema refusal).
- Adapter: ElevenLabs `POST /v1/sound-generation` (0.5–30 s enforced here), key from the environment, never
  printed.
- Before the adapter: record from the ElevenLabs API reference which controls the endpoint documents
  beyond text, duration and prompt influence (for example looping), as a note in the spike doc.
- CLI `gflow audio generate PLAN [--force] [--dry-run] [--max-credits N] [--json]`; MCP twin in
  `mcp/audio_tools.py`; docs; an opt-in `e2e_audio` test (2 s sound, ffprobe duration, manifest).

## Task 2 — sound and score in `movie.toml` (#1722)

**Tier:** complex

**Depends on:** Task 1

- Manifest: per-take `sound` (`ambience`, `effects` `{at, what, source}`, `in_clip`) and a film `score`
  (`cues` `{id, from, to, mood, intensity, source}`, `hits` `{at, kind, cue}`), validated before any request.
- `movie run` resolves each effect and cue through its source (Task 1's port for `elevenlabs`, a local
  `file`), records provenance in the run manifest, and the assembly places effects on their takes, lays
  cues on the film timeline and ducks music under speech.
- Plan output lists each take's sound and the film's cues and hits; the validation warnings and the
  six-category direction checklist from #1722.
- MCP `gflow_movie_run` carries the same manifest; docs; e2e on a fixture measuring levels at cue times.

## Task 3 — Flow Music open questions (spike)

**Tier:** complex

- Whether `POST /__api/producer/tool-call` can call `audio__create_song` directly, without the agent
  rewriting the prompt.
- The per-song debit: one balance read, exactly one song, one balance read.
- How a non-interactive client avoids or answers `clarifying_questions`.
- Flow Music commercial rights per plan.
- Findings go to a new spike doc; the scripts stay under `scripts/dev/`.

## Task 4 — library source (Openverse)

**Tier:** complex

**Depends on:** Task 1, Task 2

- File the library-source issue first.
- Spike the Openverse `length` filter before building the length rule.
- Domain: licence policy (above), attribution line; application: `SoundLibrary` port and a search-and-fetch
  use case; adapter: Openverse (anonymous, 100 requests a minute, 1,000 a day).
- CLI and MCP twins; the `library` source in `movie.toml` (Task 2) resolves through it; docs; e2e.

## Task 5 — Flow Music source (#1539)

**Tier:** complex

**Depends on:** Task 1, Task 2, Task 3, Task 4 (both edit the movie manifest and run; they run in turn)

- `/gflow:predict` first (a transport, an auth surface and a schema change), with Task 3's findings.
- `gflow auth login --music`: one interactive sign-in stored in the profile; renewal with no browser that
  persists the rotated refresh token; owner-only storage; never logged.
- Adapter behind Task 1's port: generate, poll, download; trim or loop to the requested length; refuse
  without `--allow-public-clips`; `--max-credits` from Task 3's per-song debit; `source = "flow-music"` in
  `gflow audio generate` plans and in `movie.toml` cues.
- CLI and MCP twins; docs; e2e.
