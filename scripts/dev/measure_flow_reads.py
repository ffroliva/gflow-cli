"""Count the requests one gflow command sends to Flow, by RPC id and route (#1801).

Each command runs in a fresh child process, so module caches (shell tokens, the signed-out
window) start empty, as they do for a user. The child wraps three seams and runs the CLI:

* ``httpx.AsyncClient.send``: every direct request gflow makes (the wire reads, the direct
  HTTP generation route). Route ``direct``.
* every ``APIRequestContext`` method (fetch, get, post, patch, put, delete, head):
  requests gflow sends through Playwright's request API (``page.request``,
  ``context.request``), which share the browser's cookies but are not seen by a context's
  ``request`` event. Route ``api``.
* ``BrowserType.launch_persistent_context``: a ``request`` listener on every browser context
  gflow opens. Route ``browser``; it mixes the calls Flow's own page code sends with gflow's
  own in-page calls (``page.evaluate`` fetches, the page-side project create).

Only Flow endpoints are counted (batchexecute, aisandbox-pa, the tRPC API, any other Flow
path, labelled by method and path, ids replaced); static assets loaded by a page are not.
Nothing here blocks or alters a request. A request that cannot be read is counted as
``uncounted`` and reported on stderr, never raised into the command.

Only the Playwright engine is wrapped: under ``GFLOW_CLI_BROWSER_ENGINE=patchright`` the
script refuses to run rather than report zero browser requests.

Usage (spends daily image quota for ``image t2i``, never Veo credits)::

    uv run python scripts/dev/measure_flow_reads.py --profile NAME [--skip-image]
    uv run python scripts/dev/measure_flow_reads.py --profile NAME --only "credits user"
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx

_COUNTS_ENV = "GFLOW_MEASURE_READS_OUT"
_FLOW_HOSTS = ("flow.google.com", "labs.google", "aisandbox-pa.googleapis.com")
_STATIC_TYPES = frozenset({"script", "stylesheet", "image", "font", "media", "manifest"})
# Every method of Playwright's request API: each generated method calls its own
# implementation, so wrapping only fetch would miss a page.request.patch (#1801 review).
_API_METHODS = ("fetch", "get", "post", "patch", "put", "delete", "head")
_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_PROJECT_SEGMENT = re.compile(r"(/projects/)[^/:]+")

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


def _rpcids_in_body(body: str) -> str:
    try:
        calls = json.loads(parse_qs(body).get("f.req", [""])[0])[0]
        return ",".join(str(call[0]) for call in calls)
    except (ValueError, LookupError, TypeError):  # incl. an f.req that is a JSON object
        return "?"


def _path(path: str) -> str:
    """The path with project and other ids replaced, so keys are safe to paste and do not
    split per project."""
    return _UUID.sub("<id>", _PROJECT_SEGMENT.sub(r"\g<1><project>", path))


def classify(
    url: str, method: str = "GET", body: str | None = None, resource_type: str | None = None
) -> str | None:
    """A stable key for one Flow request, or None when it is not a Flow endpoint."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if not any(host == h or host.endswith("." + h) for h in _FLOW_HOSTS):
        return None
    if parts.path.endswith("/batchexecute"):
        rpcids = parse_qs(parts.query).get("rpcids", [""])[0]
        if not rpcids and body:  # some RPCs name themselves only in f.req (#639)
            rpcids = _rpcids_in_body(body)
        return f"batchexecute:{rpcids or '?'}"
    if host.startswith("aisandbox-pa"):
        return f"aisandbox:{method.lower()}:{_path(parts.path)}"
    if "/api/trpc/" in parts.path:
        return f"trpc:{parts.path.split('/api/trpc/', 1)[1]}"
    if resource_type in _STATIC_TYPES:
        return None
    return f"{method.lower()}:{host}{_path(parts.path)}"


def _safely(count: Callable[[], None], counts: Counter[str]) -> None:
    """Run one counting step; an unreadable request is reported, never raised into the command.

    Expected: a body that is not text or not the expected JSON (``ValueError``, incl.
    ``UnicodeDecodeError``; ``LookupError``; ``TypeError``) and a streamed httpx body that
    has not been read (``httpx.RequestNotRead``). Anything else is a bug here and raises.
    """
    try:
        count()
    except (ValueError, LookupError, TypeError, httpx.RequestNotRead) as exc:
        counts["uncounted"] += 1  # in the table too, so a low count cannot pass for a real one
        print(f"measure_flow_reads: request not counted ({type(exc).__name__})", file=sys.stderr)


