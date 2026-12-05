# Spike: Flow read count per command, and the read-cache decision (#1801)

**Date:** 2026-12-05 · **Account:** one account served `flow.google.com` · **Base:** `develop` d53f3b29
· **Cost:** 0 credits. The balance read the same before and after the video runs. One `image t2i`
ran on a free image model. Every video submit was aborted before it left the process or the
browser. No project was created.
· **Script:** [`scripts/dev/spike_read_count_1801.py`](../../../scripts/dev/spike_read_count_1801.py)
· **Plan:** [wire platform phase 2, Task 4](../plans/2026-12-05-wire-platform-phase-2/PLAN.md)

## Questions

1. Which paths does a Flow read take, and which of them does gflow send itself?
2. How many reads does each command make, keyed by RPC id and route, cold and warm?
3. Which reads repeat within one command, and across commands in one session?
4. Which reads feed a billed decision, and how stale may each one be?
5. One cache port, or aligned TTL rules for the existing per-read caches?

## Method

The script runs real `gflow` commands in one Python process (Click's `CliRunner`) and counts
three senders separately:

| Side | Counted at | Covers |
|---|---|---|
| `gflow:httpx` | `httpx.AsyncClient.send` / `httpx.Client.send` | `flow_wire._execute_direct_rpc` and its shell GET, the `direct_http` gateway, any other direct HTTP |
| `gflow:apireq` | Playwright `APIRequestContext` methods | every `page.request.*` / `context.request.*` call, including `_get_json` |
| `page` | a `request` listener on every browser context gflow opens | what Flow's page sends, plus navigations gflow starts and the `fetch` calls gflow evaluates inside the page (`api/transports/_media_trash_wire.py:43`, `api/transports/_fingerprint.py:122`) |

A `page.route` handler or page listener does not see `APIRequestContext` traffic, so that
traffic is counted at the sender. **Counts are per frame:** a `batchexecute` POST counts once
for each `f.req` frame it carries, as sent, so a POST that carries the same RPC twice counts
twice (`batchexecute:<rpcid>`). When the body does not parse, each id in the URL's `rpcids`
counts instead. Other requests are keyed `<METHOD> <host><path>`, with only whole path
segments that are ids folded to `{id}` (UUIDs, all digits, opaque ids of 30 characters or
more); `v1` and a `:method` suffix are kept, so a submit and its poll key apart. Static page
resources (scripts, styles, images, fonts, media) are totalled, not keyed.

**`APIRequestContext` call sites.** Every `page.request.*` / `context.request.*` call in
`src/gflow_cli`, each counted as `gflow:apireq`:

| Call site | Function | Sends |
|---|---|---|
| `api/_flow_session.py:760` | `_fetch_access_token` | labs session read (`ctx.request.get`) |
| `api/_flow_session.py:948` | `_post_json` | every JSON POST through the client, billed ones included (`_flow_media_edit.py:222`, `:355`) |
| `api/_flow_session.py:1001` | `_patch_json` | JSON PATCH |
| `api/_flow_session.py:1034` | `_get_json` | JSON GET, e.g. `projectInitialData` |
| `api/_flow_workspace.py:688` | `fetch_project_listing` | project listing (`ctx.request.get`) |
| `api/_flow_generation.py:328` | `download` | generated media download |
| `api/_flow_generation.py:371` | `download_image` | image download |
| `api/transports/_common.py:750` | `get_signed_media` | signed media URL |
| `api/transports/agent_only_composer.py:1825` | `download_video` | clip download |
| `api/transports/drivers/agentic.py:527` | `_reconcile_instructions` | labs session read |
| `api/transports/drivers/agentic.py:565` | `_reconcile_instructions` | instruction-card PATCH |
| `auth/internal_chromium.py:220` | `poll_session_until_authenticated` | labs session poll |
| `auth/renew.py:127` | `_await_labs_refresh` | labs session read |
| `auth/verification.py:221` | `_fetch_session` | labs session read (`ctx.request.get`) |
| `auth/verification.py:589` | `_verify_migrated_host_fallback` | session read (`ctx.request.get`) |

**Cold and warm.** Each CLI command is its own process, so "cold" is the first run in a fresh
process. "Warm" is a second run in the same process: only per-process state carries over (the
shell tokens, the signed-out mark). Each browser command opens a new browser, so warm and
cold are the same for it.

**Video at 0 credits.** With `--abort-submits`, one allow-list guards every sender. A
`batchexecute` passes only when it has at least one parsed body frame or URL RPC id, and every
RPC it names, in the URL or in a body frame, is one the read-only commands were measured sending,
or the free upload `maseQ`; a body with no frames or an unreadable body is blocked even when the
URL names an allowed id. Any other id is blocked, so an unknown billed RPC fails closed. Any aisandbox
`generate`, `upsample` or `batchAsync*` call is blocked, and so is any request that carries a
marker token placed in the prompt.

- `httpx` (async and sync) and `APIRequestContext` (`page.request` / `context.request`) raise a
  `BaseException` before the send. The direct gateway passes it through as it does a cancel, so
  no indeterminate send is recorded and no fallback runs.
- In the browser a route aborts the request. The route is re-registered on top of every route
  gflow installs, so a production handler that calls `continue_()` cannot pass a submit
  underneath it.

The script refuses to run under the patchright engine, whose classes the patches do not cover,
and turns telemetry off, so a stopped submit is not reported as a crash. The proof of each abort
is the run's `aborted` count, which names the stopped RPC, and the balance, which read the same
before and after.

**HAR cross-check.** Two runs were recorded with `record_har_path` and
`record_har_content="embed"` (with `omit`, the HAR drops request bodies too, so a body-only RPC
id cannot be keyed): the browser credits read (`GFLOW_CLI_WIRE_READS=0 gflow credits user`) and
`character list`, which also reads through `page.request`. `har-check` asserts that every key
and the non-static total match between the HAR and the listener. A HAR does not contain
`APIRequestContext` calls, so the `gflow:apireq` count is checked against Playwright's own api
log (`DEBUG=pw:api`, filtered in memory to its request lines, since it also prints headers).

## Results

### HAR check

**`credits user` (browser): match.** Every key and the total agree.

| RPC | HAR | listener |
|---|---|---|
| `NfrxTb` | 5 | 5 |
| `KV2T2d`, `QLXvEd`, `Yizz8d`, `cPZSdc`, `nzlxg`, `o30O0e` | 2 each | 2 each |
| `RaYiHf`, `UpteDb`, `WuwhI`, `xI9TVb` | 1 each | 1 each |
| all non-static requests | 35 | 35 |

**`character list`: every RPC key matches; one logging key does not.** All 32 `batchexecute`
frames and every other key agree, except `POST play.google.com/log` (Google's client logging
endpoint): the HAR lists 3, the listener 5, so the totals are 49 and 51. The difference repeated
in three runs. It is not explained by requests still open at close, by failed requests (the HAR
lists both) or by service-worker requests (none). The `gflow:apireq` count, one
`projectInitialData` GET through `page.request`, equals Playwright's api log (1 = 1), and the
HAR has no entry for it.

### Reads per command

`page` counts only `batchexecute` frames, per frame as sent. The other page requests
(navigation, reCAPTCHA, logging, the account widget) come to 12–33 per command, and static
resources to 48–81. Read commands repeated warm, and the `page` set did not change between runs.
The browser rows were re-measured with per-frame counting (`credits user` browser,
`character list`, `data media --check`, `video t2v`, `video r2v`): no POST carried the same RPC
twice, and only the r2v count moved, 51 to 50 (`UpteDb` 9 to 8), which is run-to-run variation.

| Command | Path | `gflow:httpx` (cold → warm) | `gflow:apireq` | `page` `batchexecute` |
|---|---|---|---|---|
| `credits user` | direct | shell GET + `nzlxg` → `nzlxg` | — | — |
| MCP `gflow_get_credits` | direct | shell GET + `nzlxg` → `nzlxg` | — | — |
| `credits user`, `WIRE_READS=0` | browser | — | — | 21–22: `nzlxg`×2, `NfrxTb`×5, 9 others |
| `models` (snapshot fresh) | snapshot | 0 | — | — |
| `models --refresh` | direct | shell GET + `HTrJv` → `HTrJv` | — | — |
| `project list`, `project show` | local catalog | 0 | — | — |
| `doctor` | direct | shell GET + `nzlxg` + `HTrJv`, both runs | — | — |
| `character list --project` | browser | — | `projectInitialData` ×1 | 32: project page load |
| `data media ID --check` | browser | — | — | 32: project page load, `as29s`×1 |
| `image t2i` | direct + mint page | shell GET + `ogiZ0b` (submit) | image download ×1 | 32: project page load |
| `video i2v` (local frame) | direct + mint page | shell GET ×3, `nzlxg`, `maseQ` (upload), `eb1hJf` (stopped) | — | 32: project page load |
| `video t2v --model veo-lite` | composer | — | — | 39: `nzlxg`×6, `RaYiHf`×3, `WuwhI`×2, `YhhmEf` (aborted) |
| `video t2v ... --max-credits 100` | composer | — | — | 39: identical to the uncapped run |
| `video r2v --ref` (one file) | composer | — | — | 50–51: `UpteDb`×8–9, `nzlxg`×6, `as29s`×2, `maseQ`, `MZZa6b` (aborted) |

A "project page load" is the same 32-frame set in every browser command: `HTrJv` (1),
`nzlxg`×2, `NfrxTb`×6, `KV2T2d`, `QLXvEd`, `RaYiHf`, `Yizz8d`, `cPZSdc` and `o30O0e` ×2 each
(12), and eleven RPCs once each: `LPzVkd`, `UpteDb`, `WuwhI`, `Zzl0ze`, `mrlkwd`, `ngNC2`,
`qJcgMc`, `tRARke`, `ve2Lsc`, `xI9TVb` and `yBhWQ` (1 + 2 + 6 + 12 + 11 = 32). In
`data media --check`, `as29s` takes the place of `mrlkwd`. On this account `video t2v` with `--model veo-lite` went through Flow's composer,
not the direct route. The composer counts include up to 60 s of the page's own activity after the
aborted submit, before gflow gave up waiting for a reply. On the composer runs the guard also
aborted one `WuwhI` request, because its body carried the prompt.

### Duplicates

Within one command:

- **The shell GET in a direct write.** `video i2v` fetched `flow.google.com/` three times: once for
  the balance pre-flight, once before the upload and once before the submit. The repeat is
  deliberate. `direct_http._session._shell` drops the cached `at` before each write, because the
  write sends the live browser's cookies and the cached token may come from the on-disk ones.
  Each repeat is one GET, a few seconds apart.
- **Flow's page re-reads the balance.** It sends `nzlxg` twice per page load, and six times in a
  composer run. `NfrxTb` goes 5–6 times per load and `UpteDb` 8–9 times in an r2v run. gflow does
  not send these reads and cannot cache them. Only avoiding the page load removes them.

Across commands in one session:

- **`nzlxg`** is read by `credits user`, `doctor`, the direct-route balance pre-flight
  (`refuse_empty_balance`) and every Flow page load.
- **`HTrJv`** is read by `models --refresh`, `doctor` and every page load. Plain `models` serves
  the 24 h snapshot and reads nothing.
- **The shell GET** is reused by reads in a long-lived process: the warm `credits user`, the warm
  MCP `gflow_get_credits` and the warm `models --refresh` skipped it. `doctor` refetches it on
  purpose, because its health check is an explicit question. Direct writes refetch it as
  described above.

### Reads that feed a billed decision

| Decision | Read | Measured source | Tolerable staleness |
|---|---|---|---|
| `--max-credits` cap, composer | Flow's credit quote | the settings pane's text, read in the page just before submit: the capped and uncapped t2v runs sent the same RPCs, so no extra RPC is sent | none: the quote depends on the model, duration and count selected at that moment |
| `--max-credits` cap, labs `video extend` | `unit_cost` from the `projectInitialData` capability listing | cached per client session and project, then passed to `enforce_credit_cap` for route `labs video extend` | one client session; the listing can remain stale until the session ends |
| Insufficient-credits refusal, labs `video extend` | `balance` from the same `projectInitialData` capability listing | the session-cached listing; the run is refused before any submit when `balance` is below the whole chain's cost (`cli_video.py`, the extend pre-flight) | one client session, as for the cap above; a stale balance only leaves the decision to Flow, which refuses on its own |
| Insufficient-credits refusal, composer | Flow's warning in place of the submit control | the page's DOM, live | none |
| Insufficient-credits refusal, direct route (`refuse_empty_balance`) | `nzlxg` balance | direct read, fresh in every run; while the profile's 300 s signed-out mark or a throttle window is set, the read raises in `_gate` (`flow_wire.py:221`) and the check is skipped, not re-read (`direct_http/_transport.py:70`), so it fails open to Flow | none for a zero; a stale positive balance or a skipped check only leaves the decision to Flow, which refuses on its own |
| `credits user` | `nzlxg` balance | direct or page read | none: an explicit question |

No read in this list may come from a cache, except the labs `video extend` capability listing
described above; its `unit_cost` and `balance` inherit the listing's one-session staleness.

## Decision

**Keep the existing per-read caches and align their rules. Do not build one cache port.**

Rationale:

1. **gflow sends few reads.** A command sends 0–3 RPCs itself, plus at most one shell GET per
   step. The values worth caching are cached already: the shell tokens per process, the model
   catalog for 24 h on disk, and the extend listing per client session.
2. **The volume is Flow's page.** Each browser command carries 21–51 `batchexecute` frames that
   Flow's own page sends. A gflow cache cannot remove any of them; moving a command from the
   page to a direct read can (#1229).
3. **The repeated reads are account state.** The balance, listings and media status repeat
   across commands, and they are exactly the values that must not be served stale: the balance
   feeds a billed decision, and a listing or a status check is an explicit question.
4. **A port would have one or two callers.** A cache keyed by profile, host, RPC id and request
   hash, with write invalidation, would be an abstraction over a catalog snapshot and a token
   cache that already exist (the D14 rule against speculative abstraction).

The aligned rules, written down once, here:

| Read | Cache | Lifetime | Dropped when |
|---|---|---|---|
| Shell tokens (`at`, `f.sid`, `bl`) | in process, per profile | the process | each direct write's shell fetch (`direct_http/_session.py:68`, through `session_recovered`), a renewal Flow authenticated (`services/credits.py:123`), `doctor`'s health check (`flow_wire.py:551`), any rejected reply (`forget_tokens`), an unparseable credits reply |
| Signed-out mark | in process, per profile | 300 s (`_SIGNED_OUT_TTL_S`) | a later accepted read; each direct write's shell fetch, a renewal Flow authenticated and `doctor`'s health check (all through `session_recovered`, `flow_wire.py:520`) |
| Model catalog (`HTrJv`) | on disk, per profile | 24 h (`SNAPSHOT_TTL`) | a successful refresh replaces the snapshot; `--refresh` bypasses it for the live read, but a failed read falls back to an existing fresh snapshot |
| Extend capability listing (`projectInitialData`), including labs `video extend` `unit_cost` | per client session, per project; serves the labs arm only, because the read is retired on `flow.google.com` ([`FLOW_WIRE_RPCS.md` § #1802](../../FLOW_WIRE_RPCS.md#callers-of-the-retired-labs-flowprojectinitialdata-read-1802)) | the session | the session ends |
| Balance (`nzlxg`), quotes, listings, media status | none | — | — |

Rule of thumb: tokens live in the process; catalogs that change with Flow's releases live on
disk for 24 h; account state is never cached. Writes are never cached.

**For Task 7 (title sync, `UpteDb`).** Direct paged reads will be planned; the task remains
unchecked. Today, `gflow data sync --names` calls `fetch_project_listing`, which reads
`projectInitialData`. A second caller of the listing is the point at which a listing cache can
be reconsidered.

**When to revisit.** Revisit when a long-lived process (`gflow mcp run`, `gflow serve`) is shown
to repeat a direct read many times in one session, or when a read that is not account state gains
a third caller. A cache port, if it ever comes, gets its own plan.

**A candidate outside this decision.** A direct write could reuse the shell tokens it fetched
moments earlier, as long as the cookies are the same live-browser set. That would save up to two
shell GETs per direct video, and is left to a separate issue.

## Not measured

- **Reads after a video submit** (status polling, the download): every video submit was aborted.
  For `image t2i` they were measured: one download through `page.request`.
- **The direct `video t2v` route.** On this account, at these settings, t2v went through the
  composer. Its pre-flight is the same `nzlxg` read measured for `video i2v`.
- **The signed-out fallback for the wire read.** `GFLOW_CLI_WIRE_READS=0` measured the browser
  path, but the 300 s mark was not exercised.
- **Other commands and their MCP twins:** `video extend`, `edit` and `upscale`, `movie run`,
  `scene`, `instructions`, `data sync`, `media trash`, and every MCP tool except
  `gflow_get_credits`.
- **Other environments:** a second account, accounts served `labs.google`, macOS (where wire reads
  are off by default), and the agent-only composer.
