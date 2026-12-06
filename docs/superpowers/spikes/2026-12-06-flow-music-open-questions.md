# Flow Music: direct tool call, per-song debit and clarifying questions (#1539)

**Questions.** Four questions left open by the Flow Music sign-in spike and the generation-wire
spike (both dated 2026-12-06, in the audio spikes work for #1539):

1. Can `POST /__api/producer/tool-call` call `audio__create_song` directly, without the agent
   that rewrites the prompt?
2. What does exactly one song debit?
3. What does `client_context.clarifying_questions` do, and how can a non-interactive client
   avoid or answer a clarifying question?
4. What do the Flow Music terms say about rights in generated music, per plan?

**Method.** [`scripts/dev/spike_flow_music_open_questions.py`](../../../scripts/dev/spike_flow_music_open_questions.py),
readings pre-registered in its docstring before the billed run. 2026-12-06.

- **Bundle ($0, signed out).** The script downloads the JavaScript chunks the site serves
  (79 chunks reached from the entry page) and records the code around the tool-call, compose
  and clarifying-question paths.
- **Reads ($0).** Balance (`GET /__api/billing/credits`), tier
  (`GET /__api/billing/subscription`) and `GET /__api/producer/tools`, with the bearer token from
  Python.
- **Billed run (one song).** Two balance reads, one `POST /__api/producer/tool-call`, the job's
  event stream, the status route, `POST /__api/clips`, a plain download of the `.m4a`, ffprobe,
  then a balance read on completion and another 90 s later.
- **Account.** The billed run used the account with a Google One plan
  (`subscription_tier: plus`). No gflow profile held a Flow Music session for that account, so
  the session was taken from a separate browser already signed in to Flow Music and piped to
  the script on stdin. That route does no refresh, so the browser's session was not rotated.
  The script's `read` path was first run on a gflow profile of the free-tier account under its
  `ProfileLease` as a control (`subscription_tier: free`, 6,300 tokens).
- **Public pages ($0)** for question 4, listed with their URLs below.

Captures, the raw event stream and the audio stay in the gitignored `scripts/dev/_spike_out/`.

## Pre-registered readings

| Observation | Reading |
|---|---|
| tool-call 2xx `job_id`; stream has `audio__create_song` success | direct call works, no agent |
| clip record `sound_prompt` equals the one sent | the prompt reaches the model unedited |
| tool-call 400/422, balance unchanged | wrong body shape, unbilled: fix it, do not fall back |
| tool-call 401/403, balance unchanged | refused and unbilled: use the fallback |
| clip within 30 +/- 5 s with `[End - 0:30]` lyrics | the compose form's length control works |
| clip far from 30 s | the length marker is a hint, not a cap |
| balance drop D tokens around exactly one song | per-song debit is D tokens (D / 12 credits) |
| fallback reply carries an `<options>` block | the agent asks even with options off |
| fallback reply calls `audio__create_song` | a fully specified prompt generates directly |

## Observed: the bundle

**The tool-call route and body.** The API client defines
`sendToolCall: e => Fetch("post", "/producer/tool-call", {body: e})`. The conversation calls it as:

```js
apiToolCall({conversation_id: this.id, part: e, client_context: await this.getClientContext()})
// then reads GET /messages/{job_id}/stream?last_id=0
```

`part` is a tool-call part: `{tool_name, args, part_kind: "tool-call", tool_call_id: <uuid>}`.
`conversation_id` is undefined for a new conversation; the stream's `conversation_id` event
supplies one.

**Tool names the client sends directly** (not through the agent):

| Client action | `tool_name` |
|---|---|
| compose form, mode `create` | `audio__create_song` |
| compose form, modes `extend`, `replace`, `cover`, `advanced` | `audio__render_edit` (with a `recipe_id`) |
| trim | `audio__apply_effect` (an effect graph) |
| music video / social video | `video__create_music_video`, `video__create_social_video` |
| embedded-space API `generateSong`, `generateImage`, `splitStems`, `generateVideo`, `writeLyrics` | `audio__create_song`, `image__create_image`, `audio__split_stems`, `video__create_video_clip`, `lyrics__create` |
| compose with the "Lyria agent" | `lyria__write_song_plan`, then `lyria__generate_song` |

**`audio__create_song` arguments from the compose form** (`_constructCreateArgs`):

```json
{"sound_prompt": "<style>[, <bpm> bpm]", "lyrics_id": "<id>", "title": "<title>", "seed": null, "image_id": null}
```

- Instrumental is the lyrics text `[Instrumental]`. A requested length is appended to the
  lyrics as `[End - M:SS]`. A tempo is appended to the sound prompt as `, N bpm`. There is no
  separate length, instrumental or tempo field.
- `lyrics_id` is a UUIDv5 of the lyrics text in the namespace
  `b8f9e3a1-7c2d-4f5e-9a8b-1c3d5e7f9a2b`; the text travels in
  `client_context.lyrics_id_map` as `{lyrics_id: text}`. The derivation is confirmed: the
  earlier capture's server-side lyrics id for `[Instrumental]` equals the UUIDv5 computed here.
- The "Lyria agent" compose form builds `length_s` and `bpm` as separate fields
  (`_constructLyriaAgentComposeFormArgs`); that path ends in `lyria__generate_song`. It was not
  exercised.

**Clarifying questions.** The client context builder is:

```js
function k({ui, alwaysAsk, isEmployee}) {
  const i = {...("questionnaire" === ui && {supports_question_options: true, supports_multi_question_options: true}),
             ...(isEmployee && alwaysAsk && {always_ask: true})};
  return Object.keys(i).length > 0 ? {clarifying_questions: i} : {};
}
```

- The setting is `"off" | "questionnaire"`, default `auto`, which resolves to `questionnaire`.
  With `off` the client omits `clarifying_questions` entirely; it never sends the two flags as
  `false`. `always_ask` is sent only for employee accounts.
- The question is not a separate part or route. The agent writes it into its text reply as
  `<options question="..." delegate="...">` with one option per line; the client keeps at most 5
  options of at most 80 characters. A missing `delegate` defaults to "Your call!".
- A question is pending when the last response carries an `<options>` block and no
  generation tool was called after the last user prompt.
- **The answer is an ordinary message.** A tapped option, a typed reply or the delegate reply is
  sent as a new `user-prompt` part through `POST /__api/conversation` in the same
  `conversation_id` (`sendMessageClarifying`). No answer route was found in the 79 chunks read;
  the only `answer` route there is `/mono/onboarding/answer`, for onboarding.

**Reads.**

| Read | Free-tier account (gflow profile) | Account with a Google One plan |
|---|---|---|
| `GET /__api/billing/subscription` | `free` | `plus`, `plus-monthly` |
| `GET /__api/billing/credits` | 6,300 tokens / 525 credits | 127,980 tokens / 10,665 credits |
| `GET /__api/producer/tools` | **404** `{"detail": "Not Found"}` | **404** |

## Observed: one direct `audio__create_song` call

Request (no `conversation_id` key):

```json
{
  "part": {
    "tool_name": "audio__create_song",
    "args": {"sound_prompt": "calm ambient felt piano, soft warm pads, slow tempo, minimal",
             "lyrics_id": "<uuid5 of the lyrics>", "title": "Spike cue 30s", "seed": null, "image_id": null},
    "part_kind": "tool-call", "tool_call_id": "<uuid4>"
  },
  "client_context": {"song_queue": [], "selected_model": "Lyria 3.5",
                     "lyrics_id_map": {"<uuid5>": "[Instrumental]\n[End - 0:30]"},
                     "ghostwriter_version": "standard", "onboarding_variant": null, "client_platform": "web"}
}
```

| Step | Result |
|---|---|
| `POST /__api/producer/tool-call` | **200** `{job_id}` |
| event stream | `begin`, `conversation_id` (a new conversation), `message` (the tool-call part echoed), `message` (the `tool-return`), `final`; 24.4 s; no agent text |
| `tool-return` content | `status: success`, `operation_id`, `clip_id`, `estimated_time: 35`, `clip_id_b: null`, `a_b_test_id: null` |
| `GET /__api/audio-create-song-status/{operation_id}` | `status: complete` |
| clip record `operation.sound_prompt` | identical to the one sent |
| clip record `lyrics.text` | `[Instrumental]\n[End - 0:30]` |
| clip record `duration.value` | 126.04 s |
| `.m4a` download, no credentials | 200, 1.85 MB; ffprobe **126.08 s** |
| `privacy`, `allow_public_use` | `unlisted`, `true` |

**Balance around the one song:**

| Read (UTC) | Tokens | Credits | Grant entries |
|---|---|---|---|
| 13:11:48 (before) | 127,980 | 10,665 | 3 |
| 13:11:54 (before) | 127,980 | 10,665 | 3 |
| 13:12:22 (on completion) | 127,920 | 10,660 | 3 |
| 13:13:53 (90 s later) | 127,920 | 10,660 | 3 |

The debit is **60 tokens (5 credits)**, booked by the time the clip completed. The grant list
did not change, so no grant landed in the window.

The fallback (`POST /__api/conversation` with question options off) was not run: the direct
call produced the song, and the budget was one song.

## Observed: rights in generated music (public pages, read 2026-12-06)

- `https://flowmusic.app/terms` and `https://www.flowmusic.app/terms` redirect (307) to
  `https://policies.google.com/terms`; no separate Flow Music terms text was found.
- Google Terms of Service (`https://policies.google.com/terms`, version "Effective July 30,
  2026" as served to this location; the country version served can differ), "Content in Google
  services": "Some of our services allow you to generate original content. Google won’t claim
  ownership over that content."
- Same document, "Permission to use your content" > "License": "Your content remains yours,
  which means that you retain any intellectual property rights that you have in your content."
  The licence to Google is "non-exclusive", "royalty-free", covers publishing or displaying
  content "if you've made it visible to others", and includes "using content you've shared
  publicly to promote the services".
- Same document, "Don't abuse our services": no "using AI-generated content from our services to
  develop machine learning models or related AI technology", and no "misleading others into
  thinking that generative AI content was created by a human".
- Generative AI Prohibited Use Policy (`https://policies.google.com/terms/generative-ai/use-policy`,
  last modified December 17, 2024): no content that "Violates the rights of others, including
  privacy and intellectual property rights"; no "Misrepresenting the provenance of generated
  content by claiming it was created solely by a human, in order to deceive."
- Flow Music pricing FAQ (`https://www.flowmusic.app/pricing`), "What terms and usage policies
  apply to music created on Google Flow Music?": "Google doesn't claim ownership of original
  content you create", "you are responsible for ensuring your inputs and use of generated
  outputs comply with applicable laws and third-party rights", and use "is subject to the Google
  Terms of Service and the Generative AI Prohibited Use Policy."
- Plans (Free, Starter, Plus, Member; Google AI Plus, Pro and Ultra include Starter, Plus and
  Member, per `https://support.google.com/flow/answer/17083870`) differ in credits, generations
  and models. No page read states a difference in rights between plans.
- Song sharing (`https://support.google.com/flow/answer/17084348`): "To disable remix, vibes,
  and downloads by others, turn off Allow community remix." This likely corresponds to the clip
  record's `allow_public_use: true` default.
- The quoted strings above were checked against the pages' served text on 2026-12-06.
- Not addressed on any page read: commercial use as such, monetisation, YouTube or Content ID.
  The older Generative AI Additional Terms (`https://policies.google.com/terms/generative-ai`)
  state that they stopped applying on 2024-05-22 except under signed business agreements.

## Reading

- **Pre-registered row "direct call works, no agent" holds.** `POST /__api/producer/tool-call`
  with an `audio__create_song` part generates a song with no agent turn: the stream carries only
  the tool call and its return, and the stored record's `sound_prompt` matches the request (what
  the model itself receives is not observable). The web
  client's own compose form uses this route, so it is a supported path of the product, not a
  side door.
- **Pre-registered row "the length marker is a hint, not a cap" holds in the one sample.**
  `[End - 0:30]` produced a 126 s track (the server may also strip the marker; one sample cannot
  tell). With the agent path (previous spike) "30 seconds" in the prompt gave
  59 s. Neither path delivered the requested length in these two samples; a film cue must be trimmed or looped after
  delivery. `audio__apply_effect` with a `Trim` node is the product's own trim, on the server.
- **Pre-registered row "per-song debit is D tokens" holds with D = 60 tokens, 5 credits,** for a
  126 s instrumental on the plus tier. This matches the earlier free-tier session's 60-token
  drop for one song and one music video, which suggests the video was not debited separately;
  that was not measured.
- **The direct tool call avoids clarifying questions entirely** (measured): it has no agent
  turn, so there is nothing to ask. For the conversation path, the bundle shows the web
  client's "off" state omitting `clarifying_questions` and an answer being a plain follow-up
  message in the same conversation (for example the `delegate` reply, to let the agent choose).
  Whether omitting the key actually stops the agent from asking is not measured.
- **Rights.** Ownership is not claimed by Google on any plan read; the user is responsible for
  lawful use and third-party rights; generated clips default to public use and to an unlisted
  public URL.

## What it means for #1539

- A gflow adapter can generate music predictably over REST with the bearer token:
  `producer/tool-call` + `audio__create_song` + stream or status poll + `clips` + plain download.
  No agent rewrites the prompt, and the cost is readable as a before/after balance difference.
- No length control was honoured in the two samples; the adapter has to trim or loop, locally or with
  `audio__apply_effect`.
- The adapter should default `allow_public_use` off after delivery (a `PATCH /__api/clips/{id}`
  route exists in the bundle; not exercised) if scores are meant to stay private.
- Rights wording for the docs: Google does not claim ownership; the user is responsible for
  compliance; no plan-specific commercial licence is stated.

## Not measured

- The fallback conversation with `supports_question_options: false`: the budget was one song
  and the direct call succeeded. Whether the agent asks a question with the flags sent as
  `false` (rather than omitted) is therefore unmeasured.
- Whether the agent reads `[End - M:SS]` differently from the direct path, or whether
  `lyria__generate_song` with `length_s` honours a length.
- `GET /__api/producer/tools` returned 404 on both accounts; which tool names the server
  accepts beyond `audio__create_song` was not probed by calling them.
- Refusals: no 4xx occurred, so the error shape of a wrong tool name or argument is unknown.
- Whether the per-song debit varies with duration, model (`Lyria 3 Pro`) or tier.
- `PATCH /__api/clips/{id}` for privacy, and how long the public file stays available.
- The remaining Flow Music help articles (spaces, playlists, sessions, feedback, DAW
  instruments) were not read for rights wording.
