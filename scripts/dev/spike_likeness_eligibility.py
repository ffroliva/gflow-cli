"""Spike: why does Flow's "Create my avatar -> Get started" show "Something went wrong"?

Question. On 2026-11-23 the flow.google.com project page shows a "Create my avatar" card. Its
modal's "Get started" fails with "Something went wrong. Please try again." Is the account
ineligible (region, age, tier), or does the registration step itself fail?

Method. No browser. The direct-HTTP wire (``gflow_cli.api.flow_wire``) posts three READ-ONLY
``FlowLikenessService`` batchexecute RPCs with the profile's own cookies. The ids come from the
Flow frontend bundle captured on 2026-09-29
(``_spike_out/rpc_churn/boq_labs-ai-sandbox-frontend_20260929.10_p1.js``):

    ve2Lsc  CheckUserLikenessEligibility
    lv2lXd  GetLikenessRegistrationStatus
    T3Zezf  GetLikenessRegistrationUrl   (what "Get started" most likely calls)

The allow-list is widened for this process only; production code is untouched. The request
payload is ``[]`` (the shape is unknown; an empty request is the first thing to try).

Cost. Free: no generation, no upload, no write. DeleteUserLikeness (KaLHHf) is never called.

Pre-registered readings (written before the first run):

    ve2Lsc returns an ineligibility reason (e.g. REGION)   -> account-level gate; no project or
                                                              character change can fix it
    ve2Lsc eligible, T3Zezf returns an error               -> eligibility passes; the
                                                              registration step fails (report
                                                              the code; may be rollout-side)
    ve2Lsc eligible, T3Zezf returns a URL                  -> the backend works; the modal's
                                                              failure is client-side (camera,
                                                              popup, browser) -> rung 3 (HAR)
    every RPC errors with the same code on both accounts   -> request shape is wrong (payload),
                                                              NOT evidence about the feature
    0 frames / unparseable                                 -> unmeasured; settle at rung 3

usage: python spike_likeness_eligibility.py <profile_name> [<profile_name> ...]
Output: scripts/dev/_spike_out/likeness_eligibility_<profile>_<ts>.json (gitignored).
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

import _spike_common  # noqa: F401  (puts this worktree's src/ on sys.path)

from gflow_cli.api import flow_wire
from gflow_cli.api.transports.batchexecute import parse_frames, rpc_errors
from gflow_cli.auth import profile_dir as profile_dir_for

RPCS = {
    "ve2Lsc": "CheckUserLikenessEligibility",
    "lv2lXd": "GetLikenessRegistrationStatus",
    "T3Zezf": "GetLikenessRegistrationUrl",
}
OUT = Path(__file__).resolve().parent / "_spike_out"


async def probe(profile: str) -> dict:
    pdir = profile_dir_for(profile)
    flow_wire._ALLOWED_RPCIDS = frozenset(flow_wire._ALLOWED_RPCIDS | set(RPCS))
    result: dict = {"profile": profile, "rpcs": {}}
    for rpcid, name in RPCS.items():
        entry: dict = {"method": name}
        try:
            response, elapsed = await flow_wire._execute_direct_rpc(pdir, rpcid, [])
            entry["http"] = response.status_code
            entry["ms"] = round(elapsed * 1000)
            entry["frames"] = [p for r, p in parse_frames(response.text) if r == rpcid]
            entry["errors"] = [vars(e) for e in rpc_errors(response.text)]
            entry["raw_head"] = response.text[:1500]
        except Exception as e:  # noqa: BLE001 - a spike records every outcome
            entry["exception"] = f"{type(e).__name__}: {e}"
        result["rpcs"][rpcid] = entry
        flow_wire.reset_state()  # one RPC's failure must not gate the next
    return result


async def main(profiles: list[str]) -> None:
    OUT.mkdir(exist_ok=True)
    for profile in profiles:
        result = await probe(profile)
        path = OUT / f"likeness_eligibility_{profile}_{time.strftime('%Y%m%d_%H%M%S')}.json"
        path.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
        print(f"== {profile} -> {path.name}")
        for rpcid, e in result["rpcs"].items():
            summary = e.get("exception") or f"http={e['http']} frames={e['frames']} errors={e['errors']}"
            print(f"  {rpcid} {e['method']}: {str(summary)[:400]}")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:] or ["ffroliva"]))
