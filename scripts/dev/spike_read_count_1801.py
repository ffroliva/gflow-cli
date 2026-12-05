"""Count every request gflow and Flow's page make, per command (#1801).

Measures; ships nothing. Runs ``gflow`` commands in this process with three counters:

- ``gflow:httpx``: every ``httpx`` send (the direct wire in ``flow_wire``, the
  ``direct_http`` gateway, any other direct HTTP).
- ``gflow:apireq``: every Playwright ``APIRequestContext`` call (``page.request.*`` and
  ``context.request.*``). ``page.route`` and page listeners never see these.
- ``page``: a ``request`` listener on every browser context gflow opens. It sees what the
  page sends, including navigations gflow starts and in-page ``fetch`` it evaluates.

Keys are ``batchexecute:<rpcid>`` (one per frame, so a batched POST counts each rpc) or
``<METHOD> <host><path>`` with ids folded to ``{id}``. Static page resources (script,
stylesheet, image, font, media) are only totalled.

``--abort-submits`` makes a video run credit-free: any submit RPC, any ``batchexecute``
whose rpc cannot be read, and any request carrying ``--marker`` (put it in the prompt) is
aborted before it leaves the process or the browser. The page guard is re-registered on
top of every route gflow installs, so a production handler that calls ``continue_()``
cannot pass a submit under it. Commands take their own ``ProfileLease``; this script
launches no browser of its own.

Usage::

    python scripts/dev/spike_read_count_1801.py run --repeat 2 -- credits user --profile P
    python scripts/dev/spike_read_count_1801.py run -- models :: project list   # one session
    python scripts/dev/spike_read_count_1801.py run --har out.har -- image t2i ...
    python scripts/dev/spike_read_count_1801.py mcp-credits --profile P --repeat 2
    python scripts/dev/spike_read_count_1801.py har-check out.har

Output: one JSON line per command run in ``scripts/dev/_spike_out/read_count_1801.jsonl``;
captured CLI output goes to ``scripts/dev/_spike_out/read_count_1801_out/`` and is never
printed. Both are gitignored.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
import uuid
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import unquote_plus, urlsplit

import httpx
from playwright.async_api import APIRequestContext, Browser, BrowserContext, BrowserType, Page

from gflow_cli.api.transports._mc_common import batch_rpcids, request_body, url_rpcids

_OUT = Path(__file__).resolve().parent / "_spike_out"
_JSONL = _OUT / "read_count_1801.jsonl"
_SUBMITS = frozenset(
    {"YhhmEf", "eb1hJf", "MZZa6b", "nprQif", "fZytfe", "jIps6", "ogiZ0b", "p0UkFb"}
)
_STATIC = frozenset({"script", "stylesheet", "image", "font", "media", "manifest", "texttrack"})
_GUARD_RE = re.compile(r"batchexecute|aisandbox-pa\.googleapis\.com")
_LAUNCH = "launch_persistent_context"  # named, not called literally: see the module doc
_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[\w-]{20,}|\d+")

events: list[dict[str, Any]] = []
_cfg: dict[str, Any] = {"abort": False, "marker": None, "har": None}


class SubmitBlockedError(BaseException):  # noqa: N818 - a stop, like KeyboardInterrupt
    """Raised in place of an httpx send the guard stopped; nothing left the process.

    A ``BaseException``, so the direct gateway passes it through as it does a cancel
    (``SubmitAttempt.__aexit__``): it records no indeterminate send and no fallback runs,
    and the command ends at the submit. ``cmd_run`` catches it.
    """


def _keys(method: str, url: str, body: str) -> list[str]:
    if "batchexecute" in url:
        return [f"batchexecute:{r}" for r in batch_rpcids(url_rpcids(url), body)] or [
            "batchexecute:?"
        ]
    parts = urlsplit(url)
    return [f"{method.upper()} {parts.netloc}{_ID.sub('{id}', parts.path)}"]


def _blocked(url: str, body: str) -> bool:
    if not _cfg["abort"]:
        return False
    marker = _cfg["marker"]
    if marker and marker in body:
        return True
    if "batchexecute" in url:
        rpcids = batch_rpcids(url_rpcids(url), body)
        return not rpcids or any(r in _SUBMITS for r in rpcids)
    return "aisandbox-pa" in url and "generate" in url.lower()


def _record(side: str, method: str, url: str, body: str, *, aborted: bool = False) -> None:
    for key in _keys(method, url, body):
        events.append({"side": side, "key": key, "aborted": aborted})


def _decode(content: bytes) -> str:
    try:
        return unquote_plus(content.decode("utf-8"))
    except UnicodeDecodeError:
        return ""


def _install() -> None:
    real_async_send = httpx.AsyncClient.send
    real_sync_send = httpx.Client.send

    async def async_send(self: httpx.AsyncClient, request: httpx.Request, **kw: Any) -> Any:
        url, body = str(request.url), _decode(request.content)
        if _blocked(url, body):
            _record("gflow:httpx", request.method, url, body, aborted=True)
            raise SubmitBlockedError("spike guard: submit stopped before send")
        _record("gflow:httpx", request.method, url, body)
        return await real_async_send(self, request, **kw)

    def sync_send(self: httpx.Client, request: httpx.Request, **kw: Any) -> Any:
        _record("gflow:httpx", request.method, str(request.url), _decode(request.content))
        return real_sync_send(self, request, **kw)

    httpx.AsyncClient.send = async_send  # type: ignore[method-assign]
    httpx.Client.send = sync_send  # type: ignore[method-assign]

    for name in ("get", "post", "patch", "put", "delete", "head", "fetch"):
        real = getattr(APIRequestContext, name)

        def wrap(real: Any = real, name: str = name) -> Any:
            async def call(self: APIRequestContext, url: Any, *a: Any, **kw: Any) -> Any:
                target = url if isinstance(url, str) else str(getattr(url, "url", url))
                data = kw.get("data")
                body = unquote_plus(data) if isinstance(data, str) else ""
                method = kw.get("method", "GET") if name == "fetch" else name
                _record("gflow:apireq", method, target, body)
                return await real(self, url, *a, **kw)

            return call

        setattr(APIRequestContext, name, wrap())

    real_page_route = Page.route
    real_ctx_route = BrowserContext.route

    async def guard(route: Any, request: Any) -> None:
        body = request_body(request)
        if _blocked(request.url, body):
            _record("guard", request.method, request.url, body, aborted=True)
            await route.abort()
            return
        await route.fallback()

    async def page_route(self: Page, url: Any, handler: Any, **kw: Any) -> None:
        await real_page_route(self, url, handler, **kw)
        if _cfg["abort"] and handler is not guard:  # keep the guard newest, so it runs first
            await self.unroute(_GUARD_RE, guard)
            await real_page_route(self, _GUARD_RE, guard)

    async def ctx_route(self: BrowserContext, url: Any, handler: Any, **kw: Any) -> None:
        await real_ctx_route(self, url, handler, **kw)
        if _cfg["abort"] and handler is not guard:
            await self.unroute(_GUARD_RE, guard)
            await real_ctx_route(self, _GUARD_RE, guard)

    Page.route = page_route  # type: ignore[method-assign]
    BrowserContext.route = ctx_route  # type: ignore[method-assign]

    def on_request(request: Any) -> None:
        if request.resource_type in _STATIC:
            events.append({"side": "page-static", "key": request.resource_type, "aborted": False})
            return
        _record("page", request.method, request.url, request_body(request))

    async def attach(ctx: BrowserContext) -> BrowserContext:
        ctx.on("request", on_request)
        if _cfg["abort"]:
            await real_ctx_route(ctx, _GUARD_RE, guard)
            for page in ctx.pages:
                await real_page_route(page, _GUARD_RE, guard)
        return ctx

    real_launch = getattr(BrowserType, _LAUNCH)

    async def launch(self: BrowserType, *a: Any, **kw: Any) -> BrowserContext:
        if _cfg["har"]:
            kw |= {"record_har_path": _cfg["har"], "record_har_content": "omit"}
            _cfg["har"] = None  # the first browser of the run only
        return await attach(await real_launch(self, *a, **kw))

    setattr(BrowserType, _LAUNCH, launch)
    real_new_context = Browser.new_context

    async def new_context(self: Browser, *a: Any, **kw: Any) -> BrowserContext:
        return await attach(await real_new_context(self, *a, **kw))

    Browser.new_context = new_context  # type: ignore[method-assign]


def _summary(start: int) -> dict[str, Any]:
    counts: dict[str, Counter[str]] = {}
    aborted: Counter[str] = Counter()
    for e in events[start:]:
        if e["aborted"]:
            aborted[e["key"]] += 1
            if e["side"] == "guard":
                continue
        counts.setdefault(e["side"], Counter())[e["key"]] += 1
    return {"counts": {s: dict(c) for s, c in counts.items()}, "aborted": dict(aborted)}


def _emit(record: dict[str, Any]) -> None:
    _OUT.mkdir(parents=True, exist_ok=True)
    with _JSONL.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")
    shown = {k: v for k, v in record.items() if k != "counts"}
    print(json.dumps(shown))
    for side, keys in sorted(record["counts"].items()):
        print(f"  {side}: " + ", ".join(f"{k}={n}" for k, n in sorted(keys.items())))


def _split(argv: list[str]) -> list[list[str]]:
    commands: list[list[str]] = [[]]
    for arg in argv:
        if arg == "::":
            commands.append([])
        else:
            commands[-1].append(arg)
    return [c for c in commands if c]


def cmd_run(args: argparse.Namespace) -> int:
    from click.testing import CliRunner

    from gflow_cli.cli import main

    _cfg.update(abort=args.abort_submits, marker=args.marker, har=args.har)
    run_id = args.run_id or uuid.uuid4().hex[:8]
    out_dir = _OUT / "read_count_1801_out"
    out_dir.mkdir(parents=True, exist_ok=True)
    seq = 0
    for _ in range(args.repeat):
        for command in _split(args.gflow):
            seq += 1
            start, began = len(events), time.perf_counter()
            try:
                result = CliRunner().invoke(main, command, catch_exceptions=True)
                text = f"{result.output}\n{result.stderr}\n{result.exception!r}"
                code: int | str = result.exit_code
            except SubmitBlockedError:
                text, code = "stopped at the submit by the spike guard", "submit-stopped"
            (out_dir / f"{run_id}_{seq}.txt").write_text(text, encoding="utf-8")
            label = " ".join(t for t in command if not t.startswith("-"))[:60]
            _emit(
                {
                    "run": run_id,
                    "seq": seq,
                    "label": args.label or label,
                    "har": args.har if seq == 1 else None,
                    "exit": code,
                    "ms": round((time.perf_counter() - began) * 1000),
                    **_summary(start),
                }
            )
    return 0


def cmd_mcp_credits(args: argparse.Namespace) -> int:
    from gflow_cli.mcp import tools

    run_id = uuid.uuid4().hex[:8]
    for seq in range(1, args.repeat + 1):
        start, began = len(events), time.perf_counter()
        envelope = asyncio.run(tools.gflow_get_credits(profile=args.profile))
        ok = isinstance(envelope, dict) and "error" not in envelope
        _emit(
            {
                "run": run_id,
                "seq": seq,
                "label": "mcp gflow_get_credits",
                "exit": 0 if ok else 1,
                "ms": round((time.perf_counter() - began) * 1000),
                **_summary(start),
            }
        )
    return 0


def har_counts(har: dict[str, Any]) -> Counter[str]:
    """Per-key counts of the HAR's non-static requests, keyed like the listener."""
    counts: Counter[str] = Counter()
    for entry in har["log"]["entries"]:
        if entry.get("_resourceType") in _STATIC:
            continue
        req = entry["request"]
        body = unquote_plus((req.get("postData") or {}).get("text") or "")
        for key in _keys(req["method"], req["url"], body):
            counts[key] += 1
    return counts


