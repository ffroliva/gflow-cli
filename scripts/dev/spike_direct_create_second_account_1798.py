"""#1798 spike ($0): direct project creation (``jHPbke`` with no browser) on a second account.

Reuses ``spike_direct_writes_1227.py`` (its ``Wire``, ``listing`` and ``title_of``): the frame
copied from the app's own create, ``["projects/*", [null, [title]], [null, 22]]``. Modes:

  probe        ``__Secure-1PSIDTS`` age (cookie-store metadata, never a value) and one shell
               GET. No write.
  creates N    N direct creates. Each: fresh shell GET (``forget_tokens`` first, so its time is
               real), ``jHPbke``, ``ngNC2`` readback, ``UpteDb`` listing (positive control),
               ``QI2zvc`` delete, then ``ngNC2`` and ``UpteDb`` again. Ids are written to
               ``created.jsonl`` the moment the reply lands, and deleted by id.
  page         One create through Flow's own page (``FlowApiClient``, which holds the profile
               lease), recording the header and query-parameter NAMES of the page's ``jHPbke``.
               The project is deleted directly after the browser has exited.
  post-window  One create attempt after the ``__Secure-1PSIDTS`` window, recording where it
               stops: ``signed_out_shell`` (before the request), HTTP 401, or created.
  cleanup      Delete every id in ``created.jsonl`` not yet confirmed deleted.

Pre-registered reading (written before the run):
- HTTP 200, a frame with an id, the title in ``ngNC2`` and the id in ``UpteDb`` -> created.
- An error frame, a non-200, 429 or an unusual-activity reason inside the window -> refused:
  stop creating, clean up once; the verdict for Task 6 is "back to predict".
- A header name only the page sends is "enforced" only if a direct create is refused.

Nothing printed holds a cookie, ``at``, ``f.sid``, a header value or a URL; ids print as 8
chars. Raw results go to ``scripts/dev/_spike_out/1798/`` (gitignored).

Usage:
    python scripts/dev/spike_direct_create_second_account_1798.py --profile P probe
    python scripts/dev/spike_direct_create_second_account_1798.py --profile P creates 12
    python scripts/dev/spike_direct_create_second_account_1798.py --profile P page
    python scripts/dev/spike_direct_create_second_account_1798.py --profile P post-window
    python scripts/dev/spike_direct_create_second_account_1798.py --profile P cleanup
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import shutil
import sqlite3
import sys
import tempfile
import time
from contextlib import closing
from datetime import UTC, datetime
from http.cookiejar import CookieJar, DefaultCookiePolicy
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).parent))
from spike_direct_writes_1227 import Wire, listing, title_of  # noqa: E402

from gflow_cli.api import flow_wire as fw  # noqa: E402
from gflow_cli.config import get_settings  # noqa: E402

OUT = Path("scripts/dev/_spike_out/1798")
PREFIX = "spike1798-"
GAP_S = 3.0  # between calls: keep it gentle
TITLES = [
    *(f"{PREFIX}{secrets.token_hex(3)}" for _ in range(9)),
    f"{PREFIX}São Paulo café ñ 日本語 Ünïcødé",
    f"{PREFIX}👩‍💻 team 👨‍👩‍👧‍👦",  # ZWJ sequences
    f"{PREFIX}می‌خواهم",  # Persian with U+200C
]


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def short(value: Any) -> str:
    return str(value)[:8] if value else "-"


def log(kind: str, **fields: Any) -> dict[str, Any]:
    line = {"at": now(), "kind": kind, **fields}
    print(json.dumps(line, ensure_ascii=False))
    with (OUT / "result.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")
    return line


def psidts_age_min(profile_dir: Path) -> float | None:
    """Minutes since ``__Secure-1PSIDTS`` was last rewritten (metadata only, no value read)."""
    src = profile_dir / "Default" / "Network" / "Cookies"
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "Cookies"
        shutil.copyfile(src, copy)
        with closing(sqlite3.connect(copy)) as db:  # `with conn` alone never closes it
            row = db.execute(
                "SELECT last_update_utc FROM cookies WHERE name='__Secure-1PSIDTS' "
                "AND host_key='.google.com'"
            ).fetchone()
    if not row or not row[0]:
        return None
    unix_s = row[0] / 1_000_000 - 11_644_473_600  # Chrome's epoch is 1601-01-01
    return round((time.time() - unix_s) / 60, 1)


def refused(r: dict[str, Any]) -> bool:
    return r["status"] != 200 or bool(r["errors"])


def unusual(r: dict[str, Any]) -> bool:
    return r["status"] == 429 or "UNUSUAL" in json.dumps(r["errors"]).upper()


class Session:
    """One profile's cookies and UA; ``wire()`` opens a fresh client with a fresh shell GET."""

    def __init__(self, profile: str) -> None:
        self.profile_dir = get_settings().profile_subdir(profile)
        ua = fw._user_agent(self.profile_dir)  # noqa: SLF001
        cookies = fw.read_cookies_for(self.profile_dir)
        assert ua and cookies, "no UA or cookies for this profile"
        self.headers = {
            "user-agent": ua,
            "accept-language": "en-US,en;q=0.9",
            "cookie": "; ".join(f"{n}={v}" for n, v in cookies),
        }

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            follow_redirects=False,
            trust_env=False,
            timeout=httpx.Timeout(60, connect=5),
            cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=[])),
        )

    async def wire(self, client: httpx.AsyncClient) -> tuple[Wire | None, float, str | None]:
        """Shell GET (timed). Returns the wire, the GET's seconds, and a refusal reason."""
        fw.forget_tokens(self.profile_dir)
        fw._signed_out.pop(self.profile_dir, None)  # noqa: SLF001 - measure, never short-cut
        started = time.perf_counter()
        try:
            tokens = await fw._shell_tokens(client, self.profile_dir, self.headers)  # noqa: SLF001
        except fw.WireReadUnavailable as exc:
            return None, round(time.perf_counter() - started, 3), str(exc.reason)
        except Exception as exc:  # noqa: BLE001 - RateLimitError etc.: the class is the result
            return None, round(time.perf_counter() - started, 3), type(exc).__name__
        return Wire(client, tokens, self.headers), round(time.perf_counter() - started, 3), None


