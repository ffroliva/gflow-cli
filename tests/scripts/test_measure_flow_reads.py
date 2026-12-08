"""The #1801 read counter: its classifier and the two seams it counts at.

If a Flow read stops passing through ``httpx.AsyncClient.send`` or a browser context stops
being opened by ``BrowserType.launch_persistent_context``, the counter would report zero
silently; these tests fail instead.
"""

from __future__ import annotations

import functools
import importlib.util
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import pytest
from playwright.async_api import BrowserType

from gflow_cli.api import flow_wire
from gflow_cli.config import get_settings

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
    body = "f.req=" + quote('[[["nprQif","[]",null,"generic"]]]')
    assert counter.classify(f"{_BE}?rpcids=nzlxg&bl=x") == "batchexecute:nzlxg"
    assert counter.classify(_BE, body) == "batchexecute:nprQif"
    assert counter.classify(_BE, "f.req=garbage") == "batchexecute:?"
    sandbox = "https://aisandbox-pa.googleapis.com/v1/projects/p/flowMedia:batchGenerateImages"
    assert (
        counter.classify(sandbox, "{}") == "aisandbox:/v1/projects/p/flowMedia:batchGenerateImages"
    )
    trpc = "https://labs.google/fx/api/trpc/project.createProject"
    assert counter.classify(trpc, "{}") == "trpc:project.createProject"
    assert counter.classify("https://flow.google.com/", None, "document") == "page:flow.google.com/"
    assert counter.classify("https://flow.google.com/app.js", None, "script") is None
    assert counter.classify("https://www.gstatic.com/x.js", None, "script") is None
    assert counter.classify("https://evil.example/flow.google.com", None, "document") is None


@pytest.fixture
def seams(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let monkeypatch restore both seams after ``_install`` overwrites them."""
    monkeypatch.setattr(httpx.AsyncClient, "send", httpx.AsyncClient.send)
    monkeypatch.setattr(
        BrowserType, "launch_persistent_context", BrowserType.launch_persistent_context
    )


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
    assert counts == Counter({"direct page:flow.google.com/": 1, "direct batchexecute:nzlxg": 1})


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

    async def fake_launch(self: BrowserType, *args: Any, **kw: Any) -> _Context:
        return _Context()

    monkeypatch.setattr(BrowserType, "launch_persistent_context", fake_launch)
    counts: Counter[str] = Counter()
    counter._install(counts)

    context: Any = await BrowserType.launch_persistent_context(object(), "dir")  # type: ignore[arg-type]
    context.handler(_Request(f"{_BE}?rpcids=nzlxg", "fetch"))
    context.handler(_Request("https://flow.google.com/main.js", "script"))
    assert counts == Counter({"browser launches": 1, "browser batchexecute:nzlxg": 1})


def test_gflow_opens_every_browser_through_the_counted_seam() -> None:
    """A context opened any other way would carry no request listener."""
    src = _ROOT / "src" / "gflow_cli"
    other = re.compile(r"chromium\.(launch|connect\w*)\(|\.new_context\(")
    offenders = [
        str(path.relative_to(src))
        for path in src.rglob("*.py")
        if other.search(path.read_text(encoding="utf-8"))
    ]
    assert offenders == []


def test_render_separates_direct_from_browser_requests() -> None:
    table = counter.render(
        {
            "credits user": {
                "exit": 0,
                "counts": {"direct batchexecute:nzlxg": 1, "browser launches": 1},
            }
        }
    )
    assert "| `credits user` | 0 | 1 | 0 |" in table
