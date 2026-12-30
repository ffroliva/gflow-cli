# Direct HTTP transport (`direct_http`, the default)

`direct_http` sends the measured image and video request shapes to `flow.google.com` as direct
HTTP requests to Flow's own `batchexecute` RPCs instead of driving the composer page. Chrome is
still started, **headless**, for one thing: it mints the reCAPTCHA token and holds the signed-in
session. It does not type the prompt, open the settings pane or click Generate.

It is the default transport since v0.108.0. A request it cannot build exactly is routed to the
`ui_automation` transport, which drives Flow's UI in a headed browser, **before** the browser
starts. Which command opens which kind of browser is listed in
[BROWSER_MODES](BROWSER_MODES.md).

## Turning it off

```bash
GFLOW_CLI_TRANSPORT=ui_automation gflow image t2i "a paper boat on a pond"
```

`GFLOW_CLI_TRANSPORT=ui_automation` (in the environment or `.env`) is the kill switch: every
request then drives Flow's UI, headed, as before v0.108.0. `--transport ui_automation` does the
same for one image command, and `"transport": "ui_automation"` for one `gflow run` config.

The routing applies to `gflow image t2i` / `i2i` / `generate`, `gflow video t2v` / `i2v` /
`generate` / `chain`, `gflow video upscale`, `gflow image upscale`, each row of `gflow run`, and the MCP tools
(in-process and as queued jobs). `gflow image batch` and `gflow movie run` drive Flow's UI.

## What it serves

A request goes direct only when every slot of the frame it needs has been measured against
Flow's own submit. Everything else is routed to `ui_automation` before the browser starts.

### Images (`ogiZ0b`)

