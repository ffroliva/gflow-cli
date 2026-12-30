# Flow `batchexecute` RPC ids

`flow.google.com` does not call a REST API. The app sends every backend call as
`POST https://flow.google.com/_/AiSandboxAngularFrontend/data/batchexecute?rpcids=<id>&bl=<build label>&…`,
with the request in an `f.req` form field and the CSRF token in `at`. The reply is a
`)]}'` envelope of `wrb.fr` frames, one per RPC, each holding a positional JSON payload.
The id usually rides in the URL's `rpcids` parameter, but one submit has been seen naming
it only in `f.req` (`nprQif` on Omni 1.2), so a listener must read the URL **or** the body.
The [2026-09-05 wire spike](superpowers/spikes/2026-09-05-migrated-host-wire-protocol.md)
describes the format.

An RPC id such as `YhhmEf` is Google's internal name for one backend method. Google does
not publish these names, and any Flow release can rename or drop one. The `bl` query
parameter names the frontend build that sent the call, so a new `bl` is the moment to
expect a change. Nightly tracking of the ids against the served app is issue #1218.

**"In served JS"** means the id was found as a literal string in the JavaScript
flow.google.com serves. That check needs no cookies, no browser and no RPC call, so it
covers billed submits without spending anything. The first check ran on build
`boq_labs-ai-sandbox-frontend_20261108.05_p0` and found all 17 ids, with 0 of 200 random
controls matching. The last, on 2026-11-10, found all 17 on `…_20261110.00_p0` and on
the older `…_20260929.10_p1` ([churn spike](superpowers/spikes/2026-11-10-rpc-descriptor-churn.md)). The method is in the
[served-JS spike](superpowers/spikes/2026-11-10-rpc-ids-in-served-javascript.md). The 11
rows added by the [RPC map spike](superpowers/spikes/2026-11-10-rpc-map-ui-actions.md) were
found the same way on build `boq_labs-ai-sandbox-frontend_20261110.00_p0`. On that build the
descriptors read `{Wa:"<id>", …}` rather than `{Xa:"<id>", …}`. Being
present in the JavaScript doesn't prove the payload shape is unchanged. Payload shape is
checked by the e2e tests.

This page lists every id gflow knows: one row each. A cell is either backed by the doc
in its row's Evidence column or by the code line named in it, or it says `unknown`.
Nothing here is inferred. "Billed" is `yes` only where a spike or live-verification
record says a run on that id spent credits or quota, and `no` only where a record says
a run that sent it cost nothing.

`tests/test_flow_wire_rpcs_catalog.py` fails when a module-level `*_RPC`, `*_RPCID`,
`*_RPCS` or `*_RPCIDS` constant in `src/gflow_cli/` names an id with no row here.

