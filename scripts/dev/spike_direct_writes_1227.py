"""#1227 spike ($0): do project create, rename and upload work as direct batchexecute calls?

No browser. The profile's saved cookies and the app shell's ``at``/``f.sid``/``bl`` are
read exactly as ``src/gflow_cli/api/flow_wire.py`` reads them for ``nzlxg`` (its private
helpers are reused here; ``src`` is not changed and its allow-list is not widened). Each
request copies the frame the app itself sent in the #1226 capture
(``scripts/dev/spike_rpc_map_1226.py``), changing only the title, project id or file:

  jHPbke  ["projects/*", [null, [title]], [null, 22]]          -> [project_id, [title]]
  o8DA4   ["projects/<id>", [title], [["project_title"]], [null, 22]] -> [title]
  maseQ   NOT sent: see below
  QI2zvc  ["projects/<id>"]                                    (delete; cleanup only)
  ngNC2   ["tools/PINHOLE/projects/<id>"]                       -> [id, [title, ...]] (read)
  UpteDb  ["projects/*", 21, null, null, null, null, [1]]       -> project listing (read)
  Zzl0ze  ["projects/<id>", null, null, null, [1]]              -> project records (read)

Order: create -> verify -> rename -> verify -> delete the project (QI2zvc) -> verify it is
gone. Every project made here is titled
``spike1227-*``; cleanup deletes every such project the listing shows, so an ambiguous
create cannot leave one behind. The operator also checks the listing in the browser after.

Pre-registered reading (written before the run), per call:
- HTTP 200, a frame for the id, AND the object read back (create/rename: the title in
  ``ngNC2`` and in the ``UpteDb`` listing; upload: the media id in the project's
  ``Zzl0ze``) -> a direct write tier is possible for that call.
- An error frame or a non-200 -> refused: record the status and the error code/reasons.
- 200 with no frame, or a frame whose object never reads back -> ambiguous: unmeasured.
- ``maseQ``: if the captured app frame carries an opaque token slot (a reCAPTCHA-shaped
  ``<tok:N>`` string), it is NOT sent; the reading is "needs a page-minted token".
- Applied before this script ran: the app's own ``maseQ`` (captured by route-abort in
  #1226, never sent) carries a 2425-char token at ``[0][10][0]``, right after the page
  POSTs ``recaptcha/enterprise/reload``. So the upload is "needs a page-minted token" and
  this script has no upload arm: sending one would mean emulating reCAPTCHA.
- If the delete is not proven (the project still reads back), STOP and report: nothing
  else is created.

Nothing printed holds a cookie, ``at``, full id or signed URL: ids print as 8 chars.

#1808 arm (``--limits``, $0): one project is renamed with ``o8DA4`` to ASCII titles of 100,
255, 256, 1,000 and 10,000 characters, then bisected between the last length kept whole and
the first cut or refused, each read back through ``ngNC2``. At the limit it repeats with astral
emoji and a ZWJ sequence, so a cut title's length is known in code points, UTF-16 units and
UTF-8 bytes. Titles are synthetic (``spike1227-`` then filler); only lengths are printed.
``--keep`` leaves the project for the character-name arm, writing its id under ``OUT``.
``--create-limits`` creates one project per 10,000-code-point title (ASCII, then ending in a
ZWJ sequence) with ``jHPbke``, compares the reply, ``ngNC2`` and ``UpteDb`` titles with the
request, and deletes each project before the next create.

The whole run holds the profile's ``ProfileLease``, so no other gflow process (or Chrome
launch) uses the profile meanwhile.

Usage:
    python scripts/dev/spike_direct_writes_1227.py --profile <profile> [--cleanup-only]
    python scripts/dev/spike_direct_writes_1227.py --profile <profile> --limits [--keep]
    python scripts/dev/spike_direct_writes_1227.py --profile <profile> --create-limits
"""

from __future__ import annotations

import argparse
import asyncio
import json
import secrets
import time
from http.cookiejar import CookieJar, DefaultCookiePolicy
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx

from gflow_cli.api import flow_wire as fw
from gflow_cli.api.transports.batchexecute import parse_frames, rpc_errors
from gflow_cli.config import get_settings
from gflow_cli.profile_lease import ProfileLease

OUT = Path("scripts/dev/_spike_out/1227")
PREFIX = "spike1227-"
# astral: 1 code point, 2 UTF-16 units, 4 bytes; ZWJ (woman technologist): 3 cp, 5 units
ASTRAL, ZWJ = "\U0001f600", "\U0001f469" + chr(0x200D) + "\U0001f4bb"


