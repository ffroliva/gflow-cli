"""The #1801 read counter: its classifier, the three seams it counts at, and its safety.

If a Flow read stops passing through ``httpx.AsyncClient.send``, Playwright's
``APIRequestContext`` or a context opened by ``BrowserType.launch_persistent_context``, the
counter would report zero silently; these tests fail instead.
"""

from __future__ import annotations

import asyncio
import functools
import importlib.util
import json
import subprocess
import sys
from collections import Counter
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote

import httpx
import pytest
from playwright.async_api import APIRequestContext, BrowserType

from gflow_cli import cli_doctor
from gflow_cli.api import flow_wire
from gflow_cli.config import get_settings, reset_settings
from gflow_cli.errors import DataStoreError

_ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "measure_flow_reads", _ROOT / "scripts" / "dev" / "measure_flow_reads.py"
)
assert _spec and _spec.loader
counter: Any = importlib.util.module_from_spec(_spec)
sys.modules["measure_flow_reads"] = counter
_spec.loader.exec_module(counter)

_BE = "https://flow.google.com/_/FlowWebUi/data/batchexecute"
_SHELL = (
    '<html><script>window.WIZ_global_data = {"SNlM0e":"AFAKE:1","FdrFJe":"-1",'
    '"cfb2h":"boq_labs-flow-frontend_20261110.00_p0"};</script></html>'
)
_REPLY = (
    ')]}\'\n\n58\n[["wrb.fr","nzlxg","[42,null,null,null,null,42]",null,null,null,"generic"]]\n'
)


def test_classify_names_each_flow_endpoint_and_skips_the_rest() -> None:
    classify = counter.classify
    body = "f.req=" + quote('[[["nprQif","[]",null,"generic"]]]')
    assert classify(f"{_BE}?rpcids=nzlxg&bl=x", "POST") == "batchexecute:nzlxg"
    assert classify(_BE, "POST", body) == "batchexecute:nprQif"
    assert classify(_BE, "POST", "f.req=garbage") == "batchexecute:?"
    assert classify(_BE, "POST", "f.req=" + quote('{"a": 1}')) == "batchexecute:?"
    trpc = "https://labs.google/fx/api/trpc/project.createProject"
    assert classify(trpc, "POST", "{}") == "trpc:project.createProject"
    assert classify("https://flow.google.com/", "GET", None, "document") == "get:flow.google.com/"
    session = "https://labs.google/fx/api/auth/session"
    assert classify(session) == "get:labs.google/fx/api/auth/session"
    # labelled by method, not by whether a body was sent
    assert classify("https://flow.google.com/x/upload", "POST") == "post:flow.google.com/x/upload"
    assert classify("https://flow.google.com/app.js", "GET", None, "script") is None
    assert classify("https://www.gstatic.com/x.js", "GET", None, "script") is None
    assert classify("https://evil.example/flow.google.com", "GET", None, "document") is None


def test_keys_carry_no_project_or_account_id() -> None:
    project = "0bf45d87-0de0-4b74-a168-b8d405a034ff"
    sandbox = f"https://aisandbox-pa.googleapis.com/v1/projects/{project}/agentInfo"
    assert (
        counter.classify(sandbox, "PATCH", "{}")
        == "aisandbox:patch:/v1/projects/<project>/agentInfo"
    )
    page = f"https://flow.google.com/project/{project}"
    assert counter.classify(page, "GET", None, "document") == "get:flow.google.com/project/<id>"


