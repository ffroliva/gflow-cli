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
| `page` | a `request` listener on every browser context gflow opens | what Flow's page sends, plus navigations gflow starts |

A `page.route` handler or page listener does not see `APIRequestContext` traffic, so that
traffic is counted at the sender. A `batchexecute` POST counts once per RPC frame
(`batchexecute:<rpcid>`). Other requests are keyed `<METHOD> <host><path>` with ids folded.
Static page resources (scripts, styles, images, fonts, media) are totalled, not keyed.

**Cold and warm.** Each CLI command is its own process, so "cold" is the first run in a fresh
process. "Warm" is a second run in the same process: only per-process state carries over (the
shell tokens, the signed-out mark). Each browser command opens a new browser, so warm and
cold are the same for it.

**Video at 0 credits.** With `--abort-submits`, a guard runs on two layers:

- On `httpx` it stops any submit RPC (`YhhmEf`, `eb1hJf`, `MZZa6b`, `nprQif`, `fZytfe`, `jIps6`,
  `ogiZ0b`, `p0UkFb`) before the send. It also stops any request that carries a marker token
  placed in the prompt. It raises a `BaseException`, which the gateway passes through as it does
  a cancel, so the command ends at the submit. No indeterminate send is recorded and no fallback
  runs.
- In the browser it aborts any `batchexecute` that names a submit RPC in the URL or the body, or
  whose RPC cannot be read, or that carries the marker. The browser guard is re-registered on top
  of every route gflow installs, so a production handler that calls `continue_()` cannot pass a
  submit underneath it.

The proof of each abort is the guard's capture of the submit RPC, and the balance, which read
the same before and after.

**HAR cross-check.** The browser credits read (`GFLOW_CLI_WIRE_READS=0 gflow credits user`)
ran once with `record_har_path`. The HAR's non-static requests were then compared with the
listener's, per RPC id.

## Results

### HAR check: match

| RPC | HAR | listener |
|---|---|---|
| `NfrxTb` | 5 | 5 |
| `KV2T2d`, `QLXvEd`, `Yizz8d`, `cPZSdc`, `nzlxg`, `o30O0e` | 2 each | 2 each |
| `RaYiHf`, `UpteDb`, `WuwhI`, `xI9TVb` | 1 each | 1 each |
| all non-static requests | 34 | 34 |

### Reads per command

`page` counts only `batchexecute` frames. The other page requests (navigation, reCAPTCHA,
logging, the account widget) come to 12–33 per command, and static resources to 49–81. Read
commands repeated warm, and the `page` set did not change between runs.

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
| `video r2v --ref` (one file) | composer | — | — | 51: `UpteDb`×9, `nzlxg`×6, `as29s`×2, `maseQ`, `MZZa6b` (aborted) |

A "project page load" is the same 32-frame set in every browser command: `HTrJv`, `nzlxg`×2,
`NfrxTb`×6, `KV2T2d`, `QLXvEd`, `RaYiHf`, `Yizz8d`, `cPZSdc` and `o30O0e` ×2 each, and ten other
RPCs once each. On this account `video t2v` with `--model veo-lite` went through Flow's composer,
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
  composer run. `NfrxTb` goes 5–6 times per load and `UpteDb` 9 times in an r2v run. gflow does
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
| `--max-credits` cap | Flow's credit quote | the settings pane's text, read in the page just before submit: the capped and uncapped t2v runs sent the same RPCs, so no extra RPC is sent | none: the quote depends on the model, duration and count selected at that moment |
| Insufficient-credits refusal, composer | Flow's warning in place of the submit control | the page's DOM, live | none |
| Insufficient-credits refusal, direct route (`refuse_empty_balance`) | `nzlxg` balance | direct read, fresh in every run | none for a zero; a stale positive balance only leaves the decision to Flow, which refuses on its own |
| `credits user` | `nzlxg` balance | direct or page read | none: an explicit question |

No read in this list may come from a cache.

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
| Shell tokens (`at`, `f.sid`, `bl`) | in process, per profile | the process | before each direct write (`_shell`), on any rejected reply (`forget_tokens`), on an unparseable credits reply |
| Signed-out mark | in process, per profile | 300 s (`_SIGNED_OUT_TTL_S`) | a later accepted read; `doctor` asks again |
| Model catalog (`HTrJv`) | on disk, per profile | 24 h (`SNAPSHOT_TTL`) | `--refresh` |
| Extend capability listing (`projectInitialData`) | per client session, per project | the session | the session ends |
| Balance (`nzlxg`), quotes, listings, media status | none | — | — |

Rule of thumb: tokens live in the process; catalogs that change with Flow's releases live on
disk for 24 h; account state is never cached. Writes are never cached.

**For Task 7 (title sync, `UpteDb`).** No cache. `gflow data sync --names` is an explicit refresh
and reads fresh every time. It pages directly, reusing the process's shell tokens like any other
read, and never runs on a generation's critical path. A second caller of the listing is the
point at which a listing cache can be reconsidered.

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
