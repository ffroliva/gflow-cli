"""Count every request gflow and Flow's page make, per command (#1801).

Measures; ships nothing. Runs ``gflow`` commands in this process with three counters:

- ``gflow:httpx``: every ``httpx`` send (the direct wire in ``flow_wire``, the
  ``direct_http`` gateway, any other direct HTTP).
- ``gflow:apireq``: every Playwright ``APIRequestContext`` call (``page.request.*`` and
  ``context.request.*``). ``page.route`` and page listeners never see these.
- ``page``: a ``request`` listener on every browser context gflow opens. It sees what the
  page sends, including navigations gflow starts and in-page ``fetch`` it evaluates.

Keys are ``batchexecute:<rpcid>``, one per ``f.req`` frame as sent (a POST that carries
the same rpc twice counts twice; the URL's ``rpcids`` are the fallback when the body does
not parse), or ``<METHOD> <host><path>`` with whole id segments folded to ``{id}``.
Static page resources (script, stylesheet, image, font, media) are only totalled.

``--abort-submits`` makes a video run credit-free with an allow-list: a ``batchexecute``
passes only when every rpc it names is a measured read (or the free upload ``maseQ``);
an aisandbox ``generate``/``upsample``/``batchAsync*`` call never passes; a request
carrying ``--marker`` (put it in the prompt) never passes. Every sender is guarded:
``httpx`` (async and sync) and ``APIRequestContext`` raise before the send, the page
aborts in a route. The page guard is re-registered on top of every route gflow installs,
so a production handler that calls ``continue_()`` cannot pass a submit under it.
Commands take their own ``ProfileLease``; this script launches no browser of its own.
The patches cover ``playwright.async_api`` only, so the script refuses to run under the
patchright engine. Telemetry is off for every run, so a stopped submit is not reported
as a crash; the record's ``aborted`` count is the proof a submit was stopped.

Usage::

    python scripts/dev/spike_read_count_1801.py run --repeat 2 -- credits user --profile P
    python scripts/dev/spike_read_count_1801.py run -- models :: project list   # one session
    python scripts/dev/spike_read_count_1801.py run --har -- character list ...
    python scripts/dev/spike_read_count_1801.py mcp-credits --profile P --repeat 2
    python scripts/dev/spike_read_count_1801.py har-check

Output: one JSON line per command run in ``scripts/dev/_spike_out/read_count_1801.jsonl``;
captured CLI output goes to ``scripts/dev/_spike_out/read_count_1801_out/`` and is never
printed. HARs default to ``scripts/dev/_spike_out/read_count_1801.har``. All gitignored.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import stat
import sys
import time
import uuid
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import unquote_plus, urlencode, urlsplit

import httpx
from playwright.async_api import APIRequestContext, Browser, BrowserContext, BrowserType, Page

from gflow_cli import winsec
from gflow_cli.api.transports._mc_common import _at, _frames, request_body, url_rpcids

_OUT = Path(__file__).resolve().parent / "_spike_out"
_JSONL = _OUT / "read_count_1801.jsonl"
_HAR = _OUT / "read_count_1801.har"
# Every rpc the read-only commands (credits, character list, data media --check, doctor,
# models) sent on 2026-12-05, plus the free upload. Anything else is blocked: an unknown
# billed rpc must fail closed.
_ALLOWED = frozenset(
    {
        "HTrJv", "KV2T2d", "LPzVkd", "NfrxTb", "QLXvEd", "RaYiHf", "UpteDb", "WuwhI",
        "Yizz8d", "Zzl0ze", "as29s", "cPZSdc", "mrlkwd", "ngNC2", "nzlxg", "o30O0e",
        "qJcgMc", "tRARke", "ve2Lsc", "xI9TVb", "yBhWQ", "maseQ",
    }
)  # fmt: skip
_AISANDBOX_WRITE = re.compile(r"generate|upsample|batchasync", re.IGNORECASE)
_STATIC = frozenset({"script", "stylesheet", "image", "font", "media", "manifest", "texttrack"})
_GUARD_RE = re.compile(r"batchexecute|aisandbox-pa\.googleapis\.com")
_PW_API_CALL = re.compile(r"pw:api → (?:GET|POST|PATCH|PUT|DELETE|HEAD) ")
_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
# shortcut: a 30+ char segment counts as an id only if it has a digit, `_` or `-`, so a
# camelCase method name stays readable; revisit if an all-letter opaque id shows up.
_OPAQUE = re.compile(r"\d+|(?=[\w-]*[\d_-])[\w-]{30,}")

events: list[dict[str, Any]] = []
# Page requests with no `requestfinished`/`requestfailed` yet, reported per run as
# `page-unfinished` (diagnostic only: a HAR lists open and failed requests too, measured).
_open: dict[Any, list[str]] = {}
_cfg: dict[str, Any] = {
    "abort": False,
    "marker": None,
    "har": None,
    "seq": 0,
    "har_seq": None,
    "har_context": None,
}


class SubmitBlockedError(BaseException):  # noqa: N818 - a stop, like KeyboardInterrupt
    """Raised in place of a send the guard stopped; nothing left the process.

    A ``BaseException``, so the direct gateway passes it through as it does a cancel
    (``SubmitAttempt.__aexit__``): it records no indeterminate send and no fallback runs.
    ``run_with_handlers`` turns it into an exit code, so the record's ``aborted`` count,
    not this exception, is what says a submit was stopped.
    """


def _fold(path: str) -> str:
    out: list[str] = []
    for seg in path.split("/"):
        head, sep, method = seg.partition(":")  # keep `:method`, so submit != poll
        if _UUID.fullmatch(head) or _OPAQUE.fullmatch(head):
            head = "{id}"
        out.append(head + sep + method)
    return "/".join(out)


def _rpcs(url: str, body: str) -> list[str]:
    """One id per ``f.req`` frame as sent, or the URL's ``rpcids`` when the body has none."""
    return [str(_at(f, 0)) for f in _frames(body)] or url_rpcids(url)