@pytest.fixture
def seams(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let monkeypatch restore every seam after ``_install`` overwrites it."""
    monkeypatch.setattr(httpx.AsyncClient, "send", httpx.AsyncClient.send)
    monkeypatch.setattr(
        BrowserType, "launch_persistent_context", BrowserType.launch_persistent_context
    )
    for name in counter._API_METHODS:
        monkeypatch.setattr(APIRequestContext, name, getattr(APIRequestContext, name))


async def test_a_wire_read_is_counted_by_rpc_id(
    seams: None, fresh_wire: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = get_settings().home / "profiles" / "measure_x"
    profile.mkdir(parents=True)
    monkeypatch.setattr(flow_wire, "read_cookies_for", lambda _p: [("SID", "fake")])
    monkeypatch.setattr(flow_wire, "profile_last_version", lambda _p: "150.0.7311.42")

    def fake(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=_SHELL if request.method == "GET" else _REPLY)

    counts: Counter[str] = Counter()
    counter._install(counts)  # before the swap below: it wraps the class, not the partial
    real = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", functools.partial(real, transport=httpx.MockTransport(fake))
    )

    assert (await flow_wire.read_credits(profile)).credits == 42
    assert counts == Counter({"direct get:flow.google.com/": 1, "direct batchexecute:nzlxg": 1})


async def test_a_counting_failure_never_breaks_the_request(
    seams: None, capsys: pytest.CaptureFixture[str]
) -> None:
    async def stream() -> AsyncIterator[bytes]:
        yield b"x"

    counts: Counter[str] = Counter()
    counter._install(counts)
    transport = httpx.MockTransport(lambda _r: httpx.Response(200, text="ok"))
    async with httpx.AsyncClient(transport=transport) as client:
        # a streamed body: reading request.content raises httpx.RequestNotRead
        reply = await client.post(f"{_BE}?rpcids=nzlxg", content=stream())
    assert reply.text == "ok"
    assert counts == Counter({"uncounted": 1})
    assert "request not counted (RequestNotRead)" in capsys.readouterr().err


class _Impl:
    """Playwright's implementation side: the generated APIRequestContext methods (the real
    dispatch under test) each call the method of the same name here."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self.calls: list[str] = []

    def __getattr__(self, name: str) -> Any:
        async def call(*_a: Any, **_k: Any) -> str:
            self.calls.append(name)
            return "reply"

        return call


async def test_every_request_api_method_is_counted(seams: None) -> None:
    counts: Counter[str] = Counter()
    counter._install(counts)
    impl = _Impl(asyncio.get_running_loop())
    api = APIRequestContext(impl)  # real generated methods, fake implementation
    sandbox = "https://aisandbox-pa.googleapis.com/v1/projects/p1/agentInfo"

    assert await api.get("https://labs.google/fx/api/auth/session") == "reply"
    assert await api.post(f"{_BE}?rpcids=ogiZ0b", data="f.req=x") == "reply"
    assert await api.patch(sandbox, data="{}") == "reply"
    await api.fetch("https://flow.google.com/p", method="POST")
    await api.put("https://flow.google.com/p")
    await api.delete("https://flow.google.com/p")
    await api.head("https://flow.google.com/p")
    await api.get("https://lh3.googleusercontent.com/image")

    assert impl.calls == ["get", "post", "patch", "fetch", "put", "delete", "head", "get"]
    assert counts == Counter(
        {
            "api get:labs.google/fx/api/auth/session": 1,
            "api batchexecute:ogiZ0b": 1,
            "api aisandbox:patch:/v1/projects/<project>/agentInfo": 1,
            "api post:flow.google.com/p": 1,
            "api put:flow.google.com/p": 1,
            "api delete:flow.google.com/p": 1,
            "api head:flow.google.com/p": 1,
        }
    )