def _install(counts: Counter[str]) -> None:
    """Wrap the three seams every gflow request to Flow passes through."""
    from playwright.async_api import APIRequestContext, BrowserType

    send = httpx.AsyncClient.send

    async def counted_send(self: httpx.AsyncClient, request: httpx.Request, **kw: Any) -> Any:
        def count() -> None:
            if classify(str(request.url), request.method) is None:
                return  # not Flow: never touch the body of an unrelated request
            body = None if request.method == "GET" else request.content.decode("utf-8", "replace")
            if key := classify(str(request.url), request.method, body):
                counts[f"direct {key}"] += 1

        _safely(count, counts)
        return await send(self, request, **kw)

    def counted_api(name: str) -> Any:
        original = getattr(APIRequestContext, name)

        async def wrapper(self: APIRequestContext, *args: Any, **kw: Any) -> Any:
            def count() -> None:
                target: Any = args[0] if args else kw.get("url", kw.get("url_or_request"))
                url = target if isinstance(target, str) else target.url
                method = (kw.get("method") or ("GET" if name == "fetch" else name)).upper()
                data = kw.get("data") or kw.get("form") or kw.get("multipart")
                body = str(data) if data else None
                if key := classify(url, method, body):
                    counts[f"api {key}"] += 1

            _safely(count, counts)
            return await original(self, *args, **kw)

        return wrapper

    launch = BrowserType.launch_persistent_context

    async def counted_launch(self: BrowserType, *args: Any, **kw: Any) -> Any:
        context = await launch(self, *args, **kw)

        def on_request(req: Any) -> None:
            def count() -> None:
                if key := classify(req.url, req.method, req.post_data, req.resource_type):
                    counts[f"browser {key}"] += 1

            _safely(count, counts)

        context.on("request", on_request)
        counts["browser launches"] += 1
        return context

    httpx.AsyncClient.send = counted_send  # type: ignore[method-assign]
    for name in _API_METHODS:
        setattr(APIRequestContext, name, counted_api(name))
    BrowserType.launch_persistent_context = counted_launch  # type: ignore[method-assign]


def run_counted(argv: list[str], counts: Counter[str]) -> int | str:
    """Run one gflow command in this process with the counters installed; its exit code."""
    from gflow_cli.cli import main

    _install(counts)
    try:
        rv = main.main(argv, standalone_mode=False)  # returns ctx.exit(N)'s code
    except SystemExit as exc:
        rv = exc.code
    except Exception as exc:  # noqa: BLE001 - the count is still the result
        return getattr(exc, "exit_code", 1)
    if rv is None:
        return 0
    return rv if isinstance(rv, int) else str(rv)


def _child(argv: list[str]) -> int:
    counts: Counter[str] = Counter()
    code = run_counted(argv, counts)
    Path(os.environ[_COUNTS_ENV]).write_text(json.dumps({"exit": code, "counts": counts}))
    return 0


def measure(command: str, out: Path, profile: str, timeout: float = 600) -> dict[str, Any]:
    # GFLOW_CLI_PROFILE: a command that takes no --profile (doctor) reads the same account.
    env = {**os.environ, _COUNTS_ENV: str(out), "GFLOW_CLI_PROFILE": profile}
    args = [sys.executable, __file__, "--child", "--", *shlex.split(command)]
    try:
        subprocess.run(args, env=env, stdout=subprocess.DEVNULL, check=False, timeout=timeout)  # noqa: S603
    except subprocess.TimeoutExpired:
        return {"exit": "timeout", "counts": {}}
    return json.loads(out.read_text()) if out.exists() else {"exit": "no result", "counts": {}}


def render(results: dict[str, dict[str, Any]]) -> str:
    lines = [
        "| command | exit | direct | api | browser | uncounted | requests |",
        "|---|---|---|---|---|---|---|",
    ]
    for command, result in results.items():
        counts: dict[str, int] = result["counts"]

        def total(route: str, counts: dict[str, int] = counts) -> int:
            return sum(
                n
                for k, n in counts.items()
                if k.startswith(route + " ") and k != "browser launches"
            )

        detail = ", ".join(f"{k} x{n}" for k, n in sorted(counts.items())) or "none"
        lines.append(
            f"| `{command}` | {result['exit']} | {total('direct')} | {total('api')} "
            f"| {total('browser')} | {counts.get('uncounted', 0)} | {detail} |"
        )
    return "\n".join(lines)


def refuse_patchright() -> str | None:
    """Why the counters would miss the browser, or None when they would not."""
    from gflow_cli.config import BrowserEngine, get_settings

    if get_settings().browser_engine is BrowserEngine.PATCHRIGHT:
        return (
            "GFLOW_CLI_BROWSER_ENGINE=patchright: this script counts Playwright's classes only "
            "and would report zero browser requests. Unset it to measure."
        )
    return None


def main() -> int:
    if "--child" in sys.argv:
        return _child(sys.argv[sys.argv.index("--") + 1 :])
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--profile", required=True)
    parser.add_argument("--only", action="append", help="a command prefix to run (repeatable)")
    parser.add_argument("--skip-image", action="store_true", help="skip image t2i (daily quota)")
    parser.add_argument("--out-dir", type=Path, default=Path("tmp/measure_flow_reads"))
    ns = parser.parse_args()
    if reason := refuse_patchright():
        print(reason, file=sys.stderr)
        return 2
    ns.out_dir.mkdir(parents=True, exist_ok=True)
    results: dict[str, dict[str, Any]] = {}
    for i, template in enumerate(COMMANDS):
        command = template.format(p=ns.profile)
        if ns.skip_image and command.startswith("image "):
            continue
        # matched as typed, without the inserted profile: "models list --refresh"
        if ns.only and not any(
            template.replace(" --profile {p}", "").startswith(o) for o in ns.only
        ):
            continue
        out = ns.out_dir / f"{i}.json"
        out.unlink(missing_ok=True)
        results[template.format(p="<profile>")] = measure(command, out, ns.profile)
        # after each command: a later timeout or crash keeps the rows already measured
        (ns.out_dir / "results.json").write_text(json.dumps(results, indent=2))
    if not results:
        print("no command matched --only / --skip-image", file=sys.stderr)
        return 2
    print(render(results))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