def _keys(method: str, url: str, body: str) -> list[str]:
    if "batchexecute" in url:
        return [f"batchexecute:{r}" for r in _rpcs(url, body)] or ["batchexecute:?"]
    parts = urlsplit(url)
    return [f"{method.upper()} {parts.netloc}{_fold(parts.path)}"]


def _blocked(url: str, body: str) -> bool:
    if not _cfg["abort"]:
        return False
    marker = _cfg["marker"]
    if marker and marker in body:
        return True
    if "batchexecute" in url:
        frames = _frames(body)
        if not frames:
            return True
        ids = {*[str(_at(f, 0)) for f in frames], *url_rpcids(url)}
        return not ids or not ids <= _ALLOWED
    return "aisandbox-pa" in url and bool(_AISANDBOX_WRITE.search(urlsplit(url).path))


def _record(side: str, method: str, url: str, body: str, *, aborted: bool = False) -> None:
    for key in _keys(method, url, body):
        events.append({"side": side, "key": key, "aborted": aborted})


def _decode(content: bytes) -> str:
    try:
        return unquote_plus(content.decode("utf-8"))
    except UnicodeDecodeError:
        return ""


def _httpx_body(request: httpx.Request) -> str:
    try:
        return _decode(request.content)
    except httpx.RequestNotRead:  # a streamed or multipart body: counted with no body
        return ""


def _apireq_body(kw: dict[str, Any]) -> str:
    """The body an ``APIRequestContext`` call sends, as text the guard can read."""
    data, form = kw.get("data"), kw.get("form")
    if isinstance(data, bytes):
        return _decode(data)
    if isinstance(data, str):
        return unquote_plus(data)
    if isinstance(data, dict | list):
        return json.dumps(data)
    if isinstance(form, dict):
        return unquote_plus(urlencode(form))
    return ""


def _guard_httpx(request: httpx.Request) -> None:
    """Count one httpx send; raise before it when the guard stops it."""
    url, body = str(request.url), _httpx_body(request)
    if _blocked(url, body):
        _record("gflow:httpx", request.method, url, body, aborted=True)
        raise SubmitBlockedError("spike guard: submit stopped before send")
    _record("gflow:httpx", request.method, url, body)