def record_created(pid: str, title: str, source: str) -> None:
    with (OUT / "created.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"id": pid, "title": title, "source": source}) + "\n")


def record_deleted(pid: str) -> None:
    with (OUT / "deleted.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"id": pid}) + "\n")


def pending_ids() -> list[str]:
    def ids(name: str) -> list[str]:
        path = OUT / name
        if not path.exists():
            return []
        return [json.loads(x)["id"] for x in path.read_text("utf-8").splitlines() if x.strip()]

    done = set(ids("deleted.jsonl"))
    return [pid for pid in dict.fromkeys(ids("created.jsonl")) if pid not in done]


async def delete_and_confirm(w: Wire, pid: str) -> bool:
    await asyncio.sleep(GAP_S)
    r = await w.call("QI2zvc", [f"projects/{pid}"])
    await asyncio.sleep(GAP_S)
    after, still = await title_of(w, pid)
    await asyncio.sleep(GAP_S)
    in_list = any(p == pid for p, _ in await listing(w))
    # Gone only on HTTP 200 and a code-5 (not found) error from ngNC2, as `delete_project` in
    # spike_direct_writes_1227 requires; a 401/429 readback leaves the id pending.
    absent = bool(after["errors"]) and all(code == 5 for code, _ in after["errors"])
    gone = not refused(r) and after["status"] == 200 and absent and not still and not in_list
    log(
        "delete",
        project=short(pid),
        status=r["status"],
        errors=r["errors"],
        ngNC2_status=after["status"],
        ngNC2_errors=after["errors"],
        ngNC2_title_present=bool(still),
        in_UpteDb=in_list,
        gone=gone,
    )
    if gone:
        record_deleted(pid)
    return gone


async def create_one(s: Session, title: str, index: int) -> str:
    """One timed direct create, readback and delete. Returns ok / refused:<why> / ..."""
    async with s.client() as client:
        w, shell_s, why = await s.wire(client)
        if w is None:
            log("create", index=index, stopped_before_send=why, shell_get_s=shell_s)
            return f"refused:{why}"
        await asyncio.sleep(GAP_S)
        r = await w.call("jHPbke", ["projects/*", [None, [title]], [None, 22]])
        frame = r["frame"]
        pid = frame[0] if r["has_frame"] and isinstance(frame, list) and frame else None
        if pid:
            record_created(pid, title, "direct")
        echo = frame[1][0] if pid and len(frame) > 1 and frame[1] else None
        read = read_title = in_list = deleted = None
        try:
            if pid:
                await asyncio.sleep(GAP_S)
                read, read_title = await title_of(w, pid)
                await asyncio.sleep(GAP_S)
                in_list = any(p == pid for p, _ in await listing(w))
        finally:  # an id is on disk: attempt its delete even when the listing raised
            log(
                "create",
                index=index,
                title=title,
                title_codepoints=len(title),
                status=r["status"],
                errors=r["errors"],
                project=short(pid),
                shell_get_s=shell_s,
                jHPbke_s=r["elapsed_s"],
                total_s=round(shell_s + r["elapsed_s"], 3),
                reply_echoes_title=echo == title,
                readback_status=read["status"] if read else None,
                ngNC2_title_exact=read_title == title,
                ngNC2_title=None if read_title == title else read_title,
                in_UpteDb_before_delete=in_list,
                request_header_names=r["request_header_names"],
                query_names=r["query_names"],
            )
            if pid:
                deleted = await delete_and_confirm(w, pid)
        if refused(r) or not pid:
            return "unusual" if unusual(r) else "refused:rpc"
        if read is not None and refused(read):  # a refused readback stops further creates
            return "unusual" if unusual(read) else "refused:readback"
        return "ok" if deleted else "delete_unproven"


async def cmd_probe(s: Session) -> None:
    async with s.client() as client:
        _, shell_s, why = await s.wire(client)
    log(
        "probe",
        psidts_age_min=psidts_age_min(s.profile_dir),
        shell="signed_in" if why is None else why,
        shell_get_s=shell_s,
    )


async def cmd_creates(s: Session, n: int) -> None:
    log("creates_start", n=n, psidts_age_min=psidts_age_min(s.profile_dir))
    for i in range(n):
        outcome = await create_one(s, TITLES[i % len(TITLES)], i + 1)
        if outcome != "ok":
            log("creates_stop", index=i + 1, outcome=outcome)
            break
        await asyncio.sleep(GAP_S * 2)
    log("creates_end", psidts_age_min=psidts_age_min(s.profile_dir), pending=len(pending_ids()))


async def cmd_post_window(s: Session) -> None:
    age = psidts_age_min(s.profile_dir)
    outcome = await create_one(s, f"{PREFIX}postwindow-{secrets.token_hex(3)}", 0)
    log("post_window", psidts_age_min_before=age, outcome=outcome)


async def cmd_page(profile: str) -> None:
    from gflow_cli.api.client import FlowApiClient  # noqa: PLC0415

    os.environ["GFLOW_CLI_FLOW_HOST"] = "flow.google.com"  # skip the labs createProject POST
    get_settings.cache_clear()
    assert get_settings().flow_host == "flow.google.com"
    title = f"{PREFIX}page-{secrets.token_hex(3)}"
    seen: list[Any] = []
    recorded = False
    try:
        async with FlowApiClient(profile_dir=get_settings().profile_subdir(profile)) as client:
            ctx = client._context  # noqa: SLF001
            assert ctx is not None
            ctx.on("request", lambda req: seen.append(req) if "rpcids=jHPbke" in req.url else None)
            started = time.perf_counter()
            info = await client.create_project(title=title)
            elapsed = round(time.perf_counter() - started, 3)
            record_created(info.project_id, title, "page")
            recorded = True
            names = [sorted((await req.all_headers()).keys()) for req in seen]
            queries = [sorted(httpx.URL(req.url).params.keys()) for req in seen]
        log(
            "page_create",
            project=short(info.project_id),
            title_match=info.title == title,
            create_s=elapsed,
            jHPbke_requests=len(seen),
            request_header_names=names,
            query_names=queries,
        )
    finally:
        if recorded:  # the browser has exited, so the cookie store is free for a fresh session
            await _cleanup_after_page(profile)


async def _cleanup_after_page(profile: str) -> None:
    try:
        await cmd_cleanup(Session(profile))
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - the id stays pending, so say so
        log("page_cleanup_failed", error=type(exc).__name__, pending=len(pending_ids()))


async def cmd_cleanup(s: Session) -> None:
    ids = pending_ids()
    log("cleanup_start", pending=len(ids))
    if not ids:
        return
    async with s.client() as client:
        w, _, why = await s.wire(client)
        if w is None:
            log("cleanup_blocked", reason=why)
            return
        for pid in ids:
            await delete_and_confirm(w, pid)
    log("cleanup_end", pending=len(pending_ids()))


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", required=True)
    ap.add_argument("mode", choices=["probe", "creates", "page", "post-window", "cleanup"])
    ap.add_argument("n", nargs="?", type=int, default=10)
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    if a.mode == "page":  # the browser owns the cookie store while it runs
        await cmd_page(a.profile)
        return
    s = Session(a.profile)
    if a.mode == "probe":
        await cmd_probe(s)
    elif a.mode == "creates":
        await cmd_creates(s, a.n)
    elif a.mode == "post-window":
        await cmd_post_window(s)
    else:
        await cmd_cleanup(s)


if __name__ == "__main__":
    asyncio.run(main())