def cmd_har_check(args: argparse.Namespace) -> int:
    har = json.loads(Path(args.har).read_text(encoding="utf-8"))
    record = next(
        json.loads(line)
        for line in reversed(_JSONL.read_text(encoding="utf-8").splitlines())
        if json.loads(line).get("har") == args.har
    )
    from_har = har_counts(har)
    page = Counter(record["counts"].get("page", {}))
    apireq = Counter(record["counts"].get("gflow:apireq", {}))
    be = sorted(k for k in set(from_har) | set(page) if k.startswith("batchexecute:"))
    mismatches = 0
    print(f"{'key':40} {'har':>4} {'page':>4} {'apireq':>6}")
    for key in be:
        ok = from_har[key] in (page[key], page[key] + apireq[key])
        mismatches += not ok
        flag = "" if ok else "MISMATCH"
        print(f"{key:40} {from_har[key]:>4} {page[key]:>4} {apireq[key]:>6} {flag}")
    print(f"har_total_nonstatic={sum(from_har.values())} page_total={sum(page.values())}")
    print("RESULT:", "MATCH" if not mismatches else f"{mismatches} MISMATCH(ES)")
    return 1 if mismatches else 0


def cmd_table(_: argparse.Namespace) -> int:
    """One line per run and side: batchexecute rpcs by name, other requests as a total."""
    for line in _JSONL.read_text(encoding="utf-8").splitlines():
        rec = json.loads(line)
        print(f"{rec['label'][:40]:40} #{rec['seq']} exit={rec['exit']} {rec['ms']}ms")
        for side, keys in sorted(rec["counts"].items()):
            be = {k[13:]: n for k, n in keys.items() if k.startswith("batchexecute:")}
            other = sum(n for k, n in keys.items() if not k.startswith("batchexecute:"))
            rpcs = " ".join(f"{k}x{n}" for k, n in sorted(be.items()))
            print(f"    {side:13} be={sum(be.values()):3} other={other:3}  {rpcs}")
        if rec["aborted"]:
            print(f"    ABORTED {rec['aborted']}")
    return 0