def _wrap_sync_send(real: Any) -> Any:
    def sync_send(self: Any, request: httpx.Request, **kw: Any) -> Any:
        _guard_httpx(request)
        return real(self, request, **kw)

    return sync_send


def _wrap_async_send(real: Any) -> Any:
    async def async_send(self: Any, request: httpx.Request, **kw: Any) -> Any:
        _guard_httpx(request)
        return await real(self, request, **kw)

    return async_send


def _wrap_apireq(real: Any, name: str) -> Any:
    async def call(self: Any, url: Any, *a: Any, **kw: Any) -> Any:
        _cfg["apireq_calls"] = int(_cfg.get("apireq_calls", 0)) + 1
        target = url if isinstance(url, str) else str(getattr(url, "url", url))
        body = _apireq_body(kw)
        method = kw.get("method", "GET") if name == "fetch" else name
        if _blocked(target, body):
            _record("gflow:apireq", method, target, body, aborted=True)
            raise SubmitBlockedError("spike guard: submit stopped before send")
        _record("gflow:apireq", method, target, body)
        return await real(self, url, *a, **kw)

    return call


def _install() -> None:
    httpx.AsyncClient.send = _wrap_async_send(httpx.AsyncClient.send)  # type: ignore[method-assign]
    httpx.Client.send = _wrap_sync_send(httpx.Client.send)  # type: ignore[method-assign]
    for name in ("get", "post", "patch", "put", "delete", "head", "fetch"):
        setattr(APIRequestContext, name, _wrap_apireq(getattr(APIRequestContext, name), name))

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

    def on_request(request: Any, context_id: str | None = None) -> None:
        if request.resource_type in _STATIC:
            events.append({"side": "page-static", "key": request.resource_type, "aborted": False})
            return
        body = request_body(request)
        before = len(events)
        _record("page", request.method, request.url, body)
        if context_id is not None:
            for event in events[before:]:
                event["har_context"] = context_id
        _open[request] = _keys(request.method, request.url, body)
        if getattr(request, "service_worker", None) is not None:  # a context HAR has none
            before = len(events)
            _record("page-sw", request.method, request.url, body)
            if context_id is not None:
                for event in events[before:]:
                    event["har_context"] = context_id

    def on_finished(request: Any) -> None:
        _open.pop(request, None)

    def on_failed(request: Any) -> None:
        for key in _open.pop(request, None) or []:
            events.append({"side": "page-failed", "key": key, "aborted": False})

    async def attach(ctx: BrowserContext, *, har_context: bool = False) -> BrowserContext:
        context_id = str(uuid.uuid4()) if har_context else None
        if context_id is not None:
            _cfg["har_context"] = context_id
        ctx.on("request", lambda request: on_request(request, context_id))
        ctx.on("requestfinished", on_finished)
        ctx.on("requestfailed", on_failed)
        if har_context:
            real_close = ctx.close

            async def close(**kw: Any) -> None:
                try:
                    await real_close(**kw)
                finally:
                    path = Path(str(_cfg["har_path"]))
                    try:
                        path.chmod(stat.S_IRUSR | stat.S_IWUSR)
                    except OSError:
                        pass
                    winsec.harden_files_once((str(path),))

            ctx.close = close  # type: ignore[method-assign]
        if _cfg["abort"]:
            await real_ctx_route(ctx, _GUARD_RE, guard)
            for page in ctx.pages:
                await real_page_route(page, _GUARD_RE, guard)
        return ctx

    real_launch = BrowserType.launch_persistent_context

    async def launch(self: BrowserType, *a: Any, **kw: Any) -> BrowserContext:
        if _cfg["har"]:
            # embed: `omit` drops request bodies too, and body-only rpcs need them
            path = Path(_cfg["har"])
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                if os.name == "nt":
                    winsec.create_owner_only_file(str(path))
                else:
                    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                    os.close(fd)
            except FileExistsError:
                if not stat.S_ISREG(path.lstat().st_mode):
                    raise OSError(f"HAR destination is not a regular file: {path}") from None
                path.chmod(stat.S_IRUSR | stat.S_IWUSR)
                winsec.harden_files_once((str(path),))
            _cfg["har_path"] = str(path)
            kw |= {"record_har_path": str(path), "record_har_content": "embed"}
            _cfg["har_seq"], _cfg["har"] = _cfg["seq"], None  # the first browser of the run
            return await attach(await real_launch(self, *a, **kw), har_context=True)
        return await attach(await real_launch(self, *a, **kw))

    BrowserType.launch_persistent_context = launch  # type: ignore[method-assign]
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
    if unfinished := Counter(k for keys in _open.values() for k in keys):
        counts["page-unfinished"] = unfinished
    _open.clear()
    har_counts: dict[str, Counter[str]] = {}
    context_id = _cfg.get("har_context")
    if context_id is not None:
        for event in events[start:]:
            if event.get("har_context") == context_id and event["side"] in {"page", "page-sw"}:
                har_counts.setdefault(event["side"], Counter())[event["key"]] += 1
    return {
        "counts": {s: dict(c) for s, c in counts.items()},
        "har_counts": {s: dict(c) for s, c in har_counts.items()},
        "apireq_calls": int(_cfg.get("apireq_calls", 0)) - int(_cfg.get("apireq_calls_start", 0)),
        "aborted": dict(aborted),
    }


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

    har = str(Path(args.har).resolve()) if args.har else None
    _cfg.update(abort=args.abort_submits, marker=args.marker, har=har)
    run_id = args.run_id or uuid.uuid4().hex[:8]
    out_dir = _OUT / "read_count_1801_out"
    out_dir.mkdir(parents=True, exist_ok=True)
    seq = 0
    for _ in range(args.repeat):
        for command in _split(args.gflow):
            seq += 1
            _cfg["seq"] = seq
            _cfg["har_context"] = None
            start, began = len(events), time.perf_counter()
            _cfg["apireq_calls_start"] = int(_cfg.get("apireq_calls", 0))
            try:
                result = CliRunner().invoke(main, command, catch_exceptions=True)
                text = f"{result.output}\n{result.stderr}\n{result.exception!r}"
                code: int | str = result.exit_code
            except SubmitBlockedError:  # only a command outside run_with_handlers gets here
                text, code = "SubmitBlockedError reached the runner", "raised"
            (out_dir / f"{run_id}_{seq}.txt").write_text(text, encoding="utf-8")
            label = " ".join(t for t in command if not t.startswith("-"))[:60]
            summary = _summary(start)
            _emit(
                {
                    "run": run_id,
                    "seq": seq,
                    "label": args.label or label,
                    "har": har if _cfg["har_seq"] == seq else None,
                    "exit": code,
                    "submit_stopped": bool(summary["aborted"]),
                    "ms": round((time.perf_counter() - began) * 1000),
                    **summary,
                }
            )
    return 0