async def test_a_browser_context_counts_flow_requests(
    seams: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _Context:
        handler: Any = None

        def on(self, event: str, handler: Any) -> None:
            assert event == "request"
            self.handler = handler

    class _Request:
        def __init__(self, url: str, resource_type: str) -> None:
            self.url, self.resource_type, self.post_data = url, resource_type, None
            self.method = "POST" if resource_type == "fetch" else "GET"

    async def fake_launch(self: BrowserType, *args: Any, **kw: Any) -> _Context:
        return _Context()

    monkeypatch.setattr(BrowserType, "launch_persistent_context", fake_launch)
    counts: Counter[str] = Counter()
    counter._install(counts)

    context: Any = await BrowserType.launch_persistent_context(object(), "dir")  # type: ignore[arg-type]
    context.handler(_Request(f"{_BE}?rpcids=nzlxg", "fetch"))
    context.handler(_Request("https://flow.google.com/main.js", "script"))
    assert counts == Counter({"browser launches": 1, "browser batchexecute:nzlxg": 1})


def test_doctor_with_findings_keeps_exit_33(seams: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        cli_doctor, "run_all", lambda *a, **k: SimpleNamespace(overall_status="issues")
    )
    monkeypatch.setattr(cli_doctor, "_render_text", lambda _report: None)
    assert counter.run_counted(["doctor"], Counter()) == 33


def test_a_gflow_error_keeps_its_exit_code(seams: None, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: Any, **_k: Any) -> None:
        raise DataStoreError("catalog unreadable")

    monkeypatch.setattr(cli_doctor, "run_all", boom)
    assert counter.run_counted(["doctor"], Counter()) == 16


def test_a_bare_system_exit_is_exit_0(seams: None, monkeypatch: pytest.MonkeyPatch) -> None:
    from gflow_cli.cli import main

    def bare_exit(*_a: Any, **_k: Any) -> None:
        raise SystemExit

    monkeypatch.setattr(main, "main", bare_exit)
    assert counter.run_counted(["doctor"], Counter()) == 0


def test_a_timeout_is_recorded_and_the_child_gets_the_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}

    def slow(args: list[str], **kw: Any) -> None:
        seen.update(kw["env"])
        raise subprocess.TimeoutExpired(args, 1)

    monkeypatch.setattr(counter.subprocess, "run", slow)
    result = counter.measure("doctor --json", tmp_path / "0.json", "probe")
    assert result == {"exit": "timeout", "counts": {}}
    assert seen["GFLOW_CLI_PROFILE"] == "probe"


def test_results_are_written_after_each_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    written: list[list[str]] = []

    def fake_measure(command: str, out: Path, profile: str) -> dict[str, Any]:
        results = tmp_path / "results.json"
        written.append(list(json.loads(results.read_text())) if results.exists() else [])
        return {"exit": 0, "counts": {}}

    monkeypatch.setattr(counter, "measure", fake_measure)
    monkeypatch.setattr(
        sys, "argv", ["m", "--profile", "probe", "--skip-image", "--out-dir", str(tmp_path)]
    )
    monkeypatch.setattr(counter, "refuse_patchright", lambda: None)
    assert counter.main() == 0
    assert written[1] == ["credits user --profile <profile> --json"]
    assert len(json.loads((tmp_path / "results.json").read_text())) == len(written)


def test_patchright_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GFLOW_CLI_BROWSER_ENGINE", "patchright")
    reset_settings()
    try:
        assert "patchright" in counter.refuse_patchright()
    finally:
        monkeypatch.delenv("GFLOW_CLI_BROWSER_ENGINE")
        reset_settings()
    assert counter.refuse_patchright() is None


def test_render_separates_the_routes() -> None:
    table = counter.render(
        {
            "credits user": {
                "exit": 0,
                "counts": {
                    "direct batchexecute:nzlxg": 1,
                    "api get:x": 2,
                    "browser launches": 1,
                    "uncounted": 3,
                },
            }
        }
    )
    assert "| `credits user` | 0 | 1 | 2 | 0 | 3 |" in table


def test_only_matches_the_command_as_typed_and_refuses_an_empty_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[str] = []
    monkeypatch.setattr(
        counter, "measure", lambda command, *_a: ran.append(command) or {"exit": 0, "counts": {}}
    )
    monkeypatch.setattr(counter, "refuse_patchright", lambda: None)
    argv = ["m", "--profile", "probe", "--out-dir", str(tmp_path), "--only"]

    monkeypatch.setattr(sys, "argv", [*argv, "models list --refresh"])
    assert counter.main() == 0
    assert ran == ["models list --profile probe --refresh --json"]

    monkeypatch.setattr(sys, "argv", [*argv, "no such command"])
    assert counter.main() == 2