class Wire:
    def __init__(self, client: httpx.AsyncClient, tokens: Any, headers: dict[str, str]) -> None:
        self.client, self.tokens, self.headers = client, tokens, headers
        self.reqid = 1000 + secrets.randbelow(9000)

    async def call(self, rpcid: str, inner: Any, source_path: str = "/") -> dict[str, Any]:
        self.reqid += 100_000
        query = {"rpcids": rpcid, "source-path": source_path, "bl": self.tokens.bl}
        query |= {"f.sid": self.tokens.fsid, "hl": "en", "_reqid": str(self.reqid), "rt": "c"}
        freq = json.dumps([[[rpcid, json.dumps(inner), None, "generic"]]])
        body = urlencode({"f.req": freq, "at": self.tokens.at})
        started = time.perf_counter()
        response = await self.client.post(
            f"{fw._BATCHEXECUTE}?{urlencode({k: v for k, v in query.items() if v})}",  # noqa: SLF001
            content=body,
            headers={
                **self.headers,
                "content-type": "application/x-www-form-urlencoded;charset=UTF-8",
                "x-same-domain": "1",
                "origin": fw._ORIGIN,  # noqa: SLF001
                "referer": f"{fw._ORIGIN}{source_path}",  # noqa: SLF001
                "sec-fetch-site": "same-origin",
                "sec-fetch-mode": "cors",
                "sec-fetch-dest": "empty",
            },
        )
        text = response.text
        frames = [p for rid, p in parse_frames(text) if rid == rpcid]
        errors = [[e.code, list(e.reasons)] for e in rpc_errors(text) if e.rpcid == rpcid]
        return {
            "elapsed_s": round(time.perf_counter() - started, 3),
            # Names only (#1798): the values carry the cookie and nothing here prints them.
            "request_header_names": sorted(response.request.headers.keys()),
            "query_names": sorted(response.request.url.params.keys()),
            "status": response.status_code,
            "frame": frames[0] if frames else None,
            "has_frame": bool(frames),
            "errors": errors,
        }


def short(value: Any) -> str:
    return str(value)[:8] if value else "-"