def cmd_mcp_credits(args: argparse.Namespace) -> int:
    from gflow_cli.mcp import tools

    run_id = uuid.uuid4().hex[:8]
    for seq in range(1, args.repeat + 1):
        start, began = len(events), time.perf_counter()
        _cfg["apireq_calls_start"] = int(_cfg.get("apireq_calls", 0))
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


def _har_body(req: dict[str, Any]) -> str:
    post = req.get("postData") or {}
    text = post.get("text") or "&".join(
        f"{p.get('name', '')}={p.get('value', '')}" for p in post.get("params") or []
    )
    return unquote_plus(text)


def har_counts(har: dict[str, Any]) -> Counter[str]:
    """Per-key counts of the HAR's non-static requests, keyed like the listener."""
    counts: Counter[str] = Counter()
    for entry in har["log"]["entries"]:
        if entry.get("_resourceType") in _STATIC:
            continue
        req = entry["request"]
        for key in _keys(req["method"], req["url"], _har_body(req)):
            counts[key] += 1
    return counts


def compare(from_har: Counter[str], page: Counter[str], worker: Counter[str]) -> list[str]:
    """Every key whose HAR count differs from the page's, less service-worker requests,
    plus ``TOTAL`` if the totals differ. A HAR lists requests still open or failed at close
    (measured), so those are not subtracted. ``APIRequestContext`` calls are not in a HAR
    (measured), so ``gflow:apireq`` is checked against Playwright's api log instead."""
    sent = page.copy()
    sent.subtract(worker)
    bad = [k for k in sorted(set(from_har) | set(sent)) if from_har[k] != sent[k]]
    if sum(from_har.values()) != sum(sent.values()):
        bad.append("TOTAL")
    return bad


