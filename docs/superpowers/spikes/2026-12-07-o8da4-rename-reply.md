# Spike: the lost o8DA4 rename reply (#1867)

**Date:** 2026-12-07 · **Host:** Flow served `flow.google.com/unavailable` to the account used
· **Base:** `develop` 1e93677b · **Cost:** $0; no project was created and nothing was submitted.
· **Script:** [`scripts/dev/spike_rename_o8da4.py`](../../../scripts/dev/spike_rename_o8da4.py)

## Question

A project rename on flow.google.com sometimes ends with exit 7, `no readable o8DA4 reply ...
within 120s`, and reports zero unreadable reply bodies (#1867). Does the `o8DA4` request leave
the page on those runs, what does Flow answer, and does gflow's listener miss a reply that
arrived?

## Status: not settled

The live runs did not happen. The only account available to the spike was served Flow's
`/unavailable` screen (exit 39, `FlowAccessUnavailableError`) on project creation, both from the
spike script and from `gflow project create`, while `gflow auth status` verified its Google
session. The failing runs in #1867 come from the nightly canary account, which this spike did not
use. What follows is what the code proves, and the diagnostic added so the next failure answers
the question by itself.

## What the code rules out

The reply is awaited by `rpc_reply` in `src/gflow_cli/api/transports/_mc_common.py`.

| Hypothesis | Verdict | Why |
|---|---|---|
| The listener is attached after the request leaves | Ruled out | `page.on("response", ...)` is registered before `action()` (the fill and Enter) runs |
| The `o8DA4` frame is not at the index gflow parses | Ruled out | `parse_frames` decodes every `wrb.fr` row of every line and matches by rpc id, not by position, so a batched or second-position `o8DA4` frame is read |
| Another handler consumes the body | Not supported | each Playwright listener gets its own `response.text()`; a body that cannot be read is counted, and the failing runs counted zero |
| Flow refuses with an error frame | Ruled out for the reported runs | an `o8DA4` error envelope with a status raises `WireFormatError` at once, not a timeout |

## What remains

Three cases still produce exactly the reported message:

1. **The request never left the page.** The rename types the title into the header input and
   presses Enter. If the press does not commit (focus taken by a dialog, or the input not yet
   bound when the title is typed), no `o8DA4` is sent and the read-back finds the old title.
2. **The request was sent and never answered** within 120 s.
3. **Flow answered with a frame gflow does not read**: an `o8DA4` row whose payload is null and
   that carries no status slot is neither a reply (`parse_frames` skips null payloads) nor a
   refusal (`rpc_errors` needs a status).

## Diagnostic added

The timeout detail now says whether a request naming `o8DA4` left the page (in its URL
`rpcids` or any `f.req` frame, first or batched later) and counts the responses to such
requests:

    no readable o8DA4 reply from flow.google.com within 120s on <page> (host=migrated;
    o8DA4 request sent: yes, 1 answered; 0 batchexecute bodies unreadable)

| On a failing run | Case |
|---|---|
| `sent: no` | 1: the page never sent the rename |
| `sent: yes, 0 answered` | 2: no answer arrived |
| `sent: yes, 1 answered` | 3: Flow answered in a shape gflow does not read |

The same fields appear for every RPC read through `rpc_reply` (project create and read, the
credit balance, and character edits). The detail rides on the exit 7 error after a rename's read-back fails, so the next
failure on the nightly canary states which case occurred.

## Reproducing

    uv run python scripts/dev/spike_rename_o8da4.py --profile <name> --runs 8

Each run creates one empty project, then renames it from a fresh browser while recording every
`batchexecute` request and response, failed requests, and the title input's value over time,
including its value at the moment Enter is pressed. Output goes to the gitignored
`scripts/dev/_spike_out/`. The account must be one Flow serves its app to.