def _self_check() -> None:
    url = "https://flow.google.com/_/X/data/batchexecute?rpcids=nzlxg&rt=c"
    assert _keys("POST", url, "") == ["batchexecute:nzlxg"]
    assert _keys("GET", "https://h/p/0f8fad5b-d9cb-469f-a165-70867728950e/7", "") == [
        "GET h/p/{id}/{id}"
    ]
    _cfg.update(abort=True, marker="rc1801")
    assert _blocked(url.replace("nzlxg", "YhhmEf"), "")
    assert _blocked("https://h/x/batchexecute?rt=c", "")  # an unreadable rpc is stopped
    assert _blocked("https://h/y", "prompt rc1801")
    assert not _blocked(url, 'f.req=[[["nzlxg","[]"')
    _cfg.update(abort=False, marker=None)


def main(argv: list[str] | None = None) -> int:
    _self_check()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run")
    run.add_argument("--repeat", type=int, default=1)
    run.add_argument("--label")
    run.add_argument("--run-id")
    run.add_argument("--abort-submits", action="store_true")
    run.add_argument("--marker")
    run.add_argument("--har")
    run.add_argument("gflow", nargs=argparse.REMAINDER)
    mcp = sub.add_parser("mcp-credits")
    mcp.add_argument("--profile", required=True)
    mcp.add_argument("--repeat", type=int, default=2)
    check = sub.add_parser("har-check")
    check.add_argument("har")
    sub.add_parser("table")
    args = parser.parse_args(argv)
    if args.cmd == "run":
        if args.gflow[:1] == ["--"]:
            args.gflow = args.gflow[1:]
        if args.abort_submits and not args.marker:
            parser.error("--abort-submits needs --marker, and the prompt must carry it")
        _install()
        return cmd_run(args)
    if args.cmd == "mcp-credits":
        _install()
        return cmd_mcp_credits(args)
    if args.cmd == "table":
        return cmd_table(args)
    return cmd_har_check(args)


if __name__ == "__main__":
    sys.exit(main())