def cmd_har_check(args: argparse.Namespace) -> int:
    path = Path(args.har).resolve()
    if not path.is_file():
        sys.exit(f"har-check: no HAR at {path} (it is written when the browser closes)")
    lines = _JSONL.read_text(encoding="utf-8").splitlines() if _JSONL.is_file() else []
    records = [r for r in map(json.loads, lines) if r.get("har") == str(path)]
    if not records:
        sys.exit(f"har-check: no run in {_JSONL.name} launched its browser with {path}")
    record = records[-1]
    from_har = har_counts(json.loads(path.read_text(encoding="utf-8")))
    page = Counter(record.get("har_counts", {}).get("page", {}))
    unfinished = Counter(record["counts"].get("page-unfinished", {}))
    failed = Counter(record["counts"].get("page-failed", {}))
    apireq = Counter(record["counts"].get("gflow:apireq", {}))
    worker = Counter(record.get("har_counts", {}).get("page-sw", {}))
    bad = compare(from_har, page, worker)
    print(f"run {record['run']} #{record['seq']} {record['label']}")
    print(f"{'key':60} {'har':>4} {'page':>4} {'open':>4} {'fail':>4} {'sw':>4} {'apireq':>6}")
    for key in sorted(set(from_har) | set(page) | set(apireq)):
        flag = "MISMATCH" if key in bad else ""
        row = f"{from_har[key]:>4} {page[key]:>4} {unfinished[key]:>4} {failed[key]:>4}"
        row += f" {worker[key]:>4} {apireq[key]:>6}"
        print(f"{key[:60]:60} {row} {flag}")
    print(
        f"har_total_nonstatic={sum(from_har.values())} page_total={sum(page.values())} "
        f"page_open_at_close={sum(unfinished.values())} page_failed={sum(failed.values())} "
        f"page_sw={sum(worker.values())} "
        f"apireq_total={sum(apireq.values())}"
    )
    if args.api_log:  # Playwright's own count of APIRequestContext calls (DEBUG=pw:api)
        text = Path(args.api_log).read_text(encoding="utf-8", errors="replace")
        logged = len(_PW_API_CALL.findall(text))
        apireq_calls = record.get("apireq_calls", 0)
        if logged != apireq_calls:
            bad.append(f"APIREQ pw:api={logged}")
        print(
            f"pw_api_request_calls={logged} apireq_calls={apireq_calls} "
            f"apireq_total={sum(apireq.values())}"
        )
    print("RESULT:", "MATCH" if not bad else f"MISMATCH {bad}")
    return 1 if bad else 0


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
    """Offline asserts for the guard, the counting and the folding; no network."""
    be = "https://flow.google.com/_/X/data/batchexecute?rpcids={}&rt=c"
    read = 'f.req=[[["nzlxg","[]",null,"generic"]]]'
    assert _keys("POST", be.format("nzlxg"), "") == ["batchexecute:nzlxg"]
    twice = 'f.req=[[["nzlxg","[]",null,"1"],["nzlxg","[]",null,"2"]]]'
    assert _keys("POST", be.format("nzlxg"), twice) == ["batchexecute:nzlxg"] * 2
    assert _keys("POST", "https://h/batchexecute?rt=c", 'f.req=[[["nprQif","[]"]]]') == [
        "batchexecute:nprQif"
    ]
    assert _keys("GET", "https://h/v1/p/0f8fad5b-d9cb-469f-a165-70867728950e/7", "") == [
        "GET h/v1/p/{id}/{id}"
    ]
    sandbox = "https://aisandbox-pa.googleapis.com/v1/video:"
    submit = sandbox + "batchAsyncGenerateVideoText"
    poll = sandbox + "batchCheckAsyncVideoGenerationStatus"
    assert _keys("POST", submit, "") != _keys("POST", poll, ""), "submit and poll fold apart"
    assert compare(Counter(a=1), Counter(a=2), Counter(a=1)) == []  # one from a worker
    assert compare(Counter(a=1), Counter(a=2), Counter()) == ["a", "TOTAL"]

    _cfg.update(abort=True, marker="rc1801")
    try:
        assert _blocked(be.format("YhhmEf"), "")
        assert _blocked(be.format("zzUnknown"), ""), "an unknown rpc fails closed"
        assert _blocked("https://h/x/batchexecute?rt=c", "")  # an unreadable rpc is stopped
        assert _blocked(be.format("nzlxg"), "not-a-frame"), (
            "malformed body overrides allowed URL id"
        )
        assert _blocked(be.format("nzlxg"), ""), "unreadable body overrides allowed URL id"
        unreadable = httpx.Request("POST", be.format("nzlxg"), content=iter([b"f.req=x"]))
        assert _blocked(str(unreadable.url), _httpx_body(unreadable)), (
            "unreadable httpx body is blocked"
        )
        assert _blocked(be.format("nzlxg"), 'f.req=[[["nzlxg","[]"],["eb1hJf","[]"]]]')
        assert _blocked("https://h/y", "prompt rc1801")
        assert _blocked(submit, "")
        assert not _blocked(be.format("nzlxg"), read)
        assert not _blocked(poll, "")

        sent: list[str] = []

        async def fake_apireq(_self: Any, url: Any, *_a: Any, **_kw: Any) -> str:
            sent.append(str(url))
            return "ok"

        post = _wrap_apireq(fake_apireq, "post")
        gen = "https://aisandbox-pa.googleapis.com/v1/projects/p/flowMedia:batchGenerateImages"
        try:
            asyncio.run(post(None, gen, data={"prompt": "x"}))
            raise AssertionError("page.request.post to a generate URL was not blocked")
        except SubmitBlockedError:
            pass
        form = {"f.req": '[[["eb1hJf","[]"]]]', "at": "x"}
        try:
            asyncio.run(post(None, "https://h/batchexecute?rt=c", form=form))
            raise AssertionError("a form-encoded billed rpc was not blocked")
        except SubmitBlockedError:
            pass
        assert asyncio.run(post(None, be.format("nzlxg"), data=read)) == "ok"
        assert sent == [be.format("nzlxg")], sent

        def fake_send(_self: Any, request: httpx.Request, **_kw: Any) -> str:
            sent.append(str(request.url))
            return "ok"

        send = _wrap_sync_send(fake_send)
        try:
            send(None, httpx.Request("POST", be.format("jIps6"), content=b"f.req=x"))
            raise AssertionError("a sync httpx send of a non-allow-listed rpc was not blocked")
        except SubmitBlockedError:
            pass
        ok = httpx.Request("POST", be.format("nzlxg"), content=read.encode())
        assert send(None, ok) == "ok"
        streamed = httpx.Request("POST", "https://h/upload", content=iter([b"a"]))
        assert send(None, streamed) == "ok", "a streamed body is counted, not a crash"
        assert len(sent) == 3, sent
    finally:
        _cfg.update(abort=False, marker=None)
        events.clear()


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
    run.add_argument("--har", nargs="?", const=str(_HAR), help=f"default {_HAR}")
    run.add_argument("gflow", nargs=argparse.REMAINDER)
    mcp = sub.add_parser("mcp-credits")
    mcp.add_argument("--profile", required=True)
    mcp.add_argument("--repeat", type=int, default=2)
    check = sub.add_parser("har-check")
    check.add_argument("har", nargs="?", default=str(_HAR))
    check.add_argument("--api-log", help="the run's stderr captured with DEBUG=pw:api")
    sub.add_parser("self-check")
    sub.add_parser("table")
    args = parser.parse_args(argv)
    if args.cmd == "self-check":
        print("self-check: OK")
        return 0
    if args.cmd in ("run", "mcp-credits"):
        os.environ["GFLOW_CLI_TELEMETRY"] = "0"  # a stopped submit is not a crash to report
        from gflow_cli.config import BrowserEngine, get_settings

        if get_settings().browser_engine != BrowserEngine.PLAYWRIGHT:
            parser.error("the patches cover playwright only; unset GFLOW_CLI_BROWSER_ENGINE")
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
