# ElevenLabs sound generation: documented controls (#1797)

**Question.** Which controls does the ElevenLabs API reference document for
`POST /v1/sound-generation` beyond the text, the duration and the prompt influence?

**Source.** The API reference page
[Create sound effect](https://elevenlabs.io/docs/api-reference/text-to-sound-effects/convert),
read on 2026-12-06. No request was sent for this note.

## Documented

Beyond `text`, `duration_seconds` (0.5 to 30, or null to let the service choose) and
`prompt_influence` (0 to 1, default 0.3), the reference documents a body field `loop`
(boolean, default false, "whether to create a sound effect that loops smoothly"), a body
field `model_id` (`eleven_text_to_sound_v2`, the default, or `eleven_text_to_sound_v3`),
a query parameter `output_format` (default `mp3_44100_128`, written as
codec_sample_rate_bitrate) and a query parameter `enable_logging` (zero-retention mode,
stated as enterprise-only). The only documented error is 422 with a `detail` list; the
reference documents no response headers, so the `character-cost` header measured in the
sound generation spike (`docs/superpowers/spikes/2026-12-05-elevenlabs-sound-generation.md`)
is an observation, not a documented contract.

## Consequences for `gflow audio generate`

- The adapter sends `text`, `duration_seconds` and, when the plan sets it,
  `prompt_influence`; it leaves the model and the output format at their defaults, so a
  sound is an MP3 (`mp3_44100_128`).
- `loop` and `model_id` are documented but not exposed: no plan field asks for them yet.
- The measured refusal for an out-of-range duration was 400, while the reference documents
  422 for validation; the adapter treats both as a refusal of the request.
