# Spike: "Create my avatar → Get started" fails with "Something went wrong" (2026-11-23)

## Question

The flow.google.com project page now shows a **Create my avatar** card next to the
characters. Its modal ("Your face, your voice, your story", experimental) offers **Get
started**, which fails with *Something went wrong. Please try again.* Is the account
ineligible, or does the registration step itself fail? Does an existing character in the
project matter?

## Method

`scripts/dev/spike_likeness_eligibility.py`. No browser: the direct-HTTP wire
(`gflow_cli.api.flow_wire`) posts three read-only `FlowLikenessService` RPCs with the
profile's own cookies, the allow-list widened for the spike process only. The RPC ids come
from the frontend bundle captured 2026-09-29
(`_spike_out/rpc_churn/boq_labs-ai-sandbox-frontend_20260929.10_p1.js`), where each id is
declared next to its service path:

| rpcid | Service method |
|---|---|
| `ve2Lsc` | `FlowLikenessService.CheckUserLikenessEligibility` |
| `lv2lXd` | `FlowLikenessService.GetLikenessRegistrationStatus` |
| `T3Zezf` | `FlowLikenessService.GetLikenessRegistrationUrl` |
| `KaLHHf` | `FlowLikenessService.DeleteUserLikeness` (never called) |

The same bundle declares `PUBLIC_ERROR_USER_REGION_DISALLOWED: 45`. Readings were
pre-registered in the script's docstring before the first run. Cost: free.

## Observed

One account on flow.google.com, a session freshly verified by `gflow auth login`:

| rpcid | HTTP | Reply |
|---|---|---|
| `ve2Lsc` | 200 | frame `[null, ["REGION"]]` |
| `lv2lXd` | 200 | no frame; error code `5` (NOT_FOUND), reason `PUBLIC_ERROR_UNSPECIFIED` |
| `T3Zezf` | 200 | no frame; error code `3` (INVALID_ARGUMENT), no reason |

The first two runs of the same script stopped at `signed_out_shell` before any RPC was
sent: the profile's Flow session had lapsed. After a fresh sign-in the RPCs answered.

## Reading

- **`ve2Lsc` answers `["REGION"]`: the account is ineligible for an avatar because of its
  region.** This matches the [RPC map spike](2026-11-10-rpc-map-ui-actions.md), where the same
  reply arrived on project load. The avatar card is shown regardless, so the UI offers a
  feature the backend refuses for this account.
- Eligibility is account-level (the request carries no project), so the project and the
  characters in it play no part.
- `lv2lXd` NOT_FOUND: no likeness is registered for the account.
- `T3Zezf` INVALID_ARGUMENT was sent with an empty request (`[]`); its real request shape is
  unknown. That reply is evidence about the request, not about the feature.

## Not measured

- The modal's own traffic. Whether **Get started** calls `T3Zezf`, or reads `ve2Lsc` and
  shows the generic error, was not captured. A HAR of the click
  (`scripts/dev/har-spike/`) settles it.
- A second account, or an account in a supported region. Which regions are eligible is not
  known from the wire.
- `T3Zezf`'s request shape.