| Request | Direct | Measured by |
|---|---|---|
| Text-to-image, model `nano2` / `nano21` (sent as `BELUGA`) | yes | 10 consecutive live generations |
| Text-to-image, model `nano2-lite` (`HARBOR_SEAL`), 9:16 aspect (the CLI default; the MCP image tool defaults to 1:1, so an MCP call goes direct only with `aspect="9:16"`), count 1, no reference, no character | yes | one live generation on direct `ogiZ0b` (768x1376 for `HARBOR_SEAL`), with the model name sent in the measured request and an image returned; the spike did not separately prove which model rendered it ([#1549](https://github.com/ffroliva/gflow-cli/issues/1549)) |
| Text-to-image, model `nano3` (`BELUGA_THINKING_MED`), any of the five classic measured aspects (`9:16`, `16:9`, `1:1`, `4:3`, `3:4`), count 1, no reference, no character ([#1922](https://github.com/ffroliva/gflow-cli/issues/1922), [#2142](https://github.com/ffroliva/gflow-cli/pull/2142)) | yes (including MCP's default `1:1`) | `9:16` (1530x2720) measured in #1922; contributor-reported live generations on direct `ogiZ0b` at `16:9` (2720x1530), `3:4` (1752x2336), `1:1` (2048x2048), and `4:3` (2336x1752), 0 Veo credits (per-model daily image quota applies) |
| One image reference from another project (or uncatalogued) with `nano2-lite` or `nano3` (`9:16`, count 1) ([#1906](https://github.com/ffroliva/gflow-cli/issues/1906), [#1922](https://github.com/ffroliva/gflow-cli/issues/1922)) | yes, and only direct | one live generation each at `9:16` from an image of another project, the reference visible in the result (`nano3` returned 1530x2720); cross-project 1-ref requests outside `9:16` are not enabled on direct HTTP and stay on the UI path (exit 36) |
| One image already in the project: captioned or not, inside a collection or not, with `nano2-lite` or `nano3` at `9:16` (count 1); or one captioned (non-blank caption) in-project image with `nano3` at `16:9`, `1:1`, `4:3`, or `3:4` (count 1) ([#2111](https://github.com/ffroliva/gflow-cli/issues/2111), [#2332](https://github.com/ffroliva/gflow-cli/pull/2332)) | yes | live generations at `9:16` with `nano2-lite` and `nano3` (1530x2720; captioned ones inside a collection on 2026-12-28); contributor-reported live generations for 1 captioned in-project reference with `nano3` at `16:9` (2720x1530), `3:4` (1752x2336), `1:1` (2048x2048), and `4:3` (2336x1752), reference visible, 0 Veo credits (daily image quota applies); uncaptioned 1-ref `nano3` outside `9:16` is not enabled on direct HTTP (exit 36) |
| Other `nano2-lite` or `nano3` requests outside the model-specific rows | no | The composer handles supported requests. A foreign or uncaptioned UUID that requires direct HTTP fails before submission with exit 36. |
| Aspect 9:16, 16:9 | yes | live generations (768x1376, 1376x768) |
| Aspect 1:1, 4:3, 3:4 | yes | captures of Flow's own submit |
| Aspect 8:1, 4:1, 21:9, 3:2, 5:4, 1:8, 1:4, 2:3, 4:5 ([#1967](https://github.com/ffroliva/gflow-cli/issues/1967)) | no | wire codes unmeasured; routed to Flow's UI aspect dropdown |
| Count 1 to 4 | yes | live generations: 2, 3 and 4 entries in one request returned 2, 3 and 4 images |
| One image already in the project, referenced through its catalog record, inside a collection or not, whether or not its local file is kept, count 1 to 4 | yes | live ref generations (2, 3 and 4 entries returned 2, 3 and 4 images); one inside a collection with its local file kept (2026-12-28) |
| One image already in the project with no stored caption, sent with the stand-in chip caption `image` ([#1906](https://github.com/ffroliva/gflow-cli/issues/1906)) | yes | a live generation in the image's own project (`nano2`), the reference visible in the result; other aspects and counts are allowed as interpolation from the measured `nano2` reference rows, not each measured |
| One image from another project of the account, or one gflow never catalogued, by its media id, model `nano2` ([#933](https://github.com/ffroliva/gflow-cli/issues/933)) | yes, and only direct: when the direct route cannot start, the run stops naming the cause (exit 11) instead of falling back to the composer, whose picker cannot select it | live generations from an image of another project; an unknown id answered NOT_FOUND with no image made (exit 32) |
| One `--reference-entity` with its `--reference-entity-name`, count 1 to 4 | yes | live generations: 2, 3 and 4 entries returned 2, 3 and 4 images |
| A local `--ref` file | decided after upload or reuse | The default transport tries the `maseQ` upload directly, with the UI as fallback. An existing in-project upload can supply its UUID without another upload. Once all IDs are available, the same routing rules apply. The browser keeps its [launch mode](BROWSER_MODES.md). |
| A `gflow run` row with a `"ref"` or a character | no | whether the reference can be sent direct is known only once the referenced image exists in the project, after the route is chosen |
| An `@Name` mention of one character, with no other reference | yes | the name is matched (trimmed, case-insensitive) against the project read, then sent as a `--reference-entity` is; no match is `reference-not-found` (exit 32, nothing submitted); several matches go to the UI picker ([#1682](https://github.com/ffroliva/gflow-cli/issues/1682)) |
| `nano-pro`, `image4` (alias `imagen4`) | no | retired by Flow; refused before submit (exit 11, `charged: no`, #2068). `nano-pro` works with `--provider gemini`, which does not use this transport |
| 2 to 4 distinct captioned image references with `nano2`, 9:16, count 1: images in the project (inside a collection or not), images from another project, or both ([#1906](https://github.com/ffroliva/gflow-cli/issues/1906)) | yes; with one from another project, only direct | Flow's own two-reference submit captured (one chip per image, a two-space text run between them); live generations with 2 references (both from another project, both in the project), 3 (mixed) and 4 (mixed, all in the project, all from another project), the references visible in the result. Local `--ref` files are uploaded first and then sent the same way: 2 new files, and 2 already uploaded ones inside a collection, each measured on 2026-12-28. Counts and mixes between those points (for example 2 mixed, or 3 all in the project or all from another project) are allowed as interpolation between measured points, not each measured |
| 2 to 5 distinct captioned image references with `nano3` at `3:4` (count 1, in-project or cross-project), or 2 distinct captioned in-project references with `nano3` at `9:16`, `16:9`, `1:1`, or `4:3` (count 1) ([#2142](https://github.com/ffroliva/gflow-cli/pull/2142)) | yes; at `3:4` with one from another project, only direct | live generations at `3:4` with images uploaded into the same project and passed by media id: 2 (3 runs), 3 (CLI), 4 (10 runs) and 5 (6 CLI runs + 1 MCP run) returning 1752x2336 (cross-project at `3:4` is unmeasured and retained from #2142); contributor-reported live generations for 2 captioned in-project references at `9:16` (1530x2720), `16:9` (2720x1530), `1:1` (2048x2048), and `4:3` (2336x1752), both references visible, 0 Veo credits (daily image quota applies). 3 to 5 references and cross-project 2-reference requests outside `3:4` are not enabled on direct HTTP |
| More references than those rows, several references with count above 1, another aspect or another model, the same reference twice, several characters, or a ref plus a character | no | not measured |
| Agent-mode instructions, `--thinking-level`, or `--ui-mode agentic` | no | not captured |
| `--resolution` (`1k`/`2k`, `nano3`, #1985) | no | not measured: the UI run carries it as `Z9cAtf` entry slot 17 (2 = 2K, 1 = 1K), but no direct body with it has been sent |

### Video (`YhhmEf`, `eb1hJf`) and upscale (`p0UkFb`)

| Request | Direct | Measured by |
|---|---|---|
| Text-to-video, `omni-1.2-flash`, 4 s, 360p, 9:16 or 16:9, count 1 | yes | the app's captured frame replayed and accepted, headless and headed ([spike](superpowers/spikes/2026-11-27-direct-video-and-headless-mint.md)) |
| Text-to-video with no `--model` | when the model selected in the account's Flow settings forms a measured key | the default frame sends no model; Flow uses the account's last selection |
| Image-to-video from a **local** start frame, Veo 3.1 Lite (the default i2v model), 9:16, no `--duration` / `--resolution` | yes | the app's captured default frame replayed and accepted; the frame is uploaded with `maseQ` first |
| A start frame whose JPEG EXIF orientation is a quarter turn | no | the crop box for a rotated image is not measured |
| An end frame, a start frame already in the project, references, a character, count above 1, or any other model, duration, resolution or aspect | no | not measured |
| Any video with a credit cap (`--max-credits`, `GFLOW_CLI_MAX_CREDITS`, MCP `max_credits`) | no | the cap is checked against Flow's quote, which only the UI shows |
| `video upscale` at 1080p, 720p or 270p of a clip with a workflow id and a 16:9 or 9:16 aspect, any model or duration | yes | 1080p and 720p of a clip below 720p send `p0UkFb` (token minted headless); the 720p original (`as29s`) and the 270p GIF (`QZasKb`) are token-free reads ([spike](superpowers/spikes/2026-12-07-direct-video-upscale-scales.md)); a throttle (gRPC 8, HTTP 429) is exit 4, and a transient error (gRPC 13, 14) at 1080p or 720p is `charged: no`, `next_action: retry` ([ERRORS](ERRORS.md)) |
| The same at 4K | by decision, not measured | no Ultra account; a credit cap, a refusal before acceptance, or a catalog row the project listing did not confirm ([#1900](https://github.com/ffroliva/gflow-cli/issues/1900)) keeps the download menu; a throttle (gRPC 8, HTTP 429) does not, and is exit 4 at every scale ([ERRORS](ERRORS.md)) |
| A clip the local catalog lacks, or records without a workflow id or aspect | yes, when the project listing names them | `Zzl0ze` read with no browser gives the current workflow and, at `record[5][6][1][0][4]`, the `p0UkFb` aspect slot (92/92 clips, two accounts, `scripts/dev/spike_upscale_browserless_reads.py`); otherwise, and for 4K (whose existing-export check keys on an unmeasured id), the download menu |
| A catalogued clip whose row names another workflow than the project listing (the clip was extended in Flow after it was catalogued), or lacks the aspect | yes, on the listing's workflow and aspect | the listing is read before routing whenever the direct read is available, and its current workflow wins over the catalog row ([#1900](https://github.com/ffroliva/gflow-cli/issues/1900)); live-verified at 270p and 720p. At 4K, which spends credits, such a clip keeps the download menu, and so does any catalogued clip whose workflow and aspect the listing did not confirm (the listing unreadable, or the direct read off). A newer workflow the listing names but cannot route (not a video, or an unmeasured aspect) goes to the download menu at every scale. Below 4K, when the listing cannot be read (a throttle included), or the direct read is off (`GFLOW_CLI_WIRE_READS=0`; off by default on macOS), the catalog row routes the upscale (the token-free reads with no browser) and can still name the pre-extension workflow; with a proxy configured no clip goes direct. Every direct upscale reads the listing first, which shares Flow's throttle window |
| The listing confirms the workflow but cannot confirm the aspect ([#1929](https://github.com/ffroliva/gflow-cli/issues/1929)) | Token-free reads only | A listing on 30 December 2026 showed the matching workflow and a known aspect slot but an unrecognized model key. The 270p GIF and 720p original remain readable. For 720p and 1080p, including the default 1080p choice, gflow polls a running export and downloads a completed one without a browser. A poll or download failure then ends the command. Only a new export needs the menu because a direct submission would send the unconfirmed aspect. |
| The token-free reads (270p GIF, 720p original, an export Flow already holds) | with no browser at all | sent with the profile's saved cookies and `at` when `GFLOW_CLI_WIRE_READS` is on and no proxy is configured; read failures, including throttling (HTTP 429 or Flow's in-band code 8), usually hand off to the browser. The preceding row describes the exception for an existing export |
| A square clip | no | Flow offers no square video (16:9 and 9:16 only, re-measured 2026-12-08), so no such clip can be measured; an unmapped aspect keeps the download menu |

### Image upscale (`SPrCad`)

| Request | Direct | Measured by |
|---|---|---|
| `image upscale --scale 2k` on flow.google.com | yes | the menu's captured request replayed with a freshly minted `IMAGE_GENERATION` token, 3/3 on each of two accounts, 0 credits ([spike script](../scripts/dev/spike_direct_image_upscale.py), #1592) |
| The same request with no token (cookies and `at` only) | no | refused as `PUBLIC_ERROR_UNUSUAL_ACTIVITY` on both accounts |
| `image upscale --scale 4k` / `--scale 8k` | yes | measured once on one Ultra account (2026-12-09, 0 credits; Ultra only; may spend credits); resolution `2` and `3` are the values Flow's bundle maps to 4K and 8K, and 8K is offered for Nano Banana 3 images. A request Flow refuses before upscaling anything falls back to the download menu |
| `image layers` (`b7qELb`) on flow.google.com | yes | splits one image (local upload via `maseQ` or Flow media UUID) into full-canvas layers with a freshly minted `IMAGE_GENERATION` token, then fetches signed layer URLs via `as29s`; 0 Veo credits (paid Google AI plan required) |
| `image svg` (`NY6MHc`) on flow.google.com | yes | generates a structured layered SVG (`SVG_EDITOR` applet context, `<g>` + `<text>` + aligned RGBA PNGs) from prompt + up to 14 combined images with a freshly minted `IMAGE_GENERATION` token; 0 Veo credits (paid Google AI plan required) |

The reply carries the image itself (base64 JPEG), so there is no record to poll and nothing to
reuse. One of the two accounts refuses a token minted in a headless browser for this request,
in Flow's own page and over direct HTTP alike, and accepts one minted in a headed browser; under
`auto` the retry after a refusal therefore runs headed. A request that could not be sent (a
failed mint or session read) falls back to the download menu; one that was sent is never resent.
An image upscale spends nothing until Flow answers with the image, so Flow refusing it is
`charged: no`: a 2K refusal with a named reason is exit 22, a 4K refusal (an error frame or an
HTTP 4xx) or a gRPC 3 refusal at either scale goes to the download menu, and gRPC 8 or HTTP 429
is a rate limit, not resent. Any other failure after the send (a lost reply, HTTP 5xx, a
transient gRPC 13 or 14) is `charged: no`, `next_action: retry` at 2K and keeps `reconcile` at
4K. The image's long edge is checked against the scale before it is saved: at least 2000 px for
2K (the measured output of a 768x1376 image is 1536x2752), at least 3000 px for 4K,
and at least 6000 px for 8K (a 2048x2048 image measured 4096x4096 and 8192x8192; the 6000 px floor is
extrapolated from that one run); a smaller image is a `WireFormatError`, not resent (#1894).
The download-menu route applies the same size check before saving (#2130).

### Every request

| Condition | Direct |
|---|---|
| A configured proxy (gflow's, the environment's or the OS's) | no: the browser and the request could leave by different routes |
| An account served on labs.google, or `GFLOW_CLI_FLOW_HOST=labs.google` | no |

## Failure behaviour

The outcome of a direct attempt is decided by **phase**: whether any byte of the billed request
had left the process when it failed.

| What happens | Charged | Result |
|---|---|---|
| The browser's cookies, the session tokens or the reCAPTCHA mint are unavailable, or the connection cannot be opened | no: nothing was sent | the same request runs on `ui_automation` in a new headed browser; the submit checkpoint is written first, so a cancel still applies |
| Flow answers HTTP 200 with an error frame carrying `PUBLIC_ERROR_UNUSUAL_ACTIVITY` and no generation record | no | the request is sent **once** more, with a token from a new headless browser process ([the retry rule](BROWSER_MODES.md#the-retry-rule)) |
| The second attempt is refused the same way | no | final: `WafRejectionError` (exit 10), `charged: "no"`, `retryable: false`, `next_action: "wait"`; for a video upscale the hint also asks the person to check the clip's download options ([Refusals observed](#refusals-observed)) |
| The new browser process for the retry cannot start | no | `RelaunchFailed` (exit 15), `charged: "no"`, `next_action: "retry"`; its detail names the refusal |
| The `jwpduf` status poll, or the `as29s` read of the finished clip's URL, after the submit was accepted, answers with an error frame carrying `PUBLIC_ERROR_UNUSUAL_ACTIVITY` | maybe | the run stops at once: `WafRejectionError` (exit 10), `charged: "maybe"`, `retryable: false`, `next_action: "reconcile"`; it is not resent ([#1569](https://github.com/ffroliva/gflow-cli/issues/1569), [#1597](https://github.com/ffroliva/gflow-cli/issues/1597)) |
| A redirect, HTTP 401 or HTTP 403 after the request was sent | maybe | the run stops; it is not resent |
| A timeout, a dropped connection, any other HTTP status, or any other failure while polling or downloading | maybe | the run stops with `next_action: "reconcile"`; gflow does **not** resend, because Flow may have made the media |
| Flow refuses the prompt | no | the same refusal error as the UI path |
| The reply holds fewer images than requested | yes | the returned images are saved and the run succeeds with a `client.images_missing` warning, as when the UI path reads Flow's reply ([USAGE](USAGE.md#json-output---json)) |
| A planned direct video meets a balance of 0 | no | exit 37 before any browser starts |

Every rejected submit reply drops the cached session token, so a stale one cannot stick in a
long-running MCP server or worker; a refusal of the `jwpduf` poll or the `as29s` read after an
accepted submit does not drop it. A reCAPTCHA mint is retried for up to 10 seconds while the
page loads its reCAPTCHA script, because a mint spends nothing. The armed page is reused for the
life of one command, or of one MCP tool call or worker job (a long-running `gflow serve` or
`gflow mcp run` opens a new browser session per job); a page idle for more than 600 s re-arms
before it mints, and a page Flow refused is discarded. At most 4 direct submits are in flight per
command or job, and submits refused together share one relaunch.

## What it records

- Each catalog row carries `"transport": "direct_http"` in its `metadata_json`, with `route`,
  `visibility` and `retried`; the same three fields are in `--json` output and MCP results.
- Log events: `direct.frame_built` (for an image, also the media and character ids read back
  from the body it sends: `body_media`, `body_characters`, `entity_ids`), `direct.image_post`, `direct.upload`, `direct.video_post`,
  `direct.video_poll`, `direct.upscale_post` (status and timings), `direct.image_upscale`
  (scale, bytes, timing), `direct.indeterminate` (a
  failure after the send), `direct.fallback_to_ui` (reason), `direct.start_rate_high` (more than
  8 submits started within 120 s on one profile), `mint.rearmed` and `mint.retried`. Set
  `GFLOW_CLI_LOG_LEVEL=INFO` to see them. Tokens, cookies, prompts and signed URLs are never
  logged.

## Refusals observed

On 2026-11-23 the test profile made about 90 image generations in one day. Late in that day
Flow answered some requests with a WAF refusal (exit 10, `WafRejectionError`), on direct and
plain requests alike, including a plain text-to-image with no reference; the identical
request usually went through minutes later. The refusals followed the day's volume, not a
request shape: Flow's own submit for each refused shape was captured and matches what the
direct path sends. Those refusals came back as a refusal reply (exit 10) and nothing was
billed. In the 2026-11-27 spike a refused page stayed refused for 20 minutes, while fresh pages
in new browser processes were accepted, headless and headed alike; that is why such a refusal is
now sent once more from a new headless browser process, and why a second refusal is final.

A video upscale refusal may not be a bot check. On 2026-12-08, on one account, Flow refused
every `p0UkFb` sent (about 40, 1080p and 720p, on three clips; gRPC 7,
`PUBLIC_ERROR_UNUSUAL_ACTIVITY`) from the first request of the day: on the same page, on a new
page in the same browser process, in new processes, headless and headed, and again after 10, 30
and 60 idle minutes. Flow's own download menu on that account did not list 1080p, showed 720p
disabled, and sent no `p0UkFb` at all. On that account, then, the refusal coincided with a scale
the menu did not offer, and none of a new page, process, visibility or cooldown cleared it. A
direct video upscale refused twice therefore also asks the person to check the clip's download
options before the cooldown, and still offers `--browser-visibility headed` when its retry ran
headless ([#1573](https://github.com/ffroliva/gflow-cli/issues/1573),
[probe](../scripts/dev/spike_1573_p0ukfb_refusal_scope.py)). With no `--scale`, the default
1080p refused twice goes to the download menu instead, at 720p or the 270p GIF only; a menu
offering neither keeps the exit-10 refusal
([#1911](https://github.com/ffroliva/gflow-cli/issues/1911)). One account is not a rule: whether
other accounts behave the same, and whether a new page in the same process clears a transient
refusal on an account that is offered the scale, is not measured (no such refusal could be
provoked on demand).

## Speed

Measured on one profile, ten generations each, same prompt and model: the direct path took
a median of 18.6 s from mint to reply, the warm UI transport 20.7 s. Flow's own generation
time dominates both. The case for the transport is that it does not depend on the
composer's DOM, so selector changes and UI locale do not affect it, and that it needs no
visible browser window.

Evidence: direct video, upscale and the headless mint: [`docs/superpowers/spikes/2026-11-27-direct-video-and-headless-mint.md`](superpowers/spikes/2026-11-27-direct-video-and-headless-mint.md); images: [`docs/superpowers/spikes/2026-11-22-direct-image-gate0.md`](superpowers/spikes/2026-11-22-direct-image-gate0.md); counts 2 to 4 with one reference or character: [`docs/superpowers/spikes/2026-11-25-direct-image-multi-count-ref-character.md`](superpowers/spikes/2026-11-25-direct-image-multi-count-ref-character.md).
