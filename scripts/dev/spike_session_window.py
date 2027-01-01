r"""#1222: how long do a profile's saved cookies, and a held `at` token, keep the direct read working?

Cost: $0. Read-only, no browser. Each probe sends one GET of https://flow.google.com/ and up to four
`nzlxg` (balance) POSTs through ``api/flow_wire.py``'s own request builders.

The clock is the age of `__Secure-1PSIDTS`: Chrome rewrites its `last_update_utc` in the profile's
cookie file on a browser visit, and nothing in this script changes it.

Each probe
----------
fresh   GET the shell with the saved cookies, then POST `nzlxg` with the `at` it returned
held    POST `nzlxg` with the `at` of the first accepted probe and the same saved cookies
junk    control: POST with a made-up `at`
nocookie control: POST with the held `at` and no cookies

Pre-registered readings (written before run 1)
----------------------------------------------
| Observation | Reading |
|---|---|
| fresh accepted at age A, refused at age B > A, no visit between | the window closed between A and B on this account |
| fresh refused twice in a row | the edge is real, not one lost reply; the run ends |
| held refused while fresh is accepted | the `at` token expires on its own, before the cookies |
| held and fresh refused at the same probe | the cookies are the limit; the `at` has no shorter life in this window |
| held accepted after fresh is refused | an `at` outlives the cookies' power to mint a new one |
| held accepted while `build_changed` is true | the `at` survives a new build label |
| `build_changed` never true | survival across a build label stays unmeasured |
| junk or nocookie answers 200 with a parsed balance | the control fails: that probe settles nothing |
| `rotated` is true | a browser visited the profile: the age restarts, probes on both sides stay valid |
| after the edge, a browser visit, then a fresh probe is accepted | the visit restores the read |
| after the edge, a browser visit, then a fresh probe is refused | the refusal was not the window (sign-out): run VOID |
| no refusal before the stop time | only a lower bound |

Writes ages, statuses, reasons and booleans. Never a cookie, token, build label or balance.

Usage: uv run python scripts/dev/spike_session_window.py PROFILE [--once] [--max-minutes N] [--out FILE]
"""

# ruff: noqa: E501  (the pre-registered readings table is wider than 100 columns)
from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import sys
import time
from contextlib import closing
from datetime import UTC, datetime
from http.cookiejar import CookieJar, DefaultCookiePolicy
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "dev"))

from _spike_common import default_out_path, resolve_profile_dir  # noqa: E402

from gflow_cli.api import flow_wire  # noqa: E402
from gflow_cli.api.dto import CreditsInfo  # noqa: E402
from gflow_cli.api.transports.batchexecute import parse_frames  # noqa: E402
from gflow_cli.auth.cookies import CookieStoreUnreadable, read_cookies_for  # noqa: E402
from gflow_cli.errors import GFlowError  # noqa: E402
from gflow_cli.paths import get_cookies_path  # noqa: E402

CHROME_EPOCH_S = 11_644_473_600
FINE_FROM_MIN = 90  # the 2026-11 runs put the edge past this age
REFUSALS = {"signed_out_shell", "http_401", "redirect", "401"}


def psidts_updated(pdir: Path) -> float:
    """When Chrome last wrote `__Secure-1PSIDTS`, as a Unix time (metadata only)."""
    db = get_cookies_path(pdir).as_posix()
    with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)) as con:
        row = con.execute(
            "select last_update_utc from cookies"
            " where name = '__Secure-1PSIDTS' and host_key = '.google.com'"
        ).fetchone()
    if row is None:
        raise SystemExit("this profile has no __Secure-1PSIDTS: never signed in to Google")
    return row[0] / 1e6 - CHROME_EPOCH_S


async def post(client: httpx.AsyncClient, tokens: Any, headers: dict[str, str]) -> str:
    """Send one `nzlxg` read; "200 parsed", "200 unparsed", the status, or the network error."""
    try:
        reply = await client.send(flow_wire.build_rpc_request("nzlxg", tokens, headers))
    except httpx.RequestError as exc:
        return type(exc).__name__
    if reply.status_code != 200:
        return str(reply.status_code)
    try:
        CreditsInfo.from_nzlxg(next((p for r, p in parse_frames(reply.text) if r == "nzlxg"), None))
    except ValueError:
        return "200 unparsed"
    return "200 parsed"


async def probe(pdir: Path, held: Any) -> tuple[dict[str, Any], Any]:
    row: dict[str, Any] = {"utc": datetime.now(UTC).isoformat(timespec="seconds")}
    try:
        written = psidts_updated(pdir)
        row["age_min"] = round((time.time() - written) / 60, 1)
        row["written_utc"] = datetime.fromtimestamp(written, UTC).isoformat(timespec="seconds")
        cookies = read_cookies_for(pdir)
    except (sqlite3.Error, CookieStoreUnreadable) as exc:
        return row | {"fresh": f"store unreadable ({type(exc).__name__})"}, held
    bare = {"user-agent": flow_wire.user_agent(pdir) or "", "accept-language": "en-US,en;q=0.9"}
    headers = bare | {"cookie": "; ".join(f"{name}={value}" for name, value in cookies)}
    flow_wire.reset_state()  # every probe fetches a new shell
    jar = CookieJar(policy=DefaultCookiePolicy(allowed_domains=[]))  # as flow_wire: keep nothing
    async with httpx.AsyncClient(
        follow_redirects=False, trust_env=False, timeout=20, cookies=jar
    ) as client:
        try:
            fresh = await flow_wire.shell_tokens(client, pdir, headers)
        except flow_wire.WireReadUnavailable as exc:
            row["fresh"] = str(exc.reason)
        except httpx.RequestError as exc:
            row["fresh"] = type(exc).__name__
        except GFlowError as exc:  # 429 or 503: send nothing more, the next probe is minutes away
            return row | {"fresh": f"throttled ({type(exc).__name__})"}, held
        else:
            row["fresh"] = await post(client, fresh, headers)
            row["build_changed"] = held is not None and fresh.bl != held.bl
            if held is None and row["fresh"] == "200 parsed":
                held = fresh
        if held is not None:
            junk = type(held)("junk", held.fsid, held.bl)
            row["held"] = await post(client, held, headers)
            row["junk"] = await post(client, junk, headers)
            row["nocookie"] = await post(client, held, bare)
    return row, held


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("profile")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--max-minutes", type=float, default=170)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if flow_wire.proxy_configured():
        raise SystemExit("a proxy is configured: gflow sends no direct read through one")
    pdir = resolve_profile_dir(args.profile)
    out: Path = args.out or default_out_path("session_window", ".jsonl")
    stop = time.monotonic() + args.max_minutes * 60
    held, refused, age, written = None, 0, 0.0, None
    while True:
        row, held = await probe(pdir, held)
        age = row.get("age_min", age)
        # Compare the write time, not the age: a visit can hide behind a locked store.
        row["rotated"] = written is not None and row.get("written_utc", written) != written
        written = row.get("written_utc", written)
        with out.open("a", encoding="utf-8") as sink:
            sink.write(json.dumps(row) + "\n")
        print(json.dumps(row), flush=True)
        # Only an answer from Flow counts as a refusal, never a lost request or a locked store.
        refused = refused + 1 if row["fresh"] in REFUSALS else 0
        wait_s = 300 if age >= FINE_FROM_MIN or refused else 600
        if args.once or refused == 2 or time.monotonic() + wait_s > stop:
            return
        await asyncio.sleep(wait_s)


if __name__ == "__main__":
    asyncio.run(main())
