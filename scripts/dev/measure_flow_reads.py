"""Count the requests one gflow command sends to Flow, by RPC id and route (#1801).

Each command runs in a fresh child process, so module caches (shell tokens, the signed-out
window) start empty, as they do for a user. The child wraps two seams and runs the CLI:

* ``httpx.AsyncClient.send``: every direct request gflow makes (the wire reads, the direct
  HTTP generation route). Route ``direct``.
* ``BrowserType.launch_persistent_context``: a ``request`` listener on every browser context
  gflow opens. Route ``browser``; this includes the requests Flow's own page code sends,
  which a gflow cache cannot remove, so the two routes are reported apart.

Only Flow endpoints are counted (batchexecute, aisandbox-pa, the tRPC API, a page load);
static assets are not. Nothing here blocks or alters a request.

Usage (spends daily image quota for ``image t2i``, never Veo credits)::

    uv run python scripts/dev/measure_flow_reads.py --profile NAME [--skip-image]
    uv run python scripts/dev/measure_flow_reads.py --profile NAME --only "credits user"
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

_COUNTS_ENV = "GFLOW_MEASURE_READS_OUT"
_FLOW_HOSTS = ("flow.google.com", "labs.google", "aisandbox-pa.googleapis.com")

# One typical run of each read-heavy command (#1801). {p} is the profile name.
COMMANDS: tuple[str, ...] = (
    "credits user --profile {p} --json",
    "models list --profile {p} --json",
    "models list --profile {p} --refresh --json",
    "project list --profile {p} --json",
    "data sync --names --profile {p} --json",
    "doctor --json",
    "image t2i 'a red apple on a white table' --model nano2 --count 1 --profile {p} --json",
)


def classify(url: str, body: str | None = None, resource_type: str | None = None) -> str | None:
    """A stable key for one Flow request, or None when it is not a Flow endpoint."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if not any(host == h or host.endswith("." + h) for h in _FLOW_HOSTS):
        return None
    if parts.path.endswith("/batchexecute"):
        rpcids = parse_qs(parts.query).get("rpcids", [""])[0]
        if not rpcids and body:  # some RPCs name themselves only in f.req (#639)
            freq = parse_qs(body).get("f.req", [""])[0]
            try:
                rpcids = ",".join(call[0] for call in json.loads(freq)[0])
            except (ValueError, IndexError, TypeError):
                rpcids = "?"
        return f"batchexecute:{rpcids or '?'}"
    if host.startswith("aisandbox-pa"):
        return f"aisandbox:{parts.path}"
    if "/api/trpc/" in parts.path:
        return f"trpc:{parts.path.split('/api/trpc/', 1)[1]}"
    if resource_type == "document" or (resource_type is None and body is None):
        return f"page:{host}{parts.path}"
    return None


def _install(counts: Counter[str]) -> None:
    """Wrap the two seams every gflow request to Flow passes through."""
    import httpx
    from playwright.async_api import BrowserType

    send = httpx.AsyncClient.send

    async def counted_send(self: httpx.AsyncClient, request: httpx.Request, **kw: Any) -> Any:
        method_body = (
            None if request.method == "GET" else request.content.decode("utf-8", "replace")
        )
        if key := classify(str(request.url), method_body, None if method_body else "document"):
            counts[f"direct {key}"] += 1
        return await send(self, request, **kw)

    launch = BrowserType.launch_persistent_context

    async def counted_launch(self: BrowserType, *args: Any, **kw: Any) -> Any:
        context = await launch(self, *args, **kw)

        def on_request(req: Any) -> None:
            if key := classify(req.url, req.post_data, req.resource_type):
                counts[f"browser {key}"] += 1

        context.on("request", on_request)
        counts["browser launches"] += 1
        return context

    httpx.AsyncClient.send = counted_send  # type: ignore[method-assign]
    BrowserType.launch_persistent_context = counted_launch  # type: ignore[method-assign]


def _child(argv: list[str]) -> int:
    from gflow_cli.cli import main

    counts: Counter[str] = Counter()
    _install(counts)
    code = 0
    try:
        main.main(argv, standalone_mode=False)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    except Exception as exc:  # noqa: BLE001 - the count is still the result
        code = getattr(exc, "exit_code", 1)
    Path(os.environ[_COUNTS_ENV]).write_text(json.dumps({"exit": code, "counts": counts}))
    return 0


def measure(command: str, out: Path) -> dict[str, Any]:
    env = {**os.environ, _COUNTS_ENV: str(out)}
    args = [sys.executable, __file__, "--child", "--", *shlex.split(command)]
    subprocess.run(args, env=env, stdout=subprocess.DEVNULL, check=False, timeout=600)  # noqa: S603
    return json.loads(out.read_text()) if out.exists() else {"exit": "no result", "counts": {}}


def render(results: dict[str, dict[str, Any]]) -> str:
    lines = ["| command | exit | direct | browser | requests |", "|---|---|---|---|---|"]
    for command, result in results.items():
        counts: dict[str, int] = result["counts"]
        direct = sum(n for k, n in counts.items() if k.startswith("direct "))
        browser = sum(
            n for k, n in counts.items() if k.startswith("browser ") and k != "browser launches"
        )
        detail = ", ".join(f"{k} x{n}" for k, n in sorted(counts.items())) or "none"
        lines.append(f"| `{command}` | {result['exit']} | {direct} | {browser} | {detail} |")
    return "\n".join(lines)


def main() -> int:
    if "--child" in sys.argv:
        return _child(sys.argv[sys.argv.index("--") + 1 :])
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--profile", required=True)
    parser.add_argument("--only", action="append", help="a command prefix to run (repeatable)")
    parser.add_argument("--skip-image", action="store_true", help="skip image t2i (daily quota)")
    parser.add_argument("--out-dir", type=Path, default=Path("tmp/measure_flow_reads"))
    ns = parser.parse_args()
    ns.out_dir.mkdir(parents=True, exist_ok=True)
    results: dict[str, dict[str, Any]] = {}
    for i, template in enumerate(COMMANDS):
        command = template.format(p=ns.profile)
        if ns.skip_image and command.startswith("image "):
            continue
        if ns.only and not any(command.startswith(o) for o in ns.only):
            continue
        out = ns.out_dir / f"{i}.json"
        out.unlink(missing_ok=True)
        results[command.replace(ns.profile, "<profile>")] = measure(command, out)
    (ns.out_dir / "results.json").write_text(json.dumps(results, indent=2))
    print(render(results))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