def report(name: str, r: dict[str, Any], **extra: Any) -> None:
    line = {
        "call": name,
        "status": r["status"],
        "has_frame": r["has_frame"],
        "errors": r["errors"],
        **extra,
    }
    print(json.dumps(line))
    with (OUT / "result.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(line) + "\n")


async def listing(w: Wire) -> list[tuple[str, str]]:
    r = await w.call("UpteDb", ["projects/*", 21, None, None, None, None, [1]])
    stop_if_throttled(r)
    if r["status"] != 200 or r["errors"] or not r["has_frame"]:
        raise SystemExit("project listing failed: cleanup cannot be verified")
    rows = (r["frame"] or [[]])[0] or []
    return [(row[0], (row[1] or [""])[0]) for row in rows if isinstance(row, list)]


async def title_of(w: Wire, pid: str) -> tuple[dict[str, Any], str | None]:
    r = await w.call("ngNC2", [f"tools/PINHOLE/projects/{pid}"], f"/project/{pid}")
    frame = r["frame"]
    return r, (frame[1][0] if isinstance(frame, list) and len(frame) > 1 and frame[1] else None)


async def create(w: Wire, title: str) -> tuple[dict[str, Any], str | None, str | None]:
    """``jHPbke``: the raw result, the new project id and the title in the reply."""
    r = await w.call("jHPbke", ["projects/*", [None, [title]], [None, 22]])
    frame = r["frame"] if isinstance(r["frame"], list) else []
    pid = frame[0] if frame else None
    reply = frame[1][0] if len(frame) > 1 and frame[1] else None
    return r, pid, reply


async def rename(w: Wire, pid: str, title: str) -> tuple[dict[str, Any], str | None]:
    """``o8DA4``: the raw result and the title in the reply."""
    r = await w.call(
        "o8DA4",
        [f"projects/{pid}", [title], [["project_title"]], [None, 22]],
        f"/project/{pid}",
    )
    reply = r["frame"][0] if isinstance(r["frame"], list) and r["frame"] else None
    return r, reply


async def delete_project(w: Wire, pid: str) -> bool:
    """Delete one known project; proven only if ``ngNC2`` no longer returns its title."""
    r = await w.call("QI2zvc", [f"projects/{pid}"])
    report("QI2zvc delete", r, project=short(pid), reply=str(r["frame"])[:40])
    read, still = await title_of(w, pid)
    print(
        json.dumps(
            {
                "after_delete": short(pid),
                "ngNC2_status": read["status"],
                "ngNC2_errors": read["errors"],
                "ngNC2_title": still is not None,
            }
        )
    )
    absent = bool(read["errors"]) and all(code == 5 for code, _ in read["errors"])
    return (
        r["status"] == 200
        and not r["errors"]
        and read["status"] == 200
        and absent
        and still is None
    )


async def delete_all_spike_projects(w: Wire) -> bool:
    gone = True
    for pid, title in await listing(w):
        if title.startswith(PREFIX):
            deleted = await delete_project(w, pid)
            in_list = any(p == pid for p, _ in await listing(w))
            print(json.dumps({"after_delete": short(pid), "in_UpteDb": in_list}))
            gone = gone and deleted and not in_list
    return gone


def units(text: str) -> dict[str, int]:
    """A title's length in each unit Flow could be counting."""
    return {
        "cp": len(text),
        "utf16": len(text.encode("utf-16-le")) // 2,
        "utf8": len(text.encode("utf-8")),
    }


def filler(length: int, tail: str = "") -> str:
    """``PREFIX`` + ASCII filler + ``tail``, ``length`` code points in all."""
    assert length >= len(PREFIX) + len(tail)
    return PREFIX + "x" * (length - len(PREFIX) - len(tail)) + tail


def stop_if_throttled(r: dict[str, Any]) -> None:
    if r["status"] == 429 or "UNUSUAL" in json.dumps(r["errors"]).upper():
        raise SystemExit("rate limited or unusual activity: stopping")


async def probe(w: Wire, pid: str, title: str, label: str, before: str) -> tuple[str, str | None]:
    """Rename to ``title``, read it back and classify it; also returns the stored title."""
    await asyncio.sleep(1.5)
    r, reply = await rename(w, pid, title)
    read, stored = await title_of(w, pid)
    stop_if_throttled(r)
    stop_if_throttled(read)
    if read["status"] != 200 or read["errors"] or stored is None:
        raise SystemExit("title read-back failed: stopping without changing the boundary")
    if r["errors"] or r["status"] != 200:
        outcome = "refused"
    elif stored == title:
        outcome = "whole"
    elif stored == before:
        outcome = "unchanged"
    else:
        outcome = "cut"
    report(
        "o8DA4 limit",
        r,
        label=label,
        sent=units(title),
        outcome=outcome,
        stored=None if stored is None else units(stored),
        stored_is_prefix=None if stored is None else title.startswith(stored),
        reply=None if reply is None else units(reply),
        reply_match=reply == title,
    )
    return outcome, stored


async def measure_limits(w: Wire, pid: str, current: str) -> None:
    async def whole(title: str, label: str) -> bool:
        nonlocal current
        outcome, stored = await probe(w, pid, title, label, current)
        if outcome == "unreadable":
            raise SystemExit("stored title unreadable: stopping")
        current = stored if stored is not None else current
        return outcome == "whole"

    lo, hi = 0, None
    for n in (100, 255, 256, 1_000, 10_000):
        if await whole(filler(n), f"ascii-{n}"):
            lo = n
        else:
            hi = n
            break
    if hi is not None and lo < len(PREFIX):
        if await whole(filler(len(PREFIX)), f"minimum-{len(PREFIX)}"):
            lo = len(PREFIX)
        else:
            print(json.dumps({"limit": f"below supported probe size ({len(PREFIX)} code points)"}))
            return
    if hi is None:
        print(json.dumps({"limit": "none observed up to 10,000"}))
        # no bisect; the Unicode cases below then show only how emoji and ZWJ round-trip
    while hi is not None and hi - lo > 1:
        mid = (lo + hi) // 2
        if await whole(filler(mid), f"bisect-{mid}"):
            lo = mid
        else:
            hi = mid
    if hi is not None:
        print(json.dumps({"ascii_whole_max": lo, "ascii_first_not_whole": hi}))
    if lo < len(PREFIX) + 20:
        return  # too short for the Unicode cases below
    cases = {
        # lo code points, 10 astral: whole -> code points; cut -> UTF-16 units or bytes
        "astral-cp-at-limit": filler(lo, ASTRAL * 10),
        # lo UTF-16 units (lo-10 code points): whole under either; cut -> bytes
        "astral-utf16-at-limit": filler(lo - 10, ASTRAL * 10),
        # a ZWJ sequence ending at lo-1 code points but lo+1 UTF-16 units: a cut splits it
        "zwj-straddling-limit": filler(lo - 1, ZWJ),
        # lo code points, lo+2 units, ending in the ZWJ sequence
        "zwj-within-limit": filler(lo, ZWJ),
    }
    for label, title in cases.items():
        await whole(title, label)


async def measure_create_limits(w: Wire) -> None:
    for label, title in (("ascii", filler(10_000)), ("zwj", filler(10_000, ZWJ))):
        await asyncio.sleep(1.5)
        pid = None
        try:
            r, pid, reply = await create(w, title)
            stored = (await title_of(w, pid))[1] if pid else None
            listed = next((t for p, t in await listing(w) if p == pid), None)
            report(
                "jHPbke limit",
                r,
                label=label,
                project=short(pid),
                sent=units(title),
                reply=None if reply is None else units(reply),
                reply_match=reply == title,
                ngNC2=None if stored is None else units(stored),
                ngNC2_match=stored == title,
                UpteDb=None if listed is None else units(listed),
                UpteDb_match=listed == title,
            )
            stop_if_throttled(r)
        finally:
            # No id means an ambiguous create: fall back to the listing sweep.
            ok = await (delete_project(w, pid) if pid else delete_all_spike_projects(w))
            print(json.dumps({"cleanup_ok": ok}))
            if not ok:
                raise SystemExit("delete not proven: stopping")


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", required=True)
    ap.add_argument("--cleanup-only", action="store_true")
    ap.add_argument("--limits", action="store_true", help="#1808: measure the title limit")
    ap.add_argument("--keep", action="store_true", help="leave the project; id goes to OUT")
    ap.add_argument("--create-limits", action="store_true", help="#1808: long titles on create")
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    profile_dir = get_settings().profile_subdir(a.profile)
    async with ProfileLease(profile_dir):
        await run(a, profile_dir)


async def run(a: argparse.Namespace, profile_dir: Path) -> None:
    ua = fw._user_agent(profile_dir)  # noqa: SLF001
    # One kept id per profile: a second profile must not overwrite the first one's id.
    kept_path = OUT / f"kept_project_id_{profile_dir.name}.txt"
    cookies = fw.read_cookies_for(profile_dir)
    assert ua and cookies, "no UA or cookies for this profile"
    headers = {
        "user-agent": ua,
        "accept-language": "en-US,en;q=0.9",
        "cookie": "; ".join(f"{n}={v}" for n, v in cookies),
    }
    async with httpx.AsyncClient(
        follow_redirects=False,
        trust_env=False,
        timeout=httpx.Timeout(60, connect=5),
        cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=[])),
    ) as client:
        tokens = await fw._shell_tokens(client, profile_dir, headers)  # noqa: SLF001
        w = Wire(client, tokens, headers)
        before = await listing(w)
        print(
            json.dumps(
                {
                    "listing_before": len(before),
                    "spike_before": sum(t.startswith(PREFIX) for _, t in before),
                }
            )
        )
        if a.cleanup_only:
            kept_id_file = kept_path
            kept_id = (
                kept_id_file.read_text(encoding="utf-8").strip() if kept_id_file.exists() else ""
            )
            kept_ok = await delete_project(w, kept_id) if kept_id else True
            ok = kept_ok and await delete_all_spike_projects(w)
            if ok and kept_id_file.exists():
                kept_id_file.unlink()
            print(json.dumps({"cleanup_ok": ok}))
            return

        if a.create_limits:
            await measure_create_limits(w)
            return

        # Cleanup runs however the create-to-rename flow ends, so no spike project is left.
        pid = None
        try:
            title = f"{PREFIX}{secrets.token_hex(3)}"
            r, pid, _ = await create(w, title)
            if pid and a.keep:
                kept_path.write_text(pid, encoding="utf-8")
            _, read_title = await title_of(w, pid) if pid else (None, None)
            listed = any(p == pid and t == title for p, t in await listing(w))
            report(
                "jHPbke create",
                r,
                project=short(pid),
                ngNC2_title_match=read_title == title,
                in_UpteDb=listed,
            )
            if not pid:
                return
            if a.limits:
                await measure_limits(w, pid, title)
                if a.keep:
                    print(json.dumps({"kept": short(pid)}))
                return

            new_title = f"{title}-renamed"
            r, reply = await rename(w, pid, new_title)
            _, read_title = await title_of(w, pid)
            listed = any(p == pid and t == new_title for p, t in await listing(w))
            report(
                "o8DA4 rename",
                r,
                reply_title_match=reply == new_title,
                ngNC2_title_match=read_title == new_title,
                in_UpteDb=listed,
            )
        finally:
            if not a.keep:
                # --limits knows its id, so it does not depend on page 1 of the listing.
                ok = await (
                    delete_project(w, pid) if a.limits and pid else delete_all_spike_projects(w)
                )
                print(json.dumps({"cleanup_ok": ok}))


if __name__ == "__main__":
    asyncio.run(main())
