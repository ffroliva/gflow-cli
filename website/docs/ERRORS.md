---
description: "The gflow-cli error reference: RFC 9457 Problem Details from the CLI and MCP server, stable exit codes per error class, and the recovery step for each."
---

# Error envelope reference

Every gflow failure is an [RFC 9457](https://datatracker.ietf.org/doc/html/rfc9457)
Problem Details object. `gflow ... --json` prints it as `{"status": "fail", "error": {...}}`,
and MCP tools return it as `{"status": "error", "error": {...}}`. Both carry the
same members, and the worker queue persists the same members for a queued task.
An MCP tool call that returns `status: "error"` (or `failed`, `rate_limited`,
`invalid_tools`, or a `gflow_auth_status` status other than `authenticated`) also has
`isError: true` on its result
([#1453](https://github.com/ffroliva/gflow-cli/issues/1453),
[#1464](https://github.com/ffroliva/gflow-cli/issues/1464)).

## Members

| Member | Always present | Meaning |
|---|---|---|
| `type` | yes | Stable URI per error class (tables below) |
| `title` | yes | Short human summary of the class |
| `detail` | no | What happened this time |
| `status` | no | The literal HTTP status of the failed call, when there was one |
| `remediation` | no | What a person should do, in prose |
| `remediation_hint` | no | Deprecated alias of `remediation`, same value; removal planned for the next major release. In Python, `GFlowError.remediation_hint` is a property over `remediation` that warns when read; a subclass outside gflow that overrides that property is not consulted when the error is serialised or constructed |
| `route` | no | Sanitized route name (never a full URL) |
| `reason` | refused download links | Why gflow refused the link to a finished item ([values](#refused-download-links)) |
| `class` | CLI `--json`, worker | The concrete error class name (`UnexpectedError` on CLI `--json` for unclassified failures; the worker's `errors/unknown` gives the qualified name, such as `playwright._impl._errors.TimeoutError`) |
| `exception_class` | CLI `--json`, MCP (`errors/unknown`) | Concrete Python exception class name for an unclassified failure, without the exception message |
| `fingerprint` | CLI `--json`, MCP (`errors/unknown`) | Present when it could be computed: privacy-safe crash signature from the exception class and gflow call frames, matching telemetry crash keys |
| `exit_code` | CLI `--json`, worker | The process exit code (table below) |
| `retryable` | yes | `true` when the identical request may simply be run again |
| `charged` | yes | Whether Flow may have billed this operation: `no`, `maybe` or `yes` |
| `next_action` | yes | What a caller should do (values below) |
| `operation_id` | no | The local job or media id, when one exists, so a follow-up can find it |
| `retry_after` | no | Seconds to wait, when Flow said so and `next_action` is `retry_after` |
| `completed_media_ids` | no | Media ids Flow made or accepted before the failure: a partial chain, a later per-command cap refusal, or a video accepted before failure on flow.google.com’s classic or agent-only composer, `video edit`, `video extend`, the labs composer, or the direct transport |
| `quoted` | `CreditCapExceededError` | Flow's pre-submit quote in credits, or `null` when unreadable |
| `max_credits` | `CreditCapExceededError` | The caller's per-command credit ceiling |
| `errors` | `bad-parameter` from the name rule | Each refused project title or character name as `{"field", "rule", "limit"}`: `rule` is `required` (limit 1), `forbidden_character` (limit `null`) or `max_length` (limit 255). The refused value is never echoed ([#1808](https://github.com/ffroliva/gflow-cli/issues/1808)) |
| `warnings` | CLI `--json`, when Flow kept another title | The result warnings of a command that failed after Flow created or renamed its project: `project_title_unconfirmed` entries of `{"type", "project_id", "saved_title", "message"}`, as on a successful result. The `UnexpectedError` object carries it too ([#1820](https://github.com/ffroliva/gflow-cli/issues/1820)) |
| `docs` | yes (on RFC 9457 errors) | Offline documentation pointer for the failure's topic (`gflow docs <topic>` on CLI `--json` and worker envelopes; `gflow://docs/<topic>` on MCP) ([#1604](https://github.com/ffroliva/gflow-cli/issues/1604)) |

`charged`, `next_action`, `operation_id`, `retry_after` and `completed_media_ids` were added in
[#1201](https://github.com/ffroliva/gflow-cli/issues/1201). `docs` was added in
[#1604](https://github.com/ffroliva/gflow-cli/issues/1604). Note that `https://gflow-cli.dev/errors/...`
`type` URIs are stable RFC 9457 identifiers and do **not** resolve over HTTP; read `docs`
instead (`gflow docs <topic>` or `gflow://docs/<topic>`). The OpenAI-compatible HTTP error
responses the OpenAI-compatible image routes (`/v1/images/generations`, `/v1/images/edits`) return for a handled error keep OpenAI's schema rather than adding `docs`.
These additions are backwards-compatible: no existing member changed.

`CreditCapExceededError` (exit 45) is gflow's refusal when Flow's pre-submit quote is missing
or over the requested cap. It reports `quoted`, `max_credits`, `charged: no`, and
`next_action: fix_input`; a cap refusal after completed chain/extend/movie work also carries
the completed media ids and reads `charged: yes` / `reconcile`. `movie run` reports it as
`charged: maybe` when an earlier scene in the run may have billed.

### Result-shaped failures

Some `--json` commands report a failed run as a **result** document rather than an
error: `video t2v`/`i2v`/`r2v` when Flow reports the generation failed, both
`video extend` paths, and a partial `video chain`. Those documents carry `charged` and
`next_action` too (not `retryable`, `type` or `class`), because a billed clip is
exactly what these runs can leave behind
([#1159](https://github.com/ffroliva/gflow-cli/issues/1159),
[#1178](https://github.com/ffroliva/gflow-cli/issues/1178)): a failed generation reads
`maybe` / `reconcile`, and an extend or chain that completed at least one segment or
link reads `yes` / `reconcile`. A `labs.google` extend result carries the typed error's
`charged` and `next_action`
([#1416](https://github.com/ffroliva/gflow-cli/issues/1416)): extend input refused
before the submit reads `no` / `fix_input`, and a submitted segment that did not finish
reads `maybe` / `reconcile`, with that segment's media id as `operation_id`; an unexpected
error in that segment's poll or in the library caller's `on_submitted` hook is reported the
same way, is not retryable, and never ends the run unhandled
([#1761](https://github.com/ffroliva/gflow-cli/issues/1761)). When that
segment's poll fails with `reauth` or `fix_input` advice, the advice is kept, `charged`
stays `maybe` (`yes` once a segment finished) and `retryable` is `false`. A failed
flow.google.com extend reads `maybe` / `reconcile`.

### `charged`

- `no`: the class proves nothing was submitted, or the operation is free (catalog,
  auth, uploads Flow refused, image generation, scene renders, balance reads); image
  generation spends image quota, not credits.
- `maybe`: the failure can happen before or after a submit. Check the project before
  re-running a paid generation. `character create --face-prompt` also reads `maybe` (with
  `next_action: reconcile`, or `reauth` when the session must be renewed first) for a
  failure after its portrait request was sent, since the portrait may already have spent
  image quota (no credits) and created the character.
- `yes`: Flow made, and billed, the result. Re-running bills again.

### Refused download links

gflow downloads a finished item only from an HTTPS link on a Google host it lists. A refused link
raises `WireFormatError` (exit 7; `ChainPartialError`, exit 21, from `video chain`) whose
`reason` is one of a fixed set
([#2279](https://github.com/ffroliva/gflow-cli/issues/2279)):

| `reason` | The link |
|---|---|
| `not-https` | uses another scheme than `https` |
| `host-not-listed` | is on a host gflow does not list |
| `malformed-link` | cannot be read, names no host, or contains a backslash |
| `other` | was refused for a reason gflow does not name |

The item is finished and stays in the Flow project: save it from there. `detail` names the refused
host, never the link. `charged` is `maybe`, or `yes` where gflow read
that Flow had finished the clip, and `next_action` is `reconcile`; a free read such as `gflow data download`, which
applies the same host list, reads `no` and `none`. A clip that finished but could not be read from
its own page keeps `MediaDownloadError` (exit 6) and carries the `reason` too, and a refused clip of
a multi-clip edit names it in `download_error`. The local record of a refused clip is the same as
for a failed download: generated, not downloaded.

### `next_action`

| Value | Do this | `retryable` |
|---|---|---|
| `retry` | Run the same command again | `true` |
| `retry_after` | Run it again after a pause (quota or rate limit) | `true` |
| `wait` | Wait for a condition to clear (credits, another process holding the profile) | `false` |
| `reauth` | Run `gflow auth login` for the profile | `false` |
| `fix_input` | Change the command, its inputs or the local setup | `false` |
| `consent` | Ask the account owner to accept Flow's upload terms; never accept them for the owner, and do not retry (exit 46, Flow's own confirmation) | `false` |
| `reconcile` | Settle the outcome first: find the result in Flow (`gflow data download <media_id>` for a billed clip, `gflow scene create --out-file` for a scene) before re-running | `false` |
| `none` | Nothing a caller can do will change the result | `false` |

`retryable` and `next_action` always agree: `retryable` is `true` exactly when
`next_action` is `retry` or `retry_after`. A raise site that overrides `retryable`
also moves `next_action`: one that turns the retry on reads `retry`, and one that
turns it off reads `reconcile` when the class says Flow may have billed, otherwise
`none`.

**`retry` with `charged: maybe`.** Six classes are raised both before and after a
submit and are retryable by default: `TransportTimeoutError`, `NetworkError`,
`WafRejectionError`, `BrowserSessionClosedError`, `FlowAppError`, `FlowAgentUiError`.
Every raise site gflow knows to come after a submit overrides them to `reconcile`
(`retryable: false`): the labs `t2v`/`i2v`/`r2v` and `video extend` poll timeouts, the
flow.google.com post-submit timeouts, a 5xx, timeout or connection reset on a billed
extend or upscale submit, a failed image submit on a transport that sends its own
reCAPTCHA token, the
agent-only composer's refusals, and a failed
download of a finished clip. So a `retry` that reaches you comes from a site gflow treats as before the
submit. On flow.google.com and on the labs (`labs.google`) composer, a site that is
provably before the submit click now also reads `charged: no` (see the overrides below); where `maybe` remains, gflow cannot prove
it: a scheduler that runs paid generations unattended should check the project before a
second paid attempt.

### Raise-site overrides

The tables give each type's default. A raise site can change any member: classes
built on the base constructor take `charged=`, `next_action=` and `operation_id=`
keywords, and the rest (`RateLimitError`, `WireFormatError`, `BatchPartialError`,
`BatchIntegrityError`, `ChainPartialError`, `SyncPartialError`,
`UiModeUnavailableError`) have the attribute set after construction. The overrides in
place today:

- `MediaDownloadError` raised for a finished, billed clip (`retryable: false`, #941)
  reads `charged: yes`, `next_action: reconcile`, with the clip's media id as
  `operation_id`. The same class raised by the free recovery (`gflow data download`,
  MCP `gflow_download_media`) keeps the default `no` / `retry`.
- On flow.google.com, a finished clip whose signed URLs serve no MP4 raises
  `WireFormatError` with `charged: yes` and a remediation naming
  `gflow data download <media_id>`
  ([#1159](https://github.com/ffroliva/gflow-cli/issues/1159)); the exit code is
  unchanged.
- A finished image or clip whose link gflow refuses raises `WireFormatError` with a `reason`
  ([Refused download links](#refused-download-links)).
- A finished image whose download is refused or interrupted keeps the error class and exit code of the failure (for example
  exit 4 for HTTP 429, 10 for 403, 6 for 5xx or a lost connection) with `retryable: false`,
  `charged: maybe` and `next_action: reconcile`; the image stays in the Flow project
  ([#2271](https://github.com/ffroliva/gflow-cli/issues/2271),
  [#2275](https://github.com/ffroliva/gflow-cli/issues/2275)).
- A `video extend` poll failure on a submitted segment whose action is `reauth` or
  `fix_input` keeps that action but reads `charged: maybe` (or `yes` when already
  billed) with `retryable: false`; any other poll failure reads `maybe` / `reconcile`
  ([#1416](https://github.com/ffroliva/gflow-cli/issues/1416)).
- A labs video poll timing out after the submit reads `maybe` / `reconcile`, with the
  media id as `operation_id`. That covers both the `t2v`/`i2v`/`r2v` poll (which used to
  surface as an unclassified `UnexpectedError`) and the `video extend` poll.
- A 5xx on a billed `video extend` or `image upscale` submit (`NetworkError`, #1260)
  reads `maybe` / `reconcile`, and so does a timeout or connection reset while that
  submit is in flight (#1274), which used to exit 1 as an `UnexpectedError`. A browser
  closed while that submit is in flight reads the same (`NetworkError`, not
  `BrowserSessionClosedError`), because the request may already have reached Flow; a
  timeout before the submit is sent (the access-token fetch) is not reclassified. The
  request carries a single-use reCAPTCHA token, so it
  is sent once and never resent; check the project in Flow before running it again.
- An image submit on a transport that sends the client's reCAPTCHA token (the HTTP
  transports, not Flow's own page) failing with a 5xx, timeout or connection reset
  (`NetworkError`, #1275) reads `maybe` / `reconcile`. The token is single-use, so the
  submit is sent once; check the project in Flow for the image before running it again.
- A video Flow reports failed reads `maybe` / `reconcile`, with its media id as
  `operation_id`, on the worker queue as on the CLI.
- On flow.google.com, for a frame upload (`video i2v`/`r2v` from a local file) and a video
  upload (`video edit`, `video extend` of a local file), a `MediaUploadRejectedError` (exit 27)
  whose upload request left the page without a reply in time, or whose reply carries no media
  id gflow can bind (no id, the project's id first, or a video reply without
  `mediaId`/`workflowId`), reads `no` / `reconcile`: Flow may already hold the file, so check
  the project before uploading it again. A copy found there is not in the local catalog, so
  re-running is the simple path: it uploads the file again, and the earlier copy can be
  removed in Flow.
  A timeout where no upload request left the page and no dialog is shown reads `no` / `retry`
  with a plain re-run hint (a dialog role Flow keeps hidden does not count). When a dialog was
  already shown before the file was chosen it reads `no` / `fix_input`, and the hint says to
  close that dialog by hand; Flow's own consent element already shown is exit 46 / `consent`.
  A dialog other than Flow's consent element that opens and holds the upload stays exit 27 and
  reads `no` / `none`, with a hint to read the dialog: `gflow auth accept-upload-terms` cannot
  clear an error, quota or re-login dialog (on `character create`'s portrait upload too). A
  `maseQ` error frame reads by its reasons first, across every frame: Flow's bot-check refusal
  (`PUBLIC_ERROR_UNUSUAL_ACTIVITY`) is the `WafRejectionError` a refused submit gets, exit 10,
  `no` / `wait`, and a content-safety reason is `ContentPolicyError`, exit 5. Then by the gRPC
  code: `INVALID_ARGUMENT` (3) is Flow refusing the file and keeps the default `fix_input`;
  `PERMISSION_DENIED` (7) reads `none` and `UNAUTHENTICATED` (16) is `AuthExpiredError`
  (`reauth`), both refused before any write; an exhausted quota (8) reads `retry_after`; any
  other code, or none, reads `reconcile`, internal (13) and unavailable (14) included, because
  the frame answered a request that carried the file and such a code can follow a committed
  write ([#723](https://github.com/ffroliva/gflow-cli/issues/723)). An HTTP error status from
  the upload endpoint reads `reconcile` for a 5xx, for the same reason, `retry_after` for a
  429, and is `AuthExpiredError` (`reauth`) for a 401; any other 4xx is Flow refusing the file
  and keeps `fix_input`, with a video-specific hint for a video. Only those refusals of the file
  (an image 4xx, and `INVALID_ARGUMENT`) advise changing the file. The other `character create` upload errors are unchanged (a
  refused portrait reads `reconcile`, since Flow may hold the character). The timeout,
  HTTP-error, unbound-reply and error-frame messages name the upload as `(upload="<name>")`,
  JSON-quoted; for a video the name is the stem of the file sent, so an earlier clip with the
  same name is not this upload
  ([#1914](https://github.com/ffroliva/gflow-cli/issues/1914)).
- A failed write of a generated asset to disk or a bucket (`ConfigurationError`) reads
  `maybe` / `reconcile`: the asset is in the Flow project. A scene render's write reads
  `no` / `fix_input`, because the render spends nothing.
- `video chain`: a typed error after at least one link completed keeps its class and
  reads `yes` / `reconcile`, with the last completed link's media id as `operation_id`
  unless it already names the in-flight link.
  An untyped error, or a pre-submit navigation or pre-Create browser-engine failure (timeout,
  `NetworkError`, session close, or a known landing found while handling that failure before
  Create), is wrapped in
  `ChainPartialError` (exit 21) so earlier billed links keep `charged: yes` and `--resume-from`
  instead of an uncharged navigation hint. `ChainPartialError` reads `yes` only when it carries
  completed links, and lists them in `completed_media_ids`.
- `video extend --out-file`: any failure while rendering billed segments (reading the
  scene back or the render itself) reads `yes` / `reconcile`. Its hint is the free
  re-render as a command that runs: `gflow scene create --project <id> <clip refs>
  --out-file <path>`.
- A queued run with `out_file` (MCP or `gflow serve`) that cannot deliver the file after generation
  (`ConfigurationError`) reads `yes` or `maybe` and `reconcile`: the result is in the Flow project.
- A direct submit Flow refuses as `PUBLIC_ERROR_UNUSUAL_ACTIVITY` (HTTP 200, an error frame and
  no generation record) is not billed, and is retried once from a new browser process
  (`headless` under `auto` or `headless`, `headed` under `headed`; direct `image upscale` under
  `auto` retries `headed`). No setting disables this single retry on `direct_http`
  (`GFLOW_CLI_TRANSPORT=ui_automation` switches off direct HTTP altogether), so each refused direct submit can be sent twice.
  A second refusal is final (one exception follows): `WafRejectionError`
  with `charged: no`, `retryable: false` and `next_action: wait`; its hint states that recovery
  time varies and has been measured to take hours (pointing to
  [ACCOUNT_SAFETY](ACCOUNT_SAFETY.md)), advises waiting and sending one small probe, and, when
  the retry ran headless, names `--browser-visibility headed`
  ([BROWSER_MODES](BROWSER_MODES.md#the-retry-rule)). The one exception is `video upscale` with no scale given ([#1911](https://github.com/ffroliva/gflow-cli/issues/1911)): after two refused direct 1080p attempts it continues in the download menu at 720p or the 270p GIF only, never 1080p again; a menu offering neither, or a UI that cannot start, keeps the exit-10 refusal. A video
  upscale's hint also asks the person to check that the clip's download options offer the
  scale ([DIRECT_TRANSPORT § Refusals observed](https://github.com/ffroliva/gflow-cli/blob/develop/docs/DIRECT_TRANSPORT.md#refusals-observed)). Any failure after a direct submit was sent,
  a redirect or HTTP 401/403 included, reads `maybe` / `reconcile` and is never resent. A submit
  refused the same way on the UI path reads `no` / `wait` too.
- A refusal on the agent-centric composer (`GFLOW_CLI_AGENT_CENTRIC_COMPOSER=1`) arrives as one frame
  on the `flowCreationAgent/streamCreationAgentChat` stream, which the page aborts on, so the recorded
  body is empty. For a single-result run gflow reads that chunk from the browser while it waits. A stated
  `PUBLIC_ERROR_UNUSUAL_ACTIVITY` is `WafRejectionError` (exit 10, `retryable: false`), as on the classic
  layout. It reads `charged: maybe` / `next_action: reconcile`, like the direct command's other refusals:
  the command was sent and whether a refused channel send bills is not measured, so the hint asks to check
  the project and names the cooldown in [ACCOUNT_SAFETY](ACCOUNT_SAFETY.md). Exit 10 needs the reason to
  be read: when the CDP session cannot open, or the chunk states no reason, a run of several results is
  not watched, or the refusal states another reason, the channel is not typed. The wait then ends on the
  composer's error row or, when no usable result arrives, on the reply budget, as a `TransportTimeoutError`
  (exit 9, `maybe` / `reconcile`); a later result can still complete the run
  ([#2226](https://github.com/ffroliva/gflow-cli/issues/2226)). One
  refusal from real Flow was read this way, on macOS. `video chain` wraps it in `ChainPartialError` (exit 21) with
  the same cooldown advice.
- `image upscale` and `video upscale`: Flow refusing the upscale or export RPC as
  `PUBLIC_ERROR_UNUSUAL_ACTIVITY` is `WafRejectionError` (exit 10), never retryable, and its
  `charged` / `next_action` depend on the scale. The scales measured to spend no credits (1080p,
  720p and the 270p GIF for video, 2K for image;
  [spike](https://github.com/ffroliva/gflow-cli/blob/develop/docs/superpowers/spikes/2026-11-29-export-billing-720p-270p.md)) read `no` / `wait`;
  4K (a 4K video bills on click; 4K and 8K image billing was measured once at 0 credits and is still treated
  the same), and a refusal on the `jwpduf` status poll, which
  runs after Flow accepted the export, read `maybe` / `reconcile`. No `retry_after` is given:
  recovery time varies and no fixed cooldown is promised. Any other refusal of those RPCs stays
  `WireFormatError` (exit 7).
  A clip Flow has already rendered at the requested scale is served through `as29s` with no
  export RPC; a refusal there follows the same scale rule, and any other `as29s` error is
  ignored, because the page also uses `as29s` for its own reads. An `as29s` refusal during a
  fresh export ends it the same way, since it means the page itself is refused; there it reads
  the scale's refusal outcome even after Flow accepted the export
  ([#1570](https://github.com/ffroliva/gflow-cli/issues/1570)).
  The direct path reads the same refusal on the `jwpduf` poll and on the `as29s` read of the
  finished clip's URL, for a 1080p upscale, a text-to-video or an image-to-video, and stops at
  once with `maybe` / `reconcile` instead of waiting out its poll budget or reporting exit 7
  ([#1597](https://github.com/ffroliva/gflow-cli/issues/1597)).
  On the download-menu path, an upscale that times out after its click (`TransportTimeoutError`,
  exit 9), returns bytes that are not the file asked for, or has its export RPC refused for any
  other reason (`WireFormatError`, exit 7) follows the same scale rule: the free scales
  (1080p, 720p and 270p video, 2K image) read `no` / `retry` (re-running spends nothing), and
  4K reads `maybe` / `reconcile` and is never retryable
  ([#1571](https://github.com/ffroliva/gflow-cli/issues/1571),
  [#1599](https://github.com/ffroliva/gflow-cli/issues/1599)). On the direct upscale route a
  failure after the request was sent stays `maybe` / `reconcile`, like every direct request,
  except a refusal Flow names before rendering anything (for example
  `PUBLIC_ERROR_MODEL_ACCESS_DENIED` on a video `p0UkFb` or an image `SPrCad`): that is
  `UpscaleUnavailableError`, exit 22, `no` / `none`. Flow's throttle on a video `p0UkFb` or an
  image `SPrCad` (gRPC 8 `RESOURCE_EXHAUSTED`, or HTTP 429) is `RateLimitError`, exit 4,
  `charged: no`, at every scale; a gRPC 8 naming `INSUFFICIENT_CREDITS` on a video `p0UkFb` is
  a refusal of the item instead. A transient gRPC 13 (`INTERNAL`) or 14 (`UNAVAILABLE`) on a
  free scale (1080p or 720p video, 2K image) reads `no` / `retry`: a rerun of a video upscale
  reads the derived record first and polls one that exists and has not failed; it submits
  again only when Flow holds no usable record.
  `RelaunchFailed` (exit 15, `no` / `retry`) is raised when the browser cannot start again,
  either for the retry after a refusal (its detail names the refusal) or for a request that
  reached no Flow endpoint and falls back to the UI path. `BrowserSessionClosedError` reads
  `no` / `retry` where nothing was written: a `gflow project create` whose browser closes
  before Create is clicked, and a standalone `gflow project rename` (renaming again sets the
  same title). `TransportTimeoutError` (exit 9) also reads `no` / `retry`, not its class
  default `maybe`, when flow.google.com's projects page does not load in time while creating a
  project: Create was not clicked, so nothing exists
  ([#1892](https://github.com/ffroliva/gflow-cli/issues/1892)).
- When Flow confirms project creation but the title reply is lost, gflow can keep
  the saved title after verifying the project. If it cannot verify the project, or
  a standalone rename's title remains unconfirmed, `RpcResponseUnavailableError`
  reads `no` / `reconcile` and points to the project to check. No generation was
  submitted ([#1784](https://github.com/ffroliva/gflow-cli/issues/1784)).
- Sites that provably submitted nothing read `no`: the flow.google.com extend editor
  guard (`none`), the `/about` landing (`reauth`), the pre-read / pre-submit
  `flow.google.com` instruction-card refusal (`FlowHostMigratedError`, exit 36,
  `none` across `gflow instructions`, its MCP twins, and `movie run` when remaining work
  requires instruction sync, [#1812](https://github.com/ffroliva/gflow-cli/issues/1812)), and both
  balance-read failures.
- A failed free read reads `no`
  ([#1810](https://github.com/ffroliva/gflow-cli/issues/1810)): `gflow data media --check`,
  `gflow data download`, `gflow instructions list`, `gflow character list`,
  `gflow character show` and their MCP tools, `gflow scene show`, and the listing read of
  `gflow data sync --names` on an account Flow serves on labs.google (on flow.google.com that
  command already reads `no`). Where the class says `reconcile`, these read `retry`, because
  re-running writes nothing and spends nothing; `reauth`, `fix_input` and `retry_after` are
  kept. Every other read keeps its class outcome, so a read that runs during or after a write
  or a billed step is not reported as free: the re-read after a character's portrait upload,
  the scene read-back after a scene write, and the download of a clip a generation or
  `movie run` just billed. A labs route Flow has retired (Flow replies that the route no
  longer exists) is raised as `no` / `none`, because that request ran nothing; a command
  that had already billed work, such as a chain, an extend or a credit-capped run, reports
  that earlier work's outcome instead.
- On flow.google.com, an error raised inside a generation's pre-submit steps reads
  `charged: no` (#1320, [#1968](https://github.com/ffroliva/gflow-cli/issues/1968)): the settings pane, frame, reference and character attach, the
  prompt, and a submit button that is missing or stays disabled on the classic composer
  (missing only, on the agent-only composer), the source read and anchors of
  `video extend` (including an Extend menu item Flow shows disabled: exit 35, #1334),
  the tile and menu steps of `image upscale` and `video upscale` before the export click, and any failure of a reference upload (an upload is never a billed
  generation). A gflow error keeps its class `next_action`. An unclassified exception
  (such as a raw browser-driver timeout) raised inside one of those steps, or inside a
  free-read region, also reads `charged: no`, keeping `next_action: none`,
  `retryable: false` and exit 1 (withheld if a submit request was observed leaving the
  page). If such a submit left while an image or video prompt was composed (for example a
  stray Enter in a mention picker), gflow does not click Create: the run stops with exit 23,
  `charged: maybe`, `next_action: reconcile`, not retryable, because Flow may run that submit
  and a second click could be billed again
  ([#2018](https://github.com/ffroliva/gflow-cli/issues/2018)). Outside them, for example on
  the first page load, it still reads `maybe`. On the
  MCP, worker and `serve` surfaces, an image or video generation that drives Flow's UI (not
  `video extend` or `video edit`, which record it at the click) records
  `submit_attempted` before the drive starts, so an unclassified exception raised during
  that drive is stored `indeterminate` with `charged: maybe` and `next_action: reconcile`,
  even when nothing was sent; an unreadable task checkpoint does the same. There, only a
  gflow error, or an unclassified one raised before that checkpoint, reads `no`.
  A raw closed browser page raised in a pre-submit step keeps
  `charged: no` when wrapped as `BrowserSessionClosedError` (exit 15). A submit the route
  guard aborts in the browser reads `no` / `retry`, unless a submit of the same run
  had already left the browser: that aborted stray never reached Flow, so it does not end
  the run, which returns its own clip or images or fails on its own outcome (#1529). A
  refusal whose abort fails reads `maybe` / `reconcile` and, after the submit left, fails
  the run naming the run's clip or images. A request that left without the guard's
  judgment outranks any refusal and reads `maybe` / `reconcile`. Every submit frame of a
  batched request is checked. A refusal of a request that is not a submit waits up to
  1 s for the run's own submit before it reads `no`. If collection fails after Flow accepted
  a video on the classic or agent-only composer, on the labs composer, or through
  `video edit` or `video extend` on flow.google.com (in the poll, the download, the read
  of the clip's bytes, or the local save of an extension), the error reads `maybe` /
  `reconcile` (a finished clip whose download failed keeps `yes`) and names the accepted
  clip in `completed_media_ids`. A `reauth` or `fix_input` action is kept. Unexpected
  failures with accepted media report `retryable: false` in CLI, MCP, and worker errors,
  with the media ids in `detail`. A closed browser page in that window also reads exit 1,
  not `BrowserSessionClosedError` (exit 15), whose class means "recreate the client and
  retry". The direct transport names the accepted clip the same way once Flow's submit
  reply names it: a poll timeout, a refusal frame on a later
  read, a failed download, or an unexpected error other than a named content refusal ends
  with that error's own class and exit code (a closed page reads `NetworkError`, exit 6)
  and the same `charged`, `next_action` and `completed_media_ids`;
  `gflow data download <media_id>` saves the clip with no new submit (#1701).
  After a later link fails this way, `video chain` reports the clips already saved to disk
  as a partial result (exit 21). The chain records the accepted link at
  `.gflow-pending-<media_id>.mp4` in its output directory, and `--resume-from` refuses to
  continue until that file exists: download the accepted clip to that path, then resume.
  On flow.google.com, a browser page that closes after the submit click and before Flow's
  reply is read (in the click itself, the project listing read, or the reply wait), for a
  video or an image, reads `TransportTimeoutError` (exit 9) with `charged: maybe`,
  `retryable: false` and `next_action: reconcile`, not `BrowserSessionClosedError` (exit
  15): no media id is known yet, but Flow may have accepted the submit (#1761). A page that
  closes before the click submitted nothing and stays exit 15, retryable.
  Any other failure at or after the click keeps the class default. On the labs
  (`labs.google`) composer, a selector drift found while
  configuring settings, the prompt, navigation, video settings, the video editor mode or
  a character reads `no` as well
  ([#1336](https://github.com/ffroliva/gflow-cli/issues/1336)); a drift after the labs
  submit keeps `maybe`.

`operation_id` is only set where an id already exists on the error.

## Every `type`

Exit codes come from `errors.EXIT_CODE_MAP`; a class without its own entry inherits
its parent's, and an unmapped class exits 1. Exit 33 is not an error: `gflow doctor`
uses it for "findings present". Exit 80 is not an error either: see
[Partial image results](#partial-image-results).

For `gflow tools run`, an LLM endpoint that has not been configured raises
`ConfigurationError` (exit 11) with remediation for `GFLOW_CLI_LLM_API_KEY` or
`GFLOW_CLI_LLM_BASE_URL`. A configured endpoint's timeout, HTTP or connection failure raises
`NetworkError` (exit 6). Neither reaches Flow, so both read `charged: no`; the `NetworkError`
reads `next_action: fix_input` when the endpoint refused the request (HTTP 4xx other than 408 and
429) or stopped its reply at the output token limit (`finish_reason: length` or `max_tokens`), and
`retry` otherwise.

| `type` | Class | Exit | `charged` | `next_action` |
|---|---|---|---|---|
| `https://gflow-cli.dev/errors/api-error` | `FlowApiError` | 1 | `maybe` | `none` |
| `https://gflow-cli.dev/errors/batch-integrity` | `BatchIntegrityError` | 1 | `no` | `reconcile` |
| `https://gflow-cli.dev/errors/batch-partial` | `BatchPartialError` | 1 | `no` | `reconcile` |
| `https://gflow-cli.dev/errors/recaptcha-mint` | `RecaptchaError` | 1 | `no` | `none` |
| `https://gflow-cli.dev/errors/task-cancelled` | `TaskCancelledError` | 1 | `no` | `none` |
| `https://gflow-cli.dev/errors/task-not-found` | `TaskNotFoundError` | 1 | `no` | `fix_input` |
| `https://gflow-cli.dev/errors/aisandbox-auth` | `AisandboxAuthError` | 3 | `maybe` | `reauth` |
| `https://gflow-cli.dev/errors/auth-expired` | `AuthExpiredError` | 3 | `maybe` | `reauth` |
| `https://gflow-cli.dev/errors/rate-limit` | `RateLimitError` | 4 | `no` | `retry_after` |
| `https://gflow-cli.dev/errors/content-policy` | `ContentPolicyError` | 5 | `maybe` | `fix_input` |
| `https://gflow-cli.dev/errors/media-download` | `MediaDownloadError` | 6 | `no` | `retry` |
| `https://gflow-cli.dev/errors/network` | `NetworkError` | 6 | `maybe` | `retry` |
| `https://gflow-cli.dev/errors/rpc-response-unavailable` | `RpcResponseUnavailableError` | 7 | `maybe` | `reconcile` |
| `https://gflow-cli.dev/errors/wire-format` | `WireFormatError` | 7 | `maybe` | `reconcile` |
| `https://gflow-cli.dev/errors/auth-missing` | `AuthMissingError` | 8 | `no` | `reauth` |
| `https://gflow-cli.dev/errors/transport-timeout` | `TransportTimeoutError` | 9 | `maybe` | `retry` |
| `https://gflow-cli.dev/errors/waf-rejection` | `WafRejectionError` | 10 | `maybe` | `retry` |
| `https://gflow-cli.dev/errors/chain-manifest` | `ChainManifestError` | 11 | `no` | `fix_input` |
| `https://gflow-cli.dev/errors/character-not-found` | `CharacterNotFoundError` | 11 | `no` | `fix_input` |
| `https://gflow-cli.dev/errors/configuration` | `ConfigurationError` | 11 | `no` | `fix_input` |
| `https://gflow-cli.dev/errors/profile-access` | `ProfileAccessError` | 11 | `no` | `fix_input` |
| `https://gflow-cli.dev/errors/browser-sandbox-unavailable` | `BrowserSandboxUnavailableError` | 11 | `no` | `fix_input` |
| `https://gflow-cli.dev/errors/profile-engine-downgrade` | `ProfileEngineDowngradeError` | 11 | `no` | `fix_input` |
| `https://gflow-cli.dev/errors/profile-locked` | `ProfileLockedError` | 11 | `no` | `wait` |
| `https://gflow-cli.dev/errors/auth-login-timeout` | `AuthLoginTimeoutError`, `IdentityRecheckPendingError` | 12 | `no` | `reauth` |
| `https://gflow-cli.dev/errors/security` | `SecurityError` | 13 | `no` | `fix_input` |
| `https://gflow-cli.dev/errors/auth-browser-rejected` | `AuthBrowserRejectedError` | 14 | `no` | `reauth` |
| `https://gflow-cli.dev/errors/browser-session-closed` | `BrowserSessionClosedError` | 15 | `maybe` | `retry` |
| `https://gflow-cli.dev/errors/relaunch-failed` | `RelaunchFailed` | 15 | `no` | `retry` |
| `https://gflow-cli.dev/errors/data-integrity` | `DataIntegrityError` | 16 | `maybe` | `fix_input` |
| `https://gflow-cli.dev/errors/data-migration` | `DataMigrationError` | 16 | `maybe` | `fix_input` |
| `https://gflow-cli.dev/errors/data-store` | `DataStoreError` | 16 | `maybe` | `fix_input` |
| `https://gflow-cli.dev/errors/model-mode-incompatibility` | `ModelModeIncompatibilityError` | 17 | `no` | `fix_input` |
| `https://gflow-cli.dev/errors/model-access-denied` | `ModelAccessDeniedError` | 11 | `no` | `fix_input` |
| `https://gflow-cli.dev/errors/video-model-selection` | `VideoModelSelectionError` | 18 | `no` | `fix_input` |
| `https://gflow-cli.dev/errors/scene-concat` | `SceneConcatError` | 19 | `no` | `fix_input` |
| `https://gflow-cli.dev/errors/video-assembly` | `VideoAssemblyError` | 1 | `no` | `fix_input` |
| `https://gflow-cli.dev/errors/svg-conversion` | `SvgConversionError` | 1 | `no` | `fix_input` |
| `https://gflow-cli.dev/errors/frame-extraction` | `FrameExtractionError` | 20 | `maybe` | `fix_input` |
| `https://gflow-cli.dev/errors/video-processing` | `VideoProcessingError` | 20 | `no` | `fix_input` |
| `https://gflow-cli.dev/errors/chain-partial` | `ChainPartialError` | 21 | `maybe` | `reconcile` |
| `https://gflow-cli.dev/errors/upscale-unavailable` | `UpscaleUnavailableError` | 22 | `no` | `none` |
| `https://gflow-cli.dev/errors/server-cancel-unavailable` | `ServerCancelUnavailableError` | 22 | `maybe` | `reconcile` |
| `https://gflow-cli.dev/errors/ui-selector-drift` | `UiSelectorDriftError` | 23 | `maybe` | `none` |
| `https://gflow-cli.dev/errors/browser-engine-unavailable` | `BrowserEngineUnavailableError` | 24 | `no` | `fix_input` |
| `https://gflow-cli.dev/errors/flow-agent-ui` | `FlowAgentUiError` | 25 | `maybe` | `retry` |
| `https://gflow-cli.dev/errors/media-attribution` | `MediaAttributionError` | 26 | `maybe` | `reconcile` |
| `https://gflow-cli.dev/errors/media-upload-rejected` | `MediaUploadRejectedError` | 27 | `no` | `fix_input` |
| `https://gflow-cli.dev/errors/ui-mode-unavailable` | `UiModeUnavailableError` | 28 | `no` | `retry` |
| `https://gflow-cli.dev/errors/mention-index-unavailable` | `MentionIndexUnavailableError` | 29 | `no` | `fix_input` |
| `https://gflow-cli.dev/errors/queue-schema` | `QueueSchemaError` | 30 | `no` | `fix_input` |
| `https://gflow-cli.dev/errors/flow-app` | `FlowAppError` | 31 | `maybe` | `retry` |
| `https://gflow-cli.dev/errors/reference-not-found` | `ReferenceNotFoundError` | 32 | `no` | `fix_input` |
| `https://gflow-cli.dev/errors/sync-partial` | `SyncPartialError` | 34 | `no` | `retry` |
| `https://gflow-cli.dev/errors/extend-unavailable` | `ExtendUnavailableError` | 35 | `no` | `none` |
| `https://gflow-cli.dev/errors/flow-host-migrated` | `FlowHostMigratedError` | 36 | `no` | `none` |
| `https://gflow-cli.dev/errors/insufficient-credits` | `InsufficientCreditsError` | 37 | `no` | `wait` |
| `https://gflow-cli.dev/errors/provider-credits` | `ProviderCreditsError` | 37 | `no` | `wait` |
| `https://gflow-cli.dev/errors/flow-account-chooser` | `FlowAccountChooserError` | 38 | `no` | `reauth` |
| `https://gflow-cli.dev/errors/flow-access-unavailable` | `FlowAccessUnavailableError` | 39 | `no` | `none` |
| `https://gflow-cli.dev/errors/credit-cap-exceeded` | `CreditCapExceededError` | 45 | `no` | `fix_input` |
| `https://gflow-cli.dev/errors/upload-consent-required` | `UploadConsentRequiredError` | 46 | `no` | `consent` |
| `https://gflow-cli.dev/errors/model-quota-reached` | `ModelQuotaReachedError` | 47 | `no` | `wait` |

`model-access-denied` (exit 11) means Flow refused an image submit because the account may not
use the model (`PUBLIC_ERROR_MODEL_ACCESS_DENIED`, #2055). Nothing was generated: pass another
`--model`, for example `nano2`. The upscale routes report the same reason as
`upscale-unavailable` (exit 22).

Two video model errors stop a request before submission.

- `model-mode-incompatibility` (exit 17) means gflow does not accept the selected
  model for that mode. For example, choose a Veo 3.1 model for `gflow video chain`.
- `video-model-selection` (exit 18) means gflow could not select the requested
  model in Flow's picker. Nothing was submitted. The detail lists the models Flow offered:
  pass the `--model` value of one of them (`gflow models list`). An empty list means the
  menu did not open, so run the command again. If the picker itself was missing, or the
  model is listed, Flow's model picker may have changed.
- `flow-access-unavailable` (exit 39) means Flow showed its "you don't have access" screen:
  this Google account cannot open Flow. Nothing expired and nothing was charged, and
  signing in again cannot change it. Flow needs an age-verified account (18 or older) in a
  supported country; a Google AI or qualifying Workspace plan is needed only for some
  features. Check Google's eligibility page (https://support.google.com/flow/answer/16353333)
  and open https://flow.google.com on this account to confirm.

`model-quota-reached` (exit 47) means Flow refused a generation because its model quota pool is
used up (Flow's `PUBLIC_ERROR_PER_MODEL_DAILY_QUOTA_REACHED*` reply, e.g. `--model nano3` after
its limit is spent, [#1999](https://github.com/ffroliva/gflow-cli/issues/1999)). A
refused submit is a definite answer: no image was made, nothing was charged (`charged: "no"`,
`next_action: "wait"`, `retryable: false`), and there is nothing to look for in the project. A
quota refusal that arrives after Flow accepted work (an `iFxMud` status reply, or a later link of
a chain), or while another submit of the run may still be billed (a run that sent more than
one `Z9cAtf` submit), reads `charged: "maybe"` or `"yes"` with `next_action: "reconcile"`: follow the error's
`charged` and `next_action` fields. Flow resets each
model's limit, and a refused request does not count against it ([Flow help](https://support.google.com/flow/answer/16729550)). Nano Banana 2.1 and Nano Banana 2 Lite share one limit; Nano Banana 3 has separate 1K and 2K limits. The same refusal can occur on video submits, `image layers`, `image svg`, and character creation, so choosing another image model is not general advice. It is a different limit from credits (`insufficient-credits`, exit 37). gflow reads it from the submit reply (direct `ogiZ0b` and the UI-observed `ogiZ0b` and `Z9cAtf` replies) on `flow.google.com`; a refusal Flow shows only as a card in the project grid, with no reply gflow can read, still ends as a timeout (exit 9, `charged: "maybe"`). An `ogiZ0b` submit reply that carries both the quota frame and a generation record is not a quota refusal: the UI route returns the images, and a direct submit reports an indeterminate outcome (exit 6, `charged: "maybe"`, `next_action: "reconcile"`). Another refusal in the same reply (for example, unusual activity) still applies. A status reply that carries both is still exit 47, with `charged: "maybe"` and `next_action: "reconcile"`.

An image generation (`t2i` / `i2i`) refused this way also carries `resets_at` (ISO 8601, UTC), and
the hint names it, when gflow's catalog holds an open window for that model's limit on the profile.
A multi-prompt `image t2i` or `gflow run` row reports it inside the row's error text.
It is an estimate, computed as [`gflow data usage`](USAGE.md#gflow-data-usage) computes it:
generations made outside gflow can move it. Nano Banana 3 at 1K and 2K is counted together, so
its estimate can be earlier than the real reset. The field is omitted when there is no open window
or the catalog cannot be read, and on video, layer, SVG and character refusals.

### Content-safety and IP-filter reasons

Flow's content-safety reasons (`PUBLIC_ERROR_UNSAFE_GENERATION`, `PUBLIC_ERROR_UNSAFE_CONTENT`,
`PUBLIC_ERROR_UNSAFE_FACE`, `PUBLIC_ERROR_UNSAFE_IDENTITY`, and
`PUBLIC_ERROR_IMAGE_OUTPUT_IP_FILTER`) map to `ContentPolicyError` (exit 5, `next_action: fix_input`,
never retryable) across HTTP 400 replies, RPC error frames, and status polls.

- `PUBLIC_ERROR_IMAGE_OUTPUT_IP_FILTER` means Flow filtered the generated image because its output
  matched protected intellectual property. gflow does not retry it; describe a
  different, non-copyrighted subject without recognizable characters, logos, or trademarks. Billing
  for an IP-filtered generation attempt has not been measured live, so `charged` reports `maybe`, and a `movie run` scene refused for this
  reason is reported `unconfirmed` and is not sent again by a re-run, unless Flow proved it did not charge. When
  the run ends in an error, that error reads `next_action: reconcile` ([MOVIE](MOVIE.md),
  [#2232](https://github.com/ffroliva/gflow-cli/issues/2232)). A reply that carries generated images beside this reason is
  still read as the refusal; whether Flow sends one has not been measured.

### Provider credits

`provider-credits` (exit 37) means a third-party provider that gflow calls on the user's own key,
such as ElevenLabs for `gflow audio generate` or the Gemini API for
`--provider gemini`, refused a request because that account's quota is
spent. No Flow credit is involved, and `gflow credits` does not show the balance: top up the
provider account or wait for its allowance to reset. Sounds already made are kept, and running
the plan again generates only the rest. It shares exit 37 with `insufficient-credits` because the
caller's branch is the same, and `ProviderCreditsError` is a subclass of
`InsufficientCreditsError`.

`media-attribution` (exit 26) means gflow could not establish which project
assets the request produced. Inspect the project's recent results before
submitting again, since the generation may already have been billed. `gflow reconcile`
exits 26 with the same type when a job stays unsettled: `next_action` is `wait` while
Flow is still generating it, and `reconcile` when Flow's listing does not prove the outcome
([USAGE § `gflow reconcile`](USAGE.md#gflow-reconcile)).

### Envelopes built without an error class

These are built by hand in the MCP server or the worker queue, and carry the same
members. They have no exit code of their own.

| `type` | Built by | Exit | `charged` | `next_action` |
|---|---|---|---|---|
| `https://gflow-cli.dev/errors/unknown` | MCP and worker, an unclassified failure (the raw message is never shared; MCP carries `exception_class`, the crash `fingerprint`, an opaque `incident` `{id, capture_status}` when captured, and points to `gflow_feedback` / `gflow feedback`; the worker's `detail` is its SHA-256 and `class` names the exception class; reads `charged: no` when raised inside a pre-submit or free-read region with no submit sent, keeping `next_action: none`; once the worker records a `submit_attempted` checkpoint or cannot read its task checkpoint, it fails closed to `indeterminate` with `charged: maybe` and `next_action: reconcile` even if no submit was sent) | — | `maybe` | `none` |
| `https://gflow-cli.dev/errors/bad-parameter` | MCP, a tool argument it refuses; CLI `--json`, a usage error raised by the command (exits 2) | — | `no` | `fix_input` |
| `https://gflow-cli.dev/errors/confirmation-required` | MCP `gflow_media_trash` or `gflow_delete_collection` without `confirm=true`; CLI `gflow collection delete` without `--yes` in non-interactive `--json` mode (exits 2, with `next_action`); CLI `gflow media trash` without `--yes` in non-interactive `--json` mode (exits 2, and its envelope omits `next_action`); CLI `gflow video extend` and `gflow video chain` without `--yes` when stdin is not a terminal and a run would submit (exits 2 before any request, in the `{"status": "fail", "error": {...}}` envelope with `next_action`; without `--json` a one-line message on stderr) | — | `no` | `fix_input` |
| `https://gflow-cli.dev/errors/no-profile` | MCP and CLI `--json` (exits 2), no profile, or its directory is missing | — | `no` | `reauth` |
| `https://gflow-cli.dev/errors/no-default-profile` | MCP and CLI `--json` (exits 2), several profiles and no default | — | `no` | `fix_input` |
| `https://gflow-cli.dev/errors/profile-marker-missing` | MCP `gflow_auth_status` | — | `no` | `reauth` |
| `https://gflow-cli.dev/errors/cookie-store-unreadable` | MCP `gflow_auth_status` | — | `no` | `reauth` |
| `https://gflow-cli.dev/errors/profile-unavailable` | MCP `gflow_auth_status`, the headless Chrome cookie read could not run (`detail` names the error class) | — | `no` | `retry` |
| `https://gflow-cli.dev/errors/verification-error` | MCP `gflow_auth_status` | — | `no` | `retry` |
| `https://gflow-cli.dev/errors/indeterminate-outcome` | Worker, interrupted after a submit was attempted, or MCP task row missing after execution | — | `maybe` | `reconcile` |
| `https://gflow-cli.dev/errors/daemon-recovery` | Worker, interrupted before any submit | — | `no` | `retry` |
| `https://gflow-cli.dev/errors/cancelled` | Worker queue, a task cancelled before any submit: `gflow cancel` / MCP `tasks/cancel` (state `cancelled`), or a server shutdown that stopped it | — | `no` | `none` |

An unclassified CLI failure (`UnexpectedError`) names the exception class (`exception_class`), the crash signature (`fingerprint`), and the local incident bundle path when one was written, without printing the raw exception message (unless `GFLOW_CLI_DEBUG_TRACEBACK=1` is set). Its guidance points to `gflow feedback` rather than re-running a command that may spend quota again, and notes that re-running with `GFLOW_CLI_DEBUG_TRACEBACK=1` repeats the generation. It reads `maybe` / `none` by default, or `no` / `none` when raised inside a pre-submit or free-read region with no submit sent ([#1968](https://github.com/ffroliva/gflow-cli/issues/1968)). Every
error `gflow_auth_status` returns reads `charged: no`, including its dead-session
`auth-expired`. A task that ended without a recorded error reads `maybe` / `reconcile`.
A task `gflow cancel` / `tasks/cancel` aborts after its submit is stored `abandoned` with
`server-cancel-unavailable` (`maybe` / `reconcile`); one a server shutdown stopped after
its submit is `indeterminate-outcome`, still `reconcile`, because Flow may have made it.
`TaskCancelledError` is what a worker raises when it finds its row aborted at the submit
gate; it never reaches the queue row, which stays `cancelled`. `gflow reconcile <id>` settles an
`abandoned` or `indeterminate` task, or a `failed` one that says `reconcile`, when Flow's listing
proves its outcome. None of the worker's documents carries an
HTTP `status`: no HTTP call failed.

`tests/test_problem_details_extensions.py` fails when a `type` is missing here or a row
disagrees with what the code emits.

## Gemini API images

`gflow image t2i` and `image i2i` with `--provider gemini`
([USAGE](USAGE.md#images-through-the-gemini-api)) report `route` `gemini:interactions`. gflow
does not retry a request. The one exception is a stored-interaction edit answered with HTTP 404,
which is sent once more with the image itself. Exit codes below are the default mode's.

| Outcome | Class (exit) | `charged` | `next_action` |
|---|---|---|---|
| No key, or a key that cannot be sent | `ConfigurationError` (11) | `no` | `fix_input` |
| Flow-only option, unusable reference or output location | `ConfigurationError` (11) | `no` | `fix_input` |
| HTTP 401, 403, or 400 `API_KEY_INVALID` | `ConfigurationError` (11) | `no` | `fix_input` |
| HTTP 402 (prepayment or credit) | `ProviderCreditsError` (37) | `no` | `fix_input` |
| HTTP 429 | `RateLimitError` (4), with `retry_after` when sent | `no` | `retry_after` |
| Other HTTP 400, 404 | `ConfigurationError` (11) | `no` | `fix_input` |
| HTTP 500, 501, 502, 503 | `NetworkError` (6) | `no` | `retry` |
| HTTP 499, 504 | `TransportTimeoutError` (9) | `maybe` | `reconcile` |
| Connection failed before the request was sent | `NetworkError` (6) | `no` | `retry` |
| Timeout or drop after the request was sent | `TransportTimeoutError` (9) | `maybe` | `reconcile` |
| Blocked, or no image produced | `ContentPolicyError` (5) | `maybe` | `fix_input` |
| Any other reply without a readable image | `WireFormatError` (7) | `maybe` | `reconcile` |
| Returned image fails decode (raw bytes kept at the output path) | `WireFormatError` (7), names the path and interaction id | `yes` | `reconcile` |
| Image returned but not saved | `ConfigurationError` (11), names the interaction id | `yes` | `reconcile` |

With `reconcile`, check the usage of the key in Google AI Studio before running the command
again. A run interrupted by Ctrl-C or a process shutdown is recorded as failed, also when images
were saved before: the record says that the call in flight may have been charged, or names the
interaction whose image was not saved. `gflow data errors prune` keeps such a record when it saved
an image. `gflow cancel` stops a queued job before its next call, so that run is recorded like any
other partial run.

**Partial result.** With `-n` above 1, a failure after at least one saved image exits **80**. The
error is the failing call's own, with `charged: "yes"`. Advice to retry becomes `reconcile`:
the hint asks only for the missing images when the failed call was not billed; otherwise it says
to check the key's usage, because asking again could pay twice. Other advice, such as
`fix_input`, stays. An error gflow did not expect keeps the saved images and says `reconcile`.
History records a run that fails after a saved image as succeeded, with no error, as it does a
partial Flow run; the saved images stay usable by media id. An interrupted run is the exception
described above.
The `--json` result carries `partial`, `requested`, `returned`, `error`, `charged` and
`next_action`, and no `missing_media_ids`.

## Partial image results

`image t2i` and `image i2i` with `--count` above 1 exit **80** when some of the images
were saved and the download of the next one failed
([#1477](https://github.com/ffroliva/gflow-cli/issues/1477)). It is a usable result, not
an error, so it has no `type` and is outside `EXIT_CODE_MAP`; exit 0 stays reserved for a
run that saved every image it asked for. Exit 80 is the same in both exit-code modes.

The saved files are printed (and listed under `images` with `--json`), the media ids that
were not saved are printed on stderr, and the `--json` result adds:

| Member | Meaning |
|---|---|
| `partial` | `true` |
| `requested` | Images asked for (`--count`) |
| `returned` | Images saved |
| `missing_media_ids` | Media ids Flow made that were not saved; they stay in the Flow project |
| `charged` | `no`: image generation spends no credits (see [`charged`](#charged)) |
| `next_action` | `reconcile`: fetch the missing ids from the Flow project instead of regenerating them, which would spend the daily image quota again |
| `retryable` | `false` |

The catalog records the run as succeeded: the missing images keep their asset rows with
no local file. When no image was saved the run stays a failure, and its stderr hint names
every media id. Over MCP the same run is a `completed` task carrying the same members
(see [MCP.md](MCP.md)). A script that accepts partial results can test for it:
`gflow image t2i ... --count 2 || [ $? -eq 80 ]`.

`movie run` uses the same exit 80 when some scenes' clips are on disk and others are not
(a failed scene, or a scene billed and not downloaded). A run that delivered no scene
exits with its first scene's error. A run stopped by `--fail-fast` or by the credit cap
exits with that error's code, as before. A clip stored in cloud storage (`GFLOW_CLI_STORAGE_URI`) counts as on disk
without a check. See [MOVIE.md](MOVIE.md)
([#1717](https://github.com/ffroliva/gflow-cli/issues/1717)).

`video edit` with `--count` above 1 also exits **80** when at least one edited clip was
saved and other variants failed, timed out before reaching a terminal status, or failed
relocation ([#1948](https://github.com/ffroliva/gflow-cli/issues/1948)); `--json` carries the
same `partial`, `requested`, `returned`, and `missing_media_ids` fields with `charged: "yes"`,
`next_action: "reconcile"`, and `retryable: false`, plus per-variant `results[]`
(`outcome: "unknown"` when a timed-out variant is still rendering).

## Exit codes: the stable core (opt-in in this release)

In this release, gflow introduces a stable exit-code core. The default remains today's
legacy codes. Scripts opt in to the new codes by setting `GFLOW_CLI_EXIT_CODES=2`.

The core reserves low codes for broad outcomes:
- `0`: success.
- `1`: general error.
- `2`: command-line usage or invalid input.
- `3`: authentication failure (expired session or missing profile).
- `4`: accepted and still running (reserved for asynchronous execution; emitted by nothing in this release).
- `5–9`: reserved.
- `130`: interrupted by signal (SIGINT).

Specific error causes move into the 40–63 range. Codes 10–39 remain unchanged.

### Legacy to stable core mapping

| Legacy code | Core code (mode 2) | Error class / Meaning |
|---|---|---|
| `0` | `0` | Success (unchanged) |
| `1` | `1` | General or unclassified error (unchanged) |
| `2` | `2` | CLI usage or input error (unchanged) |
| `3` | `3` | `AuthExpiredError` (unchanged) |
| `4` | `40` | `RateLimitError` (rate limit or quota hit) |
| `5` | `41` | `ContentPolicyError` (content safety refusal) |
| `6` | `42` | `NetworkError` (transient connection or HTTP failure) |
| `7` | `43` | `WireFormatError` (unexpected response shape) |
| `8` | `3` | `AuthMissingError` (missing credentials; merged with auth code 3) |
| `9` | `44` | `TransportTimeoutError` (browser or network timeout) |
| `10–39` | `10–39` | Specific causes (WAF, config, data store, credits, etc.; unchanged). `22` stays `22` for both `UpscaleUnavailableError` and `ServerCancelUnavailableError` (`gflow cancel` on a submitted job, #1198) |
| `45` | `45` | `CreditCapExceededError` (Flow's pre-submit quote is unreadable or exceeds `--max-credits`, #1355; same code in both modes) |
| `46` | `46` | `UploadConsentRequiredError` (Flow's upload-rights confirmation is open and no upload request left the page, #1496; same code in both modes) |
| `47` | `47` | `ModelQuotaReachedError` (Flow's per-model quota pool is used up, #1999; same code in both modes) |
| `130` | `130` | Interrupted by user (unchanged) |

In the shared `--json` error envelope (and MCP queued failures), `exit_code` reports the
active process exit code (40 under mode 2, or 4 by default), and `exit_code_legacy` always
reports the legacy code. The process exit status follows the active mode on every command.

### Deprecation cycle

The change ships over three releases:
1. **This release:** the legacy codes stay the default. Opt in with `GFLOW_CLI_EXIT_CODES=2`, in the environment or in `.env`.
2. **A later release:** the stable core becomes the default. `GFLOW_CLI_EXIT_CODES=1` restores the legacy codes and prints a one-line deprecation notice on stderr.
3. **The release after that:** the legacy codes are removed.

