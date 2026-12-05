# Spike: direct project creation on a second account (#1798)

**Date:** 2026-12-05 · **Account:** a Flow account other than the one in the
[direct project lifecycle spike](2026-12-05-direct-project-lifecycle-and-changelog-feed.md)
(Flow served `flow.google.com`) · **Base:** `develop` d53f3b29
· **Cost:** $0. Thirteen projects were created (twelve direct, one through Flow's page) and all
thirteen were deleted; no generation was submitted.
· **Script:** [`scripts/dev/spike_direct_create_second_account_1798.py`](../../../scripts/dev/spike_direct_create_second_account_1798.py),
which reuses the request helper of
[`scripts/dev/spike_direct_writes_1227.py`](../../../scripts/dev/spike_direct_writes_1227.py)
· **Plan:** [wire platform phase 2](../plans/2026-12-05-wire-platform-phase-2/PLAN.md), Task 5

## Questions

1. Does a direct `jHPbke` (no browser) create a titled project on a second account, and how
   long does it take?
2. Does the reply echo the title, and does the `ngNC2` readback keep it exactly, including a
   non-ASCII title and a ZWJ emoji title?
3. Where does a direct create stop once the `__Secure-1PSIDTS` window has closed: before the
   request (a signed-out shell) or at the request (HTTP 401)?
4. Which request headers does Flow's page send on its own `jHPbke` that the direct request does
   not, and does Flow enforce any of them?

**Pre-registered reading:** a create counts only with HTTP 200, a reply frame carrying an id, the
title read back through `ngNC2` and the id present in the `UpteDb` listing. An error frame, a
non-200, HTTP 429 or an unusual-activity reason inside the window stops the run and sends #1798
back to `/gflow:predict`. A header only the page sends counts as enforced only if a direct
create is refused.

## Method

- **Direct creates.** Each create opens a new `httpx` client with the profile's saved cookies,
  clears the cached shell tokens, GETs the shell for `at`, `f.sid` and `bl` (timed), and POSTs
  `jHPbke` with the frame the app sends, `["projects/*", [null, [title]], [null, 22]]` (timed).
  It then reads the project back through `ngNC2`, confirms it in the `UpteDb` listing (the
  positive control for the absence check after the delete), deletes it with `QI2zvc` and reads
  both again. Calls are sequential, three seconds apart. Each id is written to a local file as
  soon as the reply arrives, and deletion is by id.
- **Page create.** `FlowApiClient.create_project` with the host pinned to `flow.google.com`, so
  no labs `createProject` request is sent. A context-level request listener records the header
  and query-parameter names of the page's `jHPbke`. The project is deleted directly after the
  browser has exited.
- **Window clock.** The age of `__Secure-1PSIDTS` is read from the profile's cookie store
  metadata (`last_update_utc`), never its value. Waiting reads only that local timestamp; no
  request and no browser visit is made during the wait.
- Nothing printed or stored holds a cookie, token or header value; ids are kept to 8 characters
  in the output.

## Results

### 1. Direct creates

Twelve creates, started 0.4 minutes after the page visit and finished at a `__Secure-1PSIDTS`
age of 6.1 minutes:

| Measure | Result |
|---|---|
| Created (HTTP 200, frame with id) | 12 of 12, no error frame, no 429 |
| Read back through `ngNC2`, title exact | 12 of 12 |
| In the `UpteDb` listing before the delete | 12 of 12 |
| Deleted by `QI2zvc` (HTTP 200) | 12 of 12 |
| Gone after the delete | 12 of 12: `ngNC2` answers HTTP 200 with error code 5, and the id is absent from `UpteDb` |

| Time per create | Median | Max | Min |
|---|---|---|---|
| Shell GET | 0.139 s | 0.179 s | 0.078 s |
| `jHPbke` POST | 0.176 s | 0.190 s | 0.164 s |
| Shell GET + POST | 0.316 s | 0.369 s | 0.252 s |

These are network times only: they exclude process start, the cookie-store read and the gaps
between calls. The page create took 3.6 s for `create_project` alone, in one sample, after the
browser had started (browser launch excluded).

### 2. Title echo and readback

The `jHPbke` reply is `[project_id, [title]]`, and its title equals the requested one on all
twelve. The `ngNC2` title is byte-for-byte equal on all twelve, including:

- nine ASCII titles;
- a Latin-1 and CJK title (`São Paulo café ñ 日本語 Ünïcødé`);
- a title holding ZWJ emoji sequences (`👩‍💻`, `👨‍👩‍👧‍👦`);
- a Persian title holding U+200C.

### 3. After the `__Secure-1PSIDTS` window

One create attempt at a `__Secure-1PSIDTS` age of 152.5 minutes, with no browser visit since the
page create (the cookie's `last_update_utc` rose steadily across 20 local reads and never reset):

- The shell GET answered HTTP 200 without `SNlM0e`: a **signed-out shell**. The attempt stopped
  there, so no `jHPbke` was sent and nothing was created.
- This matches the `signed_out_shell` outcome #1222 measured for the direct reads. With a fresh
  shell GET, as a standalone `project create` makes, the create failed before the request, so
  the refusal left no project in doubt.
- Not tested here: a `jHPbke` sent with an `at` held from inside the window. #1222 measured
  HTTP 401 for that case on reads, and Task 6 keeps HTTP 401 as its own definite-refusal arm.
- The run brackets the window only loosely: accepted at up to 6.1 minutes, refused at 152.5. No
  request was made in between, so the edge itself is not measured here.

### 4. Request header names

Query parameters are the same on both: `_reqid`, `bl`, `f.sid`, `hl`, `rpcids`, `rt`,
`source-path`.

| Header | Page | Direct |
|---|---|---|
| `accept`, `accept-encoding`, `accept-language`, `content-length`, `content-type`, `cookie`, `origin`, `referer`, `sec-fetch-dest`, `sec-fetch-mode`, `sec-fetch-site`, `user-agent`, `x-same-domain` | yes | yes |
| `:authority`, `:method`, `:path`, `:scheme` (HTTP/2) | yes | no: HTTP/1.1 sends `host` and the request line |
| `host`, `connection` (HTTP/1.1) | no | yes |
| `priority` | yes | no |
| `sec-ch-ua` and ten `sec-ch-ua-*` client hints (`arch`, `bitness`, `form-factors`, `full-version`, `full-version-list`, `mobile`, `model`, `platform`, `platform-version`, `wow64`) | yes | no |
| `x-browser-channel`, `x-browser-copyright`, `x-browser-validation`, `x-browser-year` | yes | no |
| `x-goog-ext-353267353-jspb` | yes | no |
| `x-sec-ch-ua-not-a-border` | yes | no |

The direct set equals what `flow_wire.build_rpc_request` sends through `httpx`, which is the
request Task 6 would ship.

None of the page-only headers is enforced on this account today: twelve of twelve direct
creates without them were accepted, as were the direct creates of the
[earlier spike](2026-12-05-direct-project-lifecycle-and-changelog-feed.md) on another account.
This holds for the build Flow served on 2026-12-05. Flow may start requiring one of them, and a
refusal would then appear as an error frame or a non-200 on `jHPbke`.

## Verdict

**Proceed to Task 6.** Inside the window, twelve of twelve direct creates were accepted on a
second account. Every title, including non-ASCII, ZWJ and ZWNJ titles, was echoed and read back
exactly. The median network time was 0.32 s, against 3.6 s for one page create with an
already-running browser. There was no refusal,
no 429 and no unusual-activity reason. No header the page sends and the direct request omits is
enforced today. After the window, the direct create stops at the signed-out shell before
anything is sent, which is the known session limit and a pre-send failure that the reshaped
slice already routes to the browser.

Limits of the evidence: two accounts and one build. The creates ran at a cookie age of 0.4 to
6.1 minutes, so behaviour late in the window is not measured. Flow could start requiring a page-only header, which would show as a refusal on
`jHPbke` and fall to the browser path.
