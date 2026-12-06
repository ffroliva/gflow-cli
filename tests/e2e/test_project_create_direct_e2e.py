"""Live E2E: `gflow project create` through the direct tier (``jHPbke``, #1798).

With ``GFLOW_CLI_WIRE_WRITES=1`` the command must create the project with flow_wire's own
request (no browser), report ``route: direct``, catalog it, and the project must be listed by
Flow (``UpteDb``). The test then deletes it with ``QI2zvc``, the spike's cleanup, and checks
Flow no longer returns it (``ngNC2`` answers error code 5), so the account keeps no test
project. The header NAMES the shipped request carried are printed (never values), because the
spikes sent a different header set (2026-12-05 second-account spike, section 4).

**Costs ZERO credits**: one empty project, created and deleted; nothing is generated.

    GFLOW_CLI_E2E_PROFILE=<profile-name> \\
        uv run pytest -m e2e_auth -s -v tests/e2e/test_project_create_direct_e2e.py
"""

from __future__ import annotations

import asyncio
import functools
import json
import uuid
from http.cookiejar import CookieJar, DefaultCookiePolicy
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx
import pytest
from click.testing import CliRunner

from gflow_cli.api import flow_wire
from gflow_cli.api.transports.batchexecute import parse_frames, rpc_errors
from gflow_cli.cli import main
from gflow_cli.config import reset_settings
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from tests.e2e._redacted_env import RedactedEnv

pytestmark = pytest.mark.e2e


async def _call(
    client: httpx.AsyncClient,
    tokens: flow_wire.Tokens,
    headers: dict[str, str],
    rpcid: str,
    inner: list[Any],
    source_path: str = "/",
) -> tuple[int, object, list[int]]:
    """One batchexecute call outside flow_wire's allow-list (test cleanup only)."""
    query = {"rpcids": rpcid, "source-path": source_path, "bl": tokens.bl, "f.sid": tokens.fsid}
    query |= {"hl": "en", "rt": "c"}
    freq = json.dumps([[[rpcid, json.dumps(inner), None, "generic"]]])
    response = await client.post(
        f"{flow_wire._BATCHEXECUTE}?{urlencode({k: v for k, v in query.items() if v})}",  # pyright: ignore[reportPrivateUsage]
        content=urlencode({"f.req": freq, "at": tokens.at}),
        headers={
            **headers,
            "content-type": "application/x-www-form-urlencoded;charset=UTF-8",
            "x-same-domain": "1",
            "origin": "https://flow.google.com",
            "referer": f"https://flow.google.com{source_path}",
        },
    )
    frames = [p for rid, p in parse_frames(response.text) if rid == rpcid]
    codes = [e.code for e in rpc_errors(response.text) if e.rpcid == rpcid and e.code]
    return response.status_code, frames[0] if frames else None, codes


async def _listed(profile_dir: Path, project_id: str) -> bool:
    """Whether the first UpteDb page lists the project."""
    page: Any = await flow_wire.read_project_page(profile_dir, None)
    return any(isinstance(r, list) and r and r[0] == project_id for r in (page or [[]])[0] or [])


async def _deleted(profile_dir: Path, project_id: str) -> bool:
    """Delete the project with QI2zvc; True once ngNC2 no longer finds it (code 5)."""
    ua = flow_wire.user_agent(profile_dir)
    assert ua, "no Chrome version recorded for the profile"
    cookies = flow_wire.read_cookies_for(profile_dir)
    headers = {
        "user-agent": ua,
        "accept-language": "en-US,en;q=0.9",
        "cookie": "; ".join(f"{n}={v}" for n, v in cookies),
    }
    async with httpx.AsyncClient(
        follow_redirects=False,
        trust_env=False,
        timeout=httpx.Timeout(30, connect=5),
        cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=[])),
    ) as client:
        tokens = await flow_wire.shell_tokens(client, profile_dir, headers)
        status, _, codes = await _call(
            client, tokens, headers, "QI2zvc", [f"projects/{project_id}"]
        )
        if (status, codes) != (200, []):
            print(json.dumps({"QI2zvc_delete": {"status": status, "codes": codes}}))
            return False
        status, frame, codes = await _call(
            client,
            tokens,
            headers,
            "ngNC2",
            [f"tools/PINHOLE/projects/{project_id}"],
            f"/project/{project_id}",
        )
    return status == 200 and frame is None and codes == [5]


@pytest.mark.e2e_auth
def test_e2e_project_create_goes_direct_and_is_deleted(
    e2e_env: RedactedEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.auth import profile_dir

    env = e2e_env | {"GFLOW_CLI_WIRE_WRITES": "1", "GFLOW_CLI_FLOW_HOST": "auto"}
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    if "GFLOW_CLI_HOME" not in env:
        monkeypatch.delenv("GFLOW_CLI_HOME", raising=False)
    reset_settings()
    flow_wire.reset_state()
    profile_name = env["GFLOW_CLI_PROFILE"]
    pdir = profile_dir(profile_name)
    if not pdir.exists():
        pytest.skip("e2e profile dir not found")

    sent: list[tuple[str, list[str]]] = []

    async def record(request: httpx.Request) -> None:  # names only, never values
        if request.url.host == "flow.google.com":
            rpcid = request.url.params.get("rpcids", request.method)
            sent.append((rpcid, sorted(request.headers.keys())))

    real = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", functools.partial(real, event_hooks={"request": [record]})
    )
    title = f"gflow-e2e-1798-{uuid.uuid4().hex[:8]}"
    result = CliRunner().invoke(main, ["project", "create", "--name", title, "--json"])
    monkeypatch.setattr(httpx, "AsyncClient", real)
    project_id: str | None = None
    gone = False
    try:
        assert result.exit_code == 0, result.output[-600:]
        payload = json.loads(result.output[result.output.index("{\n") :])
        project_id = payload["project_id"]
        print(json.dumps({"jHPbke_request_header_names": [h for r, h in sent if r == "jHPbke"]}))
        assert payload["route"] == "direct", "the direct tier fell back; see the log line"
        assert payload["title"] == title
        assert "warnings" not in payload
        assert [r for r, _ in sent] == ["GET", "jHPbke"], "one shell GET, one create, no browser"
        db = Path(env["GFLOW_CLI_DB_PATH"])
        record_ = DataRepository(DataStore.open(db)).get_project(profile_name, project_id)
        assert record_ is not None
        assert record_.title == title
        listed = asyncio.run(_listed(pdir, project_id))
        assert listed, "Flow does not list the project the direct create reported"
    finally:  # as soon as an id is known, a failed assertion never leaves the project behind
        if project_id:
            gone = asyncio.run(_deleted(pdir, project_id))
    assert gone, "QI2zvc did not delete the test project; remove it in Flow"
