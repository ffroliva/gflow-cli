"""Read one result file of the flow-tab-direct spike extension and fetch its image.

Usage: uv run python scripts/dev/spike_flow_tab_direct_parse.py ~/Downloads/gflow-spike/<file>.json

Prints the page-side measurements (never the reply's signed URLs), decodes the ogiZ0b reply
with gflow's own parser and saves the image under scripts/dev/_spike_out/.
"""

from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

from gflow_cli.api.transports.batchexecute import image_records, parse_frames, rpc_errors

OUT = Path(__file__).parent / "_spike_out"


def main(path: str) -> int:
    rec = json.loads(Path(path).expanduser().read_text())
    page = rec.get("page") or {}
    reply = page.pop("reply", None)
    summary = {k: v for k, v in rec.items() if k != "page"}
    print(json.dumps({**summary, "page": page}, indent=1))
    if not reply:
        return 0
    print("errors:", rpc_errors(reply))
    frames = [(rpcid, p) for rpcid, p in parse_frames(reply) if rpcid == "ogiZ0b"]
    records = [r for rpcid, p in frames for r in image_records(rpcid, p)]
    print("images:", len(records))
    OUT.mkdir(mode=0o700, exist_ok=True)
    for r in records:
        dest = OUT / f"flow-tab-direct-{r.media_id}.jpg"
        with urllib.request.urlopen(r.image_url, timeout=60) as resp:  # noqa: S310 - Flow CDN URL
            dest.write_bytes(resp.read())
        print(f"saved {dest} dims={r.dimensions} seed={r.seed}")
    return 0 if records else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
