# ElevenLabs sound generation: cost, length and refusals (#1797)

**Question.** What does one sound effect from `POST /v1/sound-generation` cost, how exact is
its length, what do its refusals look like, and can `GET /v1/user/subscription` serve as the
quota pre-flight #1797 proposes?

**Method.** [`scripts/dev/spike_elevenlabs_sound.py`](../../../scripts/dev/spike_elevenlabs_sound.py),
readings pre-registered in its docstring. One run on 2026-12-05 on a free-tier account: a
subscription read, one 2.0-second sound (`prompt_influence` 0.3), a second subscription read,
then an invalid duration and an invalid key. The subscription was read once more about three
minutes later. Plan: [`2026-12-05-audio-spikes`](../plans/2026-12-05-audio-spikes/PLAN.md),
Task 6.

## Observed

| Step | Result |
|---|---|
| Generate, 2.0 s | HTTP 200, `content-type: audio/mpeg`, 33,061 bytes, ffprobe duration **2.0 s** |
| Cost | Reply header **`character-cost: 20`**, i.e. 10 per second at this length |
| Subscription before and after | `character_count` **3,423 both times** (limit 10,000), and still 3,423 about three minutes later |
| `duration_seconds: -1` | HTTP **400** (not 422), `detail.status: invalid_generation_settings`, message states the range **0.5 to 30 s** |
| Invalid key | HTTP **401**, `detail.status: invalid_api_key`, `detail.type: authentication_error` |

## Reading

- **The subscription read did not reflect the sound's cost.** On this account the pre-registered
  "debit is 0" row applies: `character_count` cannot serve as #1797's quota pre-flight as
  proposed. The reply's `character-cost` header is the cost that was reported, so the use case
  can add up spend from it and stop at a budget the user sets.
- **Length is exact.** The requested 2.0 s came back as 2.0 s, so the live test can hold a
  tolerance of ±0.1 s, and a cue length can be requested rather than cut.
- **Refusals are distinguishable by `detail.status`:** an invalid setting is 400 and an invalid
  key is 401, and both arrive before any audio, so the run can halt on either without spending.

## Not measured

- Whether `character_count` updates later, on a paid tier, or for a longer sound. One run, one
  free-tier account.
- Whether the cost is linear in seconds. One length was measured; 10 per second is the reading
  at 2 s only.
- The rate-limit (429) and quota-exhausted refusals. Neither was provoked.
- Controls beyond text, duration and prompt influence (for example a loop option).
- Quality. No listening check was recorded.