| RPC id | Action | UI trigger | Billed | Needs reCAPTCHA | Response shape (short) | Code constant (file:line) | Page-free tested | First seen | Last verified | Status | Renamed from | In served JS | Evidence |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `YhhmEf` | Text-to-video submit | Composer submit (`arrow_forward`) in video mode, no frame or reference bound | yes | yes (token in `f.req`) | `[null, <balance>, [[<media…>]], [[<record>]]]`; record at `[3][0]`, status `6` | `SUBMIT_RPCS`, `api/transports/_mc_common.py:166` | yes (2026-11-27, direct POST, browser mints only) | 2026-09-05 | 2026-11-27 | live | - | yes (2026-11-10) | [wire spike](superpowers/spikes/2026-09-05-migrated-host-wire-protocol.md), [#948 spike](superpowers/spikes/2026-10-06-948-record-slot3-null.md), [lost reply spike](superpowers/spikes/2026-11-04-t2v-lost-submit-reply.md), [direct video spike](superpowers/spikes/2026-11-27-direct-video-and-headless-mint.md) |
| `eb1hJf` | Image-to-video submit (start frame) | Composer submit with a start frame bound | yes | yes (`VIDEO_GENERATION`) | Generation record, status `6` at submit | `SUBMIT_RPCS`, `api/transports/_mc_common.py:166` | yes (2026-11-27, direct POST, browser mints only) | 2026-09-05 | 2026-11-27 | live | - | yes (2026-11-10) | [frames spike](superpowers/spikes/2026-09-05-migrated-frames-attach.md), [v0.69.0](LIVE_VERIFICATION_v0.69.0.md), [v0.83.0](LIVE_VERIFICATION_v0.83.0.md), [direct video spike](superpowers/spikes/2026-11-27-direct-video-and-headless-mint.md) |
| `MZZa6b` | Reference-to-video submit | Composer submit with references attached through the `@` picker | yes | unknown | Generation record; null payload on refusal | `SUBMIT_RPCS`, `api/transports/_mc_common.py:166` | no | 2026-09-05 | 2026-11-07 | live | - | yes (2026-11-10) | [r2v spike](superpowers/spikes/2026-09-05-migrated-r2v-attach-surface.md), [v0.71.0](LIVE_VERIFICATION_v0.71.0.md), [v0.83.0](LIVE_VERIFICATION_v0.83.0.md), [lost submit spike](superpowers/spikes/2026-10-27-lost-video-submit-recovery.md), [Omni 1.2 slider spike](superpowers/spikes/2026-11-07-omni12-duration-slider.md) |
| `nprQif` | Start+end frame (interpolation) video submit; the id was in the URL `rpcids` on 2026-09-17 (Omni 1.1) and only in the body on 2026-11-08 (Omni 1.2) | Composer submit with a start and an end frame bound | yes | unknown | Embeds the standard generation record | `INTERPOLATION_SUBMIT_RPC`, `api/transports/_mc_common.py:172` | no | 2026-09-17 | 2026-11-08 | live | - | yes (2026-11-10) | [end-frame spike](superpowers/spikes/2026-09-17-migrated-end-frame-submit-contract.md), [interpolation key spike](superpowers/spikes/2026-11-08-omni12-interpolation-key.md), [v0.96.1](LIVE_VERIFICATION_v0.96.1.md) |
| `ogiZ0b` | Image generation submit (text-to-image and image-to-image) | Composer submit in image mode | yes (image quota) | yes (token in `f.req`) | One held-open reply carrying the finished image's signed URLs; a refusal is a null payload with `ErrorInfo` reasons | `IMAGE_SUBMIT_RPC`, `api/transports/_mc_common.py:173` | no | 2026-09-06 | 2026-11-04 | live | - | yes (2026-11-10) | [character spike](superpowers/spikes/2026-09-06-migrated-character-surface-and-recaptcha.md) (first seen), [image submit spike](superpowers/spikes/2026-09-08-migrated-image-submit-wire.md), [no push channel spike](superpowers/spikes/2026-09-14-generation-wire-no-push-channel.md), [refusal spike](superpowers/spikes/2026-09-27-migrated-refusal-is-on-the-wire.md), [external PRs spike](superpowers/spikes/2026-11-04-external-prs-1142-1145.md) |
| `Z9cAtf` | Image generation submit on the frontend some flow.google.com accounts are served since 2026-12-10 (in place of `ogiZ0b`) | Composer submit in image mode | unknown | unknown | unknown; the finished image arrives on `iFxMud` | `IMAGE_STATUS_SUBMIT_RPC`, `api/transports/_mc_common.py:247` | no | 2026-12-10 | 2026-12-12 | live | - | unknown | reported by users on flow.google.com ([#1954](https://github.com/ffroliva/gflow-cli/issues/1954), [#1955](https://github.com/ffroliva/gflow-cli/issues/1955), [#1957](https://github.com/ffroliva/gflow-cli/issues/1957)) and a contributor capture ([#1956](https://github.com/ffroliva/gflow-cli/pull/1956)); served to one account gflow is tested on, where the id order was measured on 2026-12-12 ([#1988](https://github.com/ffroliva/gflow-cli/issues/1988)) |
| `iFxMud` | Image generation status poll on that frontend | Polled by the page after a `Z9cAtf` submit | unknown | unknown | A finished frame carries a signed `lh3.googleusercontent.com/asb/<token>` URL, the `[media, project, workflow]` ids and the pixel size; a running frame carries no URL | `IMAGE_STATUS_RPC`, `api/transports/_mc_common.py:248` | no | 2026-12-10 | 2026-12-12 | live | - | unknown | reported by users on flow.google.com ([#1954](https://github.com/ffroliva/gflow-cli/issues/1954), [#1955](https://github.com/ffroliva/gflow-cli/issues/1955), [#1957](https://github.com/ffroliva/gflow-cli/issues/1957)) and a contributor capture ([#1956](https://github.com/ffroliva/gflow-cli/pull/1956)); served to one account gflow is tested on, where the id order was measured on 2026-12-12 ([#1988](https://github.com/ffroliva/gflow-cli/issues/1988)) |
| `bOKtO` | Direct-command generation record fetch on the 2026-12-15 agent-centric composer (follows the streaming WebChannel submit `/flowCreationAgent/streamCreationAgentChat/` and precedes `iFxMud` status polls) | Composer submit with a `flow-direct-command-chip` active (`/image`, `/video`, `/animate`) | unknown | unknown | Standard generation record(s) in `STATUS_RUNNING`; may fire once per variant and retry on `--count > 1` | `DIRECT_COMMAND_SUBMIT_RPC`, `api/transports/_mc_common.py:229` | no | 2026-12-15 | 2026-12-15 | live | - | unknown | reported on flow.google.com ([#2109](https://github.com/ffroliva/gflow-cli/issues/2109), [#2112](https://github.com/ffroliva/gflow-cli/pull/2112), [#2115](https://github.com/ffroliva/gflow-cli/pull/2115)); reported by contributors (`gflow image t2i` in #2112; video edit in #2115); not reproduced here, since no account available to the maintainer is served this layout |
| `jwpduf` | Status poll for a generation record; also polls a 1080p video export | None: the page sends it on its own fixed 5 s timer | no | unknown | `[null, N, [[<record>]]]`; status `2` running, `3` done | `STATUS_RPCS`, `api/transports/_mc_common.py:174`; `_EXPORT_RPCIDS`, `api/transports/migrated_video_upscale.py:54` | yes (2026-12-08, the upscale's existing-export read, stored cookies and `at`, no browser) | 2026-09-05 | 2026-12-08 | live | - | yes (2026-11-10) | [wire spike](superpowers/spikes/2026-09-05-migrated-host-wire-protocol.md), [poll timer spike](superpowers/spikes/2026-09-14-video-poll-is-a-fixed-client-timer.md), [r2v spike](superpowers/spikes/2026-09-05-migrated-r2v-attach-surface.md) ($0 run), [lost reply spike](superpowers/spikes/2026-11-04-t2v-lost-submit-reply.md); no-browser upscale reads: `scripts/dev/spike_upscale_browserless_reads.py` (2026-12-08, two accounts) |
| `as29s` | Result read for one clip: status, signed video URL and size, keyed by workflow id | None: the page sends it after `jwpduf` reports done, when a clip's page loads (`api/transports/migrated_recover.py:12`), and to serve an export of a scale Flow already rendered, with no `p0UkFb` (#1570) | no | no (page-free read with cookies and `at`) | The bare generation record with signed `flow-content.google` URLs | `STATUS_RPCS`, `api/transports/_mc_common.py:174` | yes (2026-11-09; 2026-12-08, the upscale's original and export reads with no browser, two accounts) | 2026-09-05 | 2026-12-08 | live | - | yes (2026-11-10) | [wire spike](superpowers/spikes/2026-09-05-migrated-host-wire-protocol.md), [r2v spike](superpowers/spikes/2026-09-05-migrated-r2v-attach-surface.md) ($0 run), [thumbnail spike](superpowers/spikes/2026-11-05-clip-url-is-a-thumbnail.md); page-free: PR #1205 spike doc `2026-11-09-page-free-reads.md`; no-browser upscale reads: `scripts/dev/spike_upscale_browserless_reads.py` (2026-12-08, two accounts) |
| `Zzl0ze` | Project listing, including queued generations. Slot 1 holds each item `[item id, _, _, [caption, ts, archived, _, primary media id, …], project id]` (an image's item id is its workflow id, a video's its media id) and carries the caption the `@` picker searches; slot 2 holds media records. Sent with `["projects/<id>", null, null, null, [1]]`; a page-size value in slot 1 was ignored. One read returned 377 items on 8 December. A later read returned [437 items on 30 December](#large-project-listings). `data sync --names` reads it directly on flow.google.com ([#1815](https://github.com/ffroliva/gflow-cli/issues/1815)) | Project page load | no | no (page-free read with cookies and `at`) | List of the project's generation records | `LISTING_RPC`, `api/transports/_mc_common.py:81`; `read_project_contents`, `api/flow_wire.py` | yes (2026-11-09; 2026-12-08, the upscale reads a clip's current workflow and, at `record[5][6][1][0][4]`, its `p0UkFb` aspect slot: 92/92 clips, two accounts; 2026-12-08, the data sync's captions and presence over 9 projects, #1815) | 2026-09-08 | 2026-12-30 | live | - | yes (2026-11-10) | [queue spike](superpowers/spikes/2026-09-08-migrated-queue-is-readable-on-zzl0ze.md), [lost submit spike](superpowers/spikes/2026-10-27-lost-video-submit-recovery.md); page-free: PR #1205 spike doc `2026-11-09-page-free-reads.md`; no-browser upscale reads: `scripts/dev/spike_upscale_browserless_reads.py` (2026-12-08, two accounts) and `scripts/dev/spike_project_listing_size.py` (2026-12-30, two projects) |
| `maseQ` | Local file upload into the project | Toolbar `add` menu, `upload` item, file chooser (on the 2026-11-10 run a rights dialog came first, see `JJH6Ub`) | no | the app's frame carries a token at `[0][10][0]`, sent right after the page's `recaptcha/enterprise/reload`; enforcement is unmeasured | `[<media id>, <project id>, …]` | `UPLOAD_RPC`, `api/transports/_mc_common.py:175` | no (not sent: the frame carries a page-minted token) | 2026-09-05 | 2026-11-10 | live | - | yes (2026-11-10) | [RPC map spike](superpowers/spikes/2026-11-10-rpc-map-ui-actions.md), [direct writes spike](superpowers/spikes/2026-11-10-direct-project-writes.md), [frames spike](superpowers/spikes/2026-09-05-migrated-frames-attach.md) ($0 run), [upload spike](superpowers/spikes/2026-09-08-migrated-upload-fails-two-ways.md), [lost submit spike](superpowers/spikes/2026-10-27-lost-video-submit-recovery.md) |
| `jHPbke` | Create a project. A standalone `gflow project create` sends it directly, with no browser, when `GFLOW_CLI_WIRE_WRITES=1` (off by default, [#1798](https://github.com/ffroliva/gflow-cli/issues/1798)) the resolved transport is `direct_http` (the default; `GFLOW_CLI_TRANSPORT=ui_automation` or an experimental transport skips it) and `GFLOW_CLI_FLOW_HOST` is not `labs.google`: a stop before the send, an HTTP 4xx other than 429, or an RPC error whose codes are all 3, 7 or 16 falls back to the page; HTTP 429 or RPC code 8 is a throttle with no fallback; any other code, and a reply lost after the send, is reported for reconciliation, never sent again | Projects page floating `add` button | no | no (captured `f.req` has no token slot) | `[<project uuid>, [<title>]]` | `CREATE_PROJECT_RPC`, `api/transports/_mc_common.py:1375` | yes (2026-11-10, a direct write) | 2026-09-17 | 2026-11-10 | live | - | yes (2026-11-10) | [direct writes spike](superpowers/spikes/2026-11-10-direct-project-writes.md), [direct lifecycle spike](superpowers/spikes/2026-12-05-direct-project-lifecycle-and-changelog-feed.md), [second-account spike](superpowers/spikes/2026-12-05-direct-create-second-account.md), [project spike](superpowers/spikes/2026-09-17-project-create-on-flow-google-com.md), [v0.78.0](LIVE_VERIFICATION_v0.78.0.md) |
| `o8DA4` | Rename a project | Edit the title in the project header, then Enter | no | no (captured `f.req` has no token slot) | `[<title>]` | `RENAME_PROJECT_RPC`, `api/transports/_mc_common.py:1377` | yes (2026-11-10, a direct write) | 2026-09-17 | 2026-11-10 | live | - | yes (2026-11-10) | [direct writes spike](superpowers/spikes/2026-11-10-direct-project-writes.md), [project spike](superpowers/spikes/2026-09-17-project-create-on-flow-google-com.md), [v0.78.0](LIVE_VERIFICATION_v0.78.0.md) |
| `nzlxg` | Credit balance and its daily refresh time | Page load | no | no (page-free read with cookies and `at`) | Balance at `[0]`, refresh time at `[6][0]`; at a zero balance `[0]` and `[5]` are omitted (null) and read as 0 credits (#1632; measured 2026-11-30 on two accounts: `[50, 3, 8, 1, null, 50, [<ts>]]` at 50 credits, `[null, 1, 2, 2, null, null, [<ts>]]` at 0) | `CREDITS_RPC`, `api/transports/migrated_composer.py:946` (browser read); `_ALLOWED_RPCIDS`, `api/flow_wire.py:60` (read directly by `gflow credits` / `gflow_get_credits` with the profile's saved cookies, falling back to the browser read, #1229) | yes (2026-11-09) | 2026-09-05 | 2026-11-30 | live | - | yes (2026-11-10) | [wire spike](superpowers/spikes/2026-09-05-migrated-host-wire-protocol.md) (first seen), [balance spike](superpowers/spikes/2026-10-22-credits-balance-on-nzlxg.md), [v0.87.1](LIVE_VERIFICATION_v0.87.1.md); page-free: PR #1205 spike doc `2026-11-09-page-free-reads.md`; zero shape: [#1632](https://github.com/ffroliva/gflow-cli/issues/1632) |
| `fZytfe` | Video extend submit | Extend prompt box submit on a clip | yes | yes (token in `f.req`) | unknown | `EXTEND_SUBMIT_RPC`, `api/transports/migrated_extend.py:67` | no | 2026-09-19 | 2026-11-08 | live | - | yes (2026-11-10) | [extend wire spike](superpowers/spikes/2026-09-19-migrated-video-extend-wire.md), [extend UI spike](superpowers/spikes/2026-10-17-migrated-extend-ui-path.md), [Omni extend spike](superpowers/spikes/2026-11-08-extend-no-scene-create-omni-key.md), [direct extend spike](superpowers/spikes/2026-11-28-direct-video-extend.md) |
| `jIps6` | Video-to-video edit submit (`macaron_cookie_edit` / `macaron_cookie_edit_360p`, up to 5 reference images in `entry[8]`) | Main Composer `Ingredients` submit with an uploaded video chip, or Clip Editor `/project/<id>/edit/<media_id>` prompt submit | yes | yes (token in `f.req`) | Generation record polled via `jwpduf` / `as29s` | `EDIT_SUBMIT_RPC`, `api/transports/migrated_video_edit.py:107` | no | 2026-11-24 | 2026-11-24 | live | - | unknown | `gflow video edit` live capture (2026-11-24) |
| `rqZuUc` | Create a scene from a clip's media id, sent before an extend | Extend submit on a clip (not sent on the 2026-11-08 run) | no | no (captured body has no token slot) | Scene record `[<scene id>, "<title>", …]` with one clip | `SCENE_CREATE_RPC`, `api/transports/migrated_extend.py:68` | no | 2026-10-17 | 2026-10-17 | live | - | yes (2026-11-10) | [extend UI spike](superpowers/spikes/2026-10-17-migrated-extend-ui-path.md) ($0), [v0.86.0](LIVE_VERIFICATION_v0.86.0.md), [Omni extend spike](superpowers/spikes/2026-11-08-extend-no-scene-create-omni-key.md) |
| `uwAyfb` | Scene read, sent before the extend submit on the 2026-10-17 path; the 2026-11-08 extend submit went out without it | Extend submit on a clip, after `rqZuUc` (not sent on the 2026-11-08 run) | no | no (captured body has no token slot) | The scene's clips and the project's generation records | none (named in the docstring, `api/transports/migrated_extend.py:11`) | no | 2026-10-17 | 2026-10-17 | live | - | yes (2026-11-10) | [extend UI spike](superpowers/spikes/2026-10-17-migrated-extend-ui-path.md) ($0), [Omni extend spike](superpowers/spikes/2026-11-08-extend-no-scene-create-omni-key.md) |
| `SPrCad` | Image upscale: `[media_id, 1, clientContext]` for 2K; `2` for 4K and `3` for 8K (Flow's bundle maps `1` to `2K`, `2` to `4K` and `3` to `8K`; each sent once on 2026-12-09 on one Ultra account) | Image download menu, `2K` / `4K` item; sent directly by `gflow image upscale` (#1592) | no for 2K (0 credits, measured); 4K and 8K measured once at 0 credits | yes (`IMAGE_GENERATION`, token in `clientContext[10]`); without a token Flow answers `PUBLIC_ERROR_UNUSUAL_ACTIVITY` | `[[<metadata>], "<base64 JPEG>"]` | `UPSCALE_RPCID`, `api/transports/migrated_upscale.py:45`; `api/transports/direct_http/_image_upscale.py` | yes (2026-12-08, direct POST, browser mints only; 3/3 on each of two accounts, one of which accepts only a headed token) | 2026-09-30 | 2026-12-08 | live | - | yes (2026-11-10) | [upscale spike](superpowers/spikes/2026-09-30-migrated-upscale-wire.md), [lost body spike](superpowers/spikes/2026-10-22-image-upscale-lost-body.md), [v0.87.1](LIVE_VERIFICATION_v0.87.1.md), [direct spike script](../scripts/dev/spike_direct_image_upscale.py) |
| `LcEY2c` | Image upscale sent by the download menu: `[media_id, 1, clientContext]` for 2K | Image download menu, `2K` item | unknown | unknown: each captured call carries a token at `clientContext[10]`; a refusal is `PUBLIC_ERROR_UNUSUAL_ACTIVITY`, code 7 | the upscaled media's record, not the image, which the page then downloads | `_UI_UPSCALE_RPCIDS`, `api/transports/migrated_upscale.py:48` | no | 2026-12-12 | 2026-12-12 | live | - | unknown | [repeat spike script](../scripts/dev/spike_image_upscale_repeat.py) |
| `p0UkFb` | Video export submit: 1080p (`veo_3_1_upsampler_1080p`, `item[6] = 2`), 720p of a clip below 720p (`omni_upsampler_360p`, `item[6] = 1`), and 4K by decision (`veo_3_1_upsampler_4k`, unmeasured); `jwpduf` then polls `<workflow id>_upsampled` or `<workflow id>_720p_upsampled` | Video download menu, `1080p` / `720p` / `4K` item | no for 1080p and 720p (0 credits); 4K about 50 credits (menu, 2026-11-23) | yes (`VIDEO_GENERATION`) | A new record whose workflow id is the derived id, status `6`; the record echoes the key and `item[6]` | `_EXPORT_RPCIDS`, `api/transports/migrated_video_upscale.py:54`; `_EXPORTS`, `api/transports/direct_http/_upscale.py` | yes (2026-12-07, direct POST at 1080p and 720p; 4K not sent) | 2026-09-30 | 2026-12-07 | live | - | yes (2026-11-10) | [upscale spike](superpowers/spikes/2026-09-30-migrated-upscale-wire.md) (0 credits, 1 observation), [direct video spike](superpowers/spikes/2026-11-27-direct-video-and-headless-mint.md), [scales spike](superpowers/spikes/2026-12-07-direct-video-upscale-scales.md) |
| `QI2zvc` | Delete a project | Project card `delete` icon on the projects page, then confirm | no | no (direct call with cookies and `at`) | `[]` | - | yes (2026-11-10, a direct write) | 2026-11-10 | 2026-11-10 | live | - | yes (2026-11-10) | [RPC map spike](superpowers/spikes/2026-11-10-rpc-map-ui-actions.md), [direct writes spike](superpowers/spikes/2026-11-10-direct-project-writes.md) |
| `UpteDb` | Project listing. The app asks for 21 per page; a direct call takes up to 100 (200 and more answer error code 3), and gflow sends it at 100 per page for `data sync --names` on flow.google.com ([#1799](https://github.com/ffroliva/gflow-cli/issues/1799)). It is also the `@` picker's server-side asset search | Projects page load; after a project create; the `@` picker | no | no (direct call with cookies and `at`) | `[[[<project id>, [<title>, null, [<ts>], …]], …], <next token>, …]`; the last page is `[rows]` with no token; a token Flow never issued answers `[]` | `PROJECT_PAGE_SIZE`, `api/flow_wire.py` (`read_project_page`) | yes (2026-12-05, gflow's direct read) | 2026-09-05 | 2026-12-05 | live | - | yes (2026-11-10) | [RPC map spike](superpowers/spikes/2026-11-10-rpc-map-ui-actions.md), [direct writes spike](superpowers/spikes/2026-11-10-direct-project-writes.md), [frames spike](superpowers/spikes/2026-09-05-migrated-frames-attach.md), [paging spike](superpowers/spikes/2026-12-05-direct-project-lifecycle-and-changelog-feed.md) |
| `ngNC2` | Read one project: id and title | Project page load | no | no (direct call with cookies and `at`) | `[<project id>, [<title>, <thumbnail media id>?]]`; a project the account cannot open answers in-band code 5 (NOT_FOUND) | `PROJECT_READ_RPC`, `api/transports/direct_http/_session.py:81` (the direct route's missing-project check, #1864) | yes (2026-12-07) | 2026-09-08 | 2026-12-07 | live | - | yes (2026-11-10) | [RPC map spike](superpowers/spikes/2026-11-10-rpc-map-ui-actions.md), [direct writes spike](superpowers/spikes/2026-11-10-direct-project-writes.md), `scripts/dev/spike_missing_project_read.py` |
| `pGCYOe` | Move a media item to Flow's Trash, restore it from Trash, or move items into/out of a project collection (field-mask update on the media item) | Tile overflow menu `delete` item (`more_vert` -> `delete`); in Trash view, tile `undo` button; drag/move to collection | no | no (captured `f.req` has no token slot) | Trash: `[[[<item id>, null, null, [..., true, ...], <project id>]]]`; Restore: `[[[<item id>, null, null, [..., null, ...], <project id>]]]` (field masks: `metadata.archived` for both; Flow's own page also clears `collection_id` on restore, which Flow refuses with code 3 for a character's image, #2201); Collection move: `[[[<item id>, "<collection id or empty>", null, [], <project id>], ...], [["collection_id"]]]`. `<item id>` is the id Flow's project listing keys the item by: a video's media id, but for an image the id gflow records as its **workflow id** (`flow_workflow_id`), not the media id gflow reports; Flow answers an image's media id with code 5 ([#1451](https://github.com/ffroliva/gflow-cli/issues/1451)). The echo returns the sent id at `[0][0][0]` and the other id at `[0][0][3][4]` | `TRASH_RPC`, `api/transports/_media_trash_wire.py:27`; `MOVE_MEDIA_COLLECTION_RPC`, `api/transports/_collections_wire.py:29`; `_ALLOWED_RPCIDS`, `api/flow_wire.py` | yes (2026-11-21 trash/restore; 2026-12-26 collection move from a headless page; the page-free `direct_move_to_collection` is not measured) | 2026-11-10 | 2026-12-26 | live | - | yes (2026-11-10) | [RPC map spike](superpowers/spikes/2026-11-10-rpc-map-ui-actions.md), [#1363 trash spike](superpowers/spikes/2026-11-21-media-trash-and-restore.md), `gflow collection move` live capture (2026-12-26, 0 credits) |
| `QZasKb` | 270p GIF export: `[null, <workflow id>]`; the reply is one base64 string holding the whole GIF (a fraction of the source's size, 37.5 % measured) | Clip page `download` menu, GIF item | no (0 credits) | no | `["<base64 GIF>"]` | `GIF_EXPORT_RPC`, `api/transports/direct_http/_upscale.py` | yes (2026-12-07 from a session with a browser open; 2026-12-08 with no browser, stored cookies and `at`, two accounts) | 2026-11-10 | 2026-12-08 | live | - | yes (2026-11-10) | [RPC map spike](superpowers/spikes/2026-11-10-rpc-map-ui-actions.md), [scales spike](superpowers/spikes/2026-12-07-direct-video-upscale-scales.md); no-browser upscale reads: `scripts/dev/spike_upscale_browserless_reads.py` (2026-12-08, two accounts) |
| `C4BZMd` | Creates a character entity; the first image a draft character receives fires it | Characters page: describe, then `arrow_forward`; or the draft footer's `upload` (portrait, slot 0) | no | unknown | `[[project, entity, null, [1, "<default name>", []]]]` | `CREATE_RPC`, `api/transports/migrated_character.py:86` (observed, not sent by gflow) | no | 2026-10-16 | 2026-11-21 | live | - | yes (2026-11-10) | [RPC map spike](superpowers/spikes/2026-11-10-rpc-map-ui-actions.md), [lifecycle spike](superpowers/spikes/2026-10-16-migrated-character-lifecycle-wire.md) |
| `rzMKMb` | Character field write (name, personality or voice), one per committed field | Character editor: a name or personality field losing focus, or the voice picker's confirm | no | unknown | The whole entity, echoed: `[[project, entity, null, [1, name, [images, voices, personality]], …]]` | `PATCH_RPC`, `api/transports/migrated_character.py:83` (observed, not sent by gflow) | no | 2026-10-16 | 2026-11-21 | live | - | unknown | [lifecycle spike](superpowers/spikes/2026-10-16-migrated-character-lifecycle-wire.md) |
| `DA4VGb` | Save the user setting `is_agent_mode_toggled` | Composer Agent chip | unknown (seen, not sent) | unknown | not sent | - | no | 2026-11-10 | 2026-11-10 | live | - | yes (2026-11-10) | [RPC map spike](superpowers/spikes/2026-11-10-rpc-map-ui-actions.md) |
| `Kcr7Ub` | Save the project setting `agent_toggle_state` | Composer Agent chip | unknown (seen, not sent) | unknown | not sent | - | no | 2026-11-10 | 2026-11-10 | live | - | yes (2026-11-10) | [RPC map spike](superpowers/spikes/2026-11-10-rpc-map-ui-actions.md) |
| `JJH6Ub` | Sent when the upload-rights dialog is confirmed (`[14, <s>]`); candidate reading: dismiss notice N, which `NfrxTb [N]` checks | Upload-rights dialog, confirm button | no | no | `[]` | - | no | 2026-11-10 | 2026-11-10 | live | - | yes (2026-11-10) | [RPC map spike](superpowers/spikes/2026-11-10-rpc-map-ui-actions.md) |
| `HTrJv` | Model catalog: model keys, display names, per-tier capabilities | Project page load | no | no (direct call with cookies and `at`) | Model keys with display names and capability lists; families at `[0][4]` as `[display_name, usages, enabled, family_key, alias, _, retirement_date]`; each usage entry's index 4 is `[[tier, [[null, credits]]], ...]`, credits per output equal to the pre-submit quote ([spike](superpowers/spikes/2026-12-04-credit-price-mapping.md), #1555) | `api/flow_wire.py::read_model_catalog` (`gflow doctor` check `models.catalog_drift`, #1550; `services/model_catalog.py` for `gflow models` / `gflow_list_models`, #1375) | yes (2026-11-27) | 2026-09-08 | 2026-12-04 | live | - | yes (2026-11-10) | [RPC map spike](superpowers/spikes/2026-11-10-rpc-map-ui-actions.md), [credit price spike](superpowers/spikes/2026-12-04-credit-price-mapping.md) |
| `QLXvEd` | Observed RPC, operation unknown | Project page load during this spike's `gflow credits user` command | unknown (seen, not sent by gflow) | unknown | not decoded | - | no | 2026-12-05 | 2026-12-05 | live | - | no | [read-count spike](superpowers/spikes/2026-12-05-flow-read-count-and-cache-decision.md) |
| `RaYiHf` | Observed RPC, operation unknown | Project page load during this spike's `gflow credits user` and `video t2v --model veo-lite` commands | unknown (seen, not sent by gflow) | unknown | not decoded | - | no | 2026-12-05 | 2026-12-05 | live | - | no | [read-count spike](superpowers/spikes/2026-12-05-flow-read-count-and-cache-decision.md) |
| `tRARke` | Community tools list | Project page load | no | unknown | `[[["community-<uuid>", -1, <name>, …, "applets/community-<uuid>", …], …]]` | - | no | 2026-09-08 | 2026-11-10 | live | - | yes (2026-11-10) | [RPC map spike](superpowers/spikes/2026-11-10-rpc-map-ui-actions.md) |
| `b7qELb` | Split one image (local file uploaded via `maseQ` or Flow media UUID) into full-canvas raster layers (`Layer 0` background + transparent RGBA foreground PNGs) | Image Extract tool on `flow.google.com`; sent directly by `gflow image layers` | no (0 Veo credits, image quota; paid Google AI plan) | yes (`IMAGE_GENERATION` in `ctx[10]`) | `[[[layer_media_id, null, wf_id, ..., [..., [w, h]]], ...], root_wf_id, collection_id]`; layer URLs fetched via `as29s` | `LAYERS_RPCID`, `api/transports/direct_http/_image_layers.py:60` | yes (2026-12-10, 5 aligned `1080x810` layers, 0 Veo credits) | 2026-12-10 | 2026-12-10 | live | - | unknown | `gflow image layers` live capture (2026-12-10, PR #1953) |
| `NY6MHc` | Generate a structured layered SVG (`SVG_EDITOR` applet context, semantic `<g>`, editable `<text>`, and aligned RGBA PNG companion assets) from prompt + optional base/reference images (<= 14 total) | SVG Editor tool on `flow.google.com`; sent directly by `gflow image svg` | no (0 Veo credits, image quota; paid Google AI plan) | yes (`IMAGE_GENERATION` in `ctx[10]`) | `[svg_markup, [[filename, mime, url, media_id], ...], preview_url, media_id, ..., wf_id, collection_id]` | `SVG_LAYERS_RPCID`, `api/transports/direct_http/_image_layers.py:61` | yes (2026-12-10, `<svg>` + companion PNGs, 0 Veo credits) | 2026-12-10 | 2026-12-10 | live | - | unknown | `gflow image svg` live capture (2026-12-10, PR #1953) |
| `Uxbujd` | Create a collection (folder), top-level or nested under `parent_collection_id` | Sidebar create collection button | no | no | `[collection_id, parent_collection_id, [title, null, null, [created], null, [updated]], project_id]` | `CREATE_COLLECTION_RPC`, `api/transports/_collections_wire.py:26` | yes (2026-12-26) | 2026-12-26 | 2026-12-26 | live | - | unknown | `gflow collection create` live capture on `flow.google.com` (2026-12-26, 0 credits) |
| `O2COMe` | Update a collection (e.g. rename with field mask `metadata.display_name`) | Collection menu Rename | no | no | `[collection_id, parent_collection_id, [title, ...], project_id]` | `UPDATE_COLLECTION_RPC`, `api/transports/_collections_wire.py:27` | yes (2026-12-26) | 2026-12-26 | 2026-12-26 | live | - | unknown | `gflow collection rename` live capture on `flow.google.com` (2026-12-26, 0 credits) |
| `cz8Z4b` | Delete a collection (moves collection and its contents to Trash) | Collection menu delete + confirm dialog | no | no | `[]` | `DELETE_COLLECTION_RPC`, `api/transports/_collections_wire.py:28` | yes (2026-12-26) | 2026-12-26 | 2026-12-26 | live | - | unknown | `gflow collection delete` live capture on `flow.google.com` (2026-12-26, 0 credits) |

Code paths are relative to `src/gflow_cli/`.

## Large project listings

On 30 December 2026, a browser-free `Zzl0ze` read of each of two projects returned
one frame per project. Before each read, we selected successful video IDs from
the local catalogue with a workflow ID and no out-of-sync flag. Every selected
clip appeared in the first frame with a routable aspect, including the oldest
and newest controls. Two current workflows differed from the local records.

| Items | Media records | Active clips found | Matching workflows | Identifiers rejected by the parser |
| ---: | ---: | ---: | ---: | ---: |
| 437 | 448 | 23/23 | 22/23 | 9 |
| 315 | 377 | 60/60 | 59/60 | 56 |

Neither reply contained a top-level string or recognized pagination marker. The
parser withheld a complete result for both. The 377-record threshold in
`services/catalog_sync.py` still applies to either row count. Local assets and
listing records count different things, and the catalogue cannot establish the
current server total.

To repeat the comparison, use `scripts/dev/spike_project_listing_size.py` on a project
with known clips. Finding an active clip only in a later frame of the same reply
would indicate a frame-selection issue. Demonstrating pagination requires finding
a missing active item through a continuation supplied by Flow. Neither occurred
in this sample
([#1929](https://github.com/ffroliva/gflow-cli/issues/1929)).

## Request shape fingerprints (#1228)

The table records response shapes only. These are the first recorded request shapes, taken
by letting the page build a submit and aborting it before it left the browser, at $0
([route-abort spike](superpowers/spikes/2026-11-10-route-abort-submit-shape-drift.md)). A
fingerprint keeps structure only: `N` null, `I` int, `U` UUID, `S` any other string, and
`K:` a model key with its digits masked to `9`. It never keeps a value, an id, a token or a
prompt. Each was identical across 3 runs on `denon82`, build
`boq_labs-ai-sandbox-frontend_20261110.00_p0`. Every request carried one `f.req` frame, the id
in both the URL and the body, query keys `_reqid bl f.sid hl rpcids rt source-path` and form
fields `at f.req`.

| RPC id | Driven as | Hash | Inner `f.req` skeleton |
|---|---|---|---|
| `ogiZ0b` | t2i, `NARWHAL` | `d54b2262cb4ee746` | `["N",[["N","N","N","I","I","S","N",["N","I","N","N","N","U","N","N","N","N",["S","I"]],[[["S"]]],"N","N","N","U","U","I"]],"I",["N","I","N","N","N","U","N","N","N","N",["S","I"]],["U"]]` |
| `YhhmEf` | t2v, `veo_3_1_lite`, portrait | `97b4e08cc0790271` | `[[[["N","N",[[["S"]]]],"K:veo_9_9_t9v_lite","I","N",["N","N","N","N","U","U"]]],["N","I","N","N","N","U","N","N","N","N",["S","I"]],["U","I"]]` |
| `eb1hJf` | i2v, `veo_3_1_lite`, portrait, local start frame | `2ed406289469bcf1` | `[[[["N","N",[[["S"]]]],"K:veo_9_9_i9v_lite","I","N",["N","U","N","N","N",["N","N","I","I"]],["N","N","N","N","U","U"]]],["N","I","N","N","N","U","N","N","N","N",["S","I"]],["U","I"]]` |
| `SPrCad` | image upscale, 2K | `402e517f0d9c5709` | `["U","I",["N","I","N","N","N","U","N","N","N","N",["S","I"]]]` |

`fZytfe` (extend) and `p0UkFb` (video upscale) were not reached on that account: the extend
menu item stayed disabled on three clips (#1244), and the video upscale was refused with
`UpscaleUnavailableError` before any click, cause not observed. `MZZa6b` and `nprQif` were
not driven.

## Keeping this table current

| When | What | Who enforces it |
|---|---|---|
| Every commit and CI run | Every RPC id constant in `src/` has a row | `tests/test_flow_wire_rpcs_catalog.py` |
| A spike sees an id that matters | Add a row with its evidence, or list it below | the spike skill |
| Every night | Check every id in this table against the served JS with no cookies and no browser, record the build label, and archive the build's full descriptor list with what changed since the last build | the canary's `RPC-DRIFT` section (`scripts/canary/rpc_drift.py`, #1218); see [E2E_TESTING.md](E2E_TESTING.md#rpc-drift-check-1218) |
| Every day | Read the entries of `flow.google.com/changelogs` from the cookieless shell bundle and open one `flow-changelog` issue per new entry; an entry announcing a model, composer or wire change is the earliest warning of a change to this table | the `flow-changelog` job (`.github/workflows/flow-changelog-watch.yml`, `scripts/ci/flow_changelog_watch.py`, #1800); see the [bundle-discovery spike](superpowers/spikes/2026-12-05-changelog-bundle-discovery.md) |
| `RPC-DRIFT` reports `ID-GONE` | First confirm with a page load (the served-JS spike's arm 2) that the id did not move to a module outside the four. If it is still absent, set `Status` to `gone` or `renamed -> X`, fill `Renamed from` on the new row, and update `Last verified` | a maintainer, from the canary comment. The canary never edits this file. |

The served app holds about 267 ids in the RPC descriptor shape (`{Wa:"<id>",hb:…,Za:!0,Xa:…,kb:…}`
on build `20261110.00_p0`; the key was `Xa` on `20261108.05_p0`). The key and the other field
names are minified and change between builds, so nothing should hard-code them. This
table and the list below cover the ones gflow has a reason to know.

To compare the canary's saved inventories offline, run
`uv run python scripts/dev/spike_rpc_archive.py <inventory-directory>` (#1223).
The report orders builds by their first observation and counts added and removed IDs
between consecutive builds. It rejects broken links, changed module sets and inconsistent
counts. The canary saves each build once, so the last timestamp marks the newest build's
first appearance. The stored IDs alone cannot establish a rename or descriptor stability.

### Backend method of each id (build `20260929.10_p1`)

Until at least build `20260929.10_p1`, each descriptor named its backend method, as in
`new _.Gx("as29s",…,[…,"/FlowService.GetMedia"])`. Build `20261110.00_p0` carries none of
the 222 method paths. The names below come from the old bundle, which gstatic still served
on 2026-11-10 ([churn spike](superpowers/spikes/2026-11-10-rpc-descriptor-churn.md)). They
are what each id meant on that build. Nothing in the current bundle confirms them, but
all 17 ids are unchanged.

| Backend method (20260929) | RPC id |
|---|---|
| `/VideoFxService.BatchAsyncGenerateVideoText` | `YhhmEf` |
| `/VideoFxService.BatchAsyncGenerateVideoStartImage` | `eb1hJf` |
| `/VideoFxService.BatchAsyncGenerateVideoReferenceImages` | `MZZa6b` |
| `/VideoFxService.BatchAsyncGenerateVideoStartAndEndImage` | `nprQif` |
| `/VideoFxService.BatchAsyncGenerateVideoExtendVideo` | `fZytfe` |
| `/VideoFxService.BatchAsyncGenerateVideoUpsampleVideo` | `p0UkFb` |
| `/VideoFxService.BatchCheckAsyncVideoGenerationStatus` | `jwpduf` |
| `/VideoFxService.GetCredits` | `nzlxg` |
| `/FlowService.BatchGenerateImages` | `ogiZ0b` |
| `/FlowService.UpsampleImage` | `SPrCad` |
| `/FlowService.UploadImage` | `maseQ` |
| `/FlowService.GetMedia` | `as29s` |
| `/FlowService.GetProjectContents` | `Zzl0ze` |
| `/FlowService.CreateScene` | `rqZuUc` |
| `/FlowService.GetSceneWorkflows` | `uwAyfb` |
| `/AiSandbox.CreateProject` | `jHPbke` |
| `/AiSandbox.UpdateProjectInfo` | `o8DA4` |

## Ids seen on the wire that gflow does not use

These appear in spike captures. gflow sends none of them and reads none of them, so they
have no row above.

- With a role a spike measured: `eAenfb` (the
  composer's Format prompt rewrite, [format spike](superpowers/spikes/2026-09-07-format-click-is-not-a-format.md)),
  `WuwhI` (carries the prompt after a submit and replies `[]`,
  [wire spike](superpowers/spikes/2026-09-05-migrated-host-wire-protocol.md)), `DTaVef`
  (sent while the editor is idle, [r2v spike](superpowers/spikes/2026-09-05-migrated-r2v-attach-surface.md)),
  `o30O0e` (a page-load reply that carried the account email in one run,
  [session spike](superpowers/spikes/2026-10-22-labs-session-oracle-gone.md)).
- Seen with a role in the [RPC map spike](superpowers/spikes/2026-11-10-rpc-map-ui-actions.md):
  `yBhWQ` (model families and their availability, project load), `ve2Lsc` (`[null,
  ["REGION"]]`, project load), `NfrxTb` (`[N]`; on page load `[16]` and `[17]` answered `[true]`; candidate: whether notice N was dismissed).
- With no measured role: `mrlkwd`, `qJcgMc`, `Yizz8d`, `cPZSdc`, `KV2T2d`, `LPzVkd`, `xI9TVb`
  ([queue spike](superpowers/spikes/2026-09-08-migrated-queue-is-readable-on-zzl0ze.md),
  [upload spike](superpowers/spikes/2026-09-08-migrated-upload-fails-two-ways.md)).

## Callers of the retired labs `flow.projectInitialData` read (#1802)

`flow.projectInitialData` is a labs tRPC query
(`GET https://labs.google/fx/api/trpc/flow.projectInitialData?input=…`, `PROJECT_INITIAL_DATA_URL`,
`api/routes.py:98`), not a `batchexecute` id, so it has no row in the table above. On the
accounts measured here, all served flow.google.com, the route answered 404 with
`Flow RPCs have been deprecated and disabled`
([listing captions spike](superpowers/spikes/2026-11-12-migrated-listing-captions.md), and the
inventory below); another account may answer differently. The
sibling labs project routes answer 401 to a session that holds no labs token
([project create spike](superpowers/spikes/2026-09-17-project-create-on-flow-google-com.md));
the same is expected of this route but has not been measured on it. A 401 becomes
`AuthExpiredError`, whose advice to sign in again does not help on this host.

This inventory was measured on 2026-12-05 on one account served flow.google.com, with
`flow_host=auto`, reads only and 0 credits. Every direct call to the route answered 404 with
that message. "Path on the served host" is read from the code. "Observed" is what the
user-facing command returned, or, for callers that only a write or a billed run reaches, what a
direct call of the caller returned.

| Caller | Commands and MCP tools | Path on the served host | Observed | Status |
|---|---|---|---|---|
| `api/_flow_characters.py:_list_characters` | `character list`, `character show`, `character rm`; `gflow_character_list`, `gflow_character_show`; the `@Name` mention index (`services/mentions.py`) of image and video generation; through `get_character`, `character create` with a generated portrait or body (the rollback guard `services/character_create.py:_entity_has_bound_work` and `_flow_characters._character_slot_from_entity`), the editor media-id repair (`services/character_create.py:_read_editor_thumbnail`, #1938) and `movie run` with characters built from a face prompt | Under `auto`, the labs read runs first; a 401/404 (`_labs_project_route_refused`) falls back to `Zzl0ze` (`_read_migrated_project`). `flow_host=flow.google.com` goes to `Zzl0ze` directly; `flow_host=labs.google` re-raises the refusal | `character list` exit 0, 3 ids on one project and `[]` on another; `character show --id` exit 0; `gflow_character_list` `ok`, 3 characters. The log shows `character.labs_route_refused status=404` before each read | falls back (one refused labs request per read) |
| `api/_flow_workspace.py:get_agent_info` | `instructions list`, `add`, `enable`, `disable`, `rm`; `gflow_instructions_list`, `gflow_instructions_add`, `gflow_instructions_set_enabled`, `gflow_instructions_rm`; `movie run` with instruction cards (`services/movie_run.py:_sync_scene_instructions`). `gflow_movie_run` and the worker refuse cards before the read whenever `flow_host` is not `labs.google` (`mcp_refusal`, #1459); since #1812 the CLI `movie run` refuses before its first character or scene. `instructions apply`, `toggle-mode` and their MCP twins write through `patch_agent_info` (`agentInfo`) | Since [#1812](https://github.com/ffroliva/gflow-cli/issues/1812), `require_labs_instructions` refuses with exit 36 (`flow-host-migrated`, `charged: no`) before the read or write when the host served is flow.google.com, and `apply` refuses before its uploads | Before #1812: `instructions list --json` exit 7, `wire-format`, status 404, the retirement message, and `gflow_instructions_list` the same problem type; `instructions toggle-mode --on` exit 3, `AisandboxAuthError`, no `access_token` from the labs session URL (measured 2026-12-07). After: exit 36, from offline tests; the live check is `tests/e2e/test_instructions_migrated_refusal_e2e.py` | not ported yet (refused before the read, #1812) |
| `api/_flow_workspace.py:fetch_project_listing` from `services/catalog_sync.py:run_sync` | `data sync --names` (no MCP twin; exempt in `tests/mcp/test_cli_parity.py`, #543) | Since [#1799](https://github.com/ffroliva/gflow-cli/issues/1799), when `flow_host` is `flow.google.com`, or `auto` with flow.google.com observed for the profile, the command syncs project titles from paged `UpteDb` (`services/project_title_sync.py`), and since [#1815](https://github.com/ffroliva/gflow-cli/issues/1815) media captions and presence from each nameless project's `Zzl0ze`, read directly (`flow_wire.read_project_contents`, parsed by `catalog_sync.parse_project_contents`); it does not call this read. Otherwise the labs read runs, as before | Before #1799: `data sync --names --limit 3 --dry-run --json` exit 7, `wire-format`, status 404; nothing named. After: `data sync --names --json` exit 0, 22 pages, 2,198 projects listed (`tests/e2e/test_data_sync_titles_e2e.py`); captions restored and a fabricated row ghost-marked (`tests/e2e/test_data_sync_captions_e2e.py`) | ported (titles #1799, captions and presence #1815) |
| `refresh_resolver.py:RefreshResolver.__call__` (`fetch_project_listing`) | the #546 stale-caption retry of an existing-asset reference in `image` and `video` generation (`wire_refresh_resolver`, `cli_image.py`, `cli_video.py`) | The listing read is reached only from the labs UI reference picker (`api/transports/_video_references.py`), used by labs image i2i (`_ui_image.py`) and video. On this host the composer reads the caption on the page and calls `RefreshResolver.heal` (`migrated_existing_refs.py`, `_mc_mention.py`) | Not run (reached only by a generation). A direct `fetch_project_listing` call raised `WireFormatError` 404 | different path on this host (from code) |
| `api/_flow_media_edit.py:capability_listing` → `video_extend.resolve_extend_model` | `video extend` on its labs arm: more than one segment, `--scene`, `--resume-from`, `--seed` (`cli_video.py:_extend_session`, `api/extend_chain.py`) | A single-segment extend drives the page and reads no listing. The other forms are refused with exit 36 before the read (`cli_video.py:_extend_session`, `migrated_extend.unported_refusal`) | `video extend <id> a b --segments 2 --yes --max-credits 1 --json` exit 36, `flow-host-migrated`, no `projectInitialData` request in the log. A direct `capability_listing` call raised `WireFormatError` 404 | not ported yet (refused before the read, #639) |
| `api/_flow_characters.py:workflow_primary_media_id` (`fetch_project_listing`) | The character saga (`services/character_create.py`) after the labs image capture times out (`_character_slot_from_entity`): `movie run` with `identity = "entity"` characters on either host, and `character create --face-prompt` on labs.google (on flow.google.com that command uses the character editor instead, #1587). Also the editor repair (`services/character_create.py:_repair_editor_media_ids`, #1938): `character create --image`, `--face-prompt` on flow.google.com and `gflow_character_create`, for a slot whose media id the editor did not report (the face slot first takes the entity's thumbnail) | Under `auto`, the labs read runs first; a 401/404 (`_labs_project_route_refused`) falls back to `Zzl0ze`'s item slot (`_read_migrated_project`, `migrated_character.ProjectRead.primary_media_ids`), re-read every 5 s for up to 90 s while the body workflow is not listed (a failed re-read keeps the window open; a reply of 377 items or more is a possibly capped first page and is not re-read); the face slot reads once and then takes the entity's thumbnail; a `Zzl0ze` read the character read-back just made is reused, and the labs listing is not asked again. `flow_host=flow.google.com` goes to `Zzl0ze` directly. Any other failure is logged and returns `None`, which the saga reports as a `character_media_unread` warning | On a live face and body character, the saga's slot read-back returned each slot's workflow and its own media id (`tests/e2e/test_character_create_e2e.py::test_saga_slot_lookup_reads_each_body_and_face_media_id`); each read logged `character.labs_route_refused status=404` first | falls back (one refused labs request per slot lookup) |

### Uncovered callers

- `get_agent_info` ([#1812](https://github.com/ffroliva/gflow-cli/issues/1812)): a served-host
  read and write of a project's instruction cards. Every caller now refuses before the call;
  the cards are not ported to flow.google.com yet (#639).
- `run_sync`, `data sync --names` ([#1815](https://github.com/ffroliva/gflow-cli/issues/1815)):
  ported. Measured on 2026-12-08 over 9 projects of one account (783 catalog rows): every caption
  the catalog had recorded equalled the `Zzl0ze` caption, 104 nameless rows gained one, and the
  7 rows absent from `Zzl0ze` were 6 failed videos and 1 image the labs sync had already
  ghost-marked in August. This corrects the [listing captions spike](superpowers/spikes/2026-11-12-migrated-listing-captions.md),
  which read the caption from slot 2's media records instead of slot 1's items. Whether
  `Zzl0ze` lists an item in Flow's Trash is not measured; one it lists as archived counts as
  present.
- `capability_listing`, multi-segment `video extend`
  ([#1813](https://github.com/ffroliva/gflow-cli/issues/1813)): the model and its per-tier
  price from the served host's model catalog (`HTrJv`), and the account's service tier and
  credit balance (`nzlxg` carries the balance) instead of the labs listing.
- `workflow_primary_media_id` ([#1811](https://github.com/ffroliva/gflow-cli/issues/1811)):
  ported. Each workflow's primary media id is read from `Zzl0ze`'s item slot (slot 1, metadata
  index 4) when the labs listing refuses; measured on 2026-12-08 on one account, both slots of a
  face and body character. A miss is logged with the project and workflow, the saga reports a
  `character_media_unread` warning for the slot (`movie run`, labs `character create`, and the editor repair on flow.google.com `character create` / `gflow_character_create`), and an
  empty id is not committed.

### Error envelope of a refused free read

`instructions list` and `data sync --names` (when the labs read runs, see the table above) report `charged: maybe` and `next_action: reconcile`
(the `WireFormatError` defaults) for a read that spends nothing and writes nothing; the problem
body should say `charged: no` ([#1810](https://github.com/ffroliva/gflow-cli/issues/1810)).
