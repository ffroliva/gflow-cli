r"""How does flow.google.com's character editor generate a face from a prompt? (#1587)

``gflow character create --face-prompt`` exits 7 on an account served flow.google.com:
its first step is the labs tRPC ``flow.createEntity``, which that host now answers with
"Flow RPCs have been deprecated and disabled". The file-built path (#639) shows the
migrated editor creates the entity itself (``C4BZMd``) on the draft page
(``/project/<id>/character``) when the first image arrives. This spike asks whether a
prompt-generated portrait does the same, and over which rpcids.

Two modes, run in order:

* ``--inventory`` (free): open the draft page, record the prompt editor, every button's
  icon ligature and its nearest ``flow-*`` component, before and after typing a prompt.
* ``--generate`` (image quota, zero credits): type the prompt, click the button whose
  ligature is ``--submit-ligature`` inside ``--submit-scope``, record every batchexecute
  rpcid (request head and reply head) for ``--watch-s`` seconds and the page URL, then
  read the project (``Zzl0ze``) for the new character's workflow ids. The character is
  moved to Flow's Trash unless ``--keep``.

Pre-registered readings (written before the first run):

- ``C4BZMd`` then ``ogiZ0b``, the URL moves to ``/character/<entity>`` and the read shows
  one workflow: the draft creates the entity from a prompt, so a port can reuse the file
  path's create/read/fill steps.
- ``ogiZ0b`` only, no new character in the read: the generation is not bound to an entity
  on the draft page; a port needs another create gesture.
- No generation rpc at all: the click missed (evidence about the selector, not the
  feature); rerun the inventory.
- A labs tRPC or aisandbox call refused: the editor still depends on the retired route.

Usage (``--inventory`` first, then ``--generate``)::

    python <this script> --profile <p> --project <id> --inventory
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gflow_cli.api.transports import migrated_character  # noqa: E402
from gflow_cli.api.transports._mc_editor_gate import clear_overlays  # noqa: E402

from _spike_common import (  # noqa: E402, isort: skip
    build_client,
    default_out_path,
    resolve_profile_dir,
    step,
)

_PROMPT = "a calm studio portrait of a middle-aged man with short grey hair, neutral background"

_INVENTORY_JS = r"""
() => {
  const near = (el) => {
    let n = el;
    while (n && n !== document.body) {
      const t = n.tagName.toLowerCase();
      if (t.startsWith('flow-')) return t;
      n = n.parentElement;
    }
    return null;
  };
  const buttons = [...document.querySelectorAll('button, [role=button]')].map((b) => {
    const icon = b.querySelector('mat-icon, i.google-symbols');
    const r = b.getBoundingClientRect();
    return {
      ligature: icon ? icon.textContent.trim() : null,
      component: near(b),
      disabled: b.disabled || b.getAttribute('aria-disabled') === 'true',
      visible: r.width > 0 && r.height > 0,
      cls: (b.className && b.className.baseVal === undefined ? b.className : '').slice(0, 80),
    };
  }).filter((b) => b.visible);
  const editorNodes = document.querySelectorAll('.ProseMirror, [contenteditable=true]');
  const editors = [...editorNodes].map((e) => ({
    component: near(e),
    cls: String(e.className).slice(0, 80),
    text: (e.textContent || '').slice(0, 60),
  }));
  const comps = {};
  document.querySelectorAll('*').forEach((e) => {
    const t = e.tagName.toLowerCase();
    if (t.startsWith('flow-')) comps[t] = (comps[t] || 0) + 1;
  });
  return {url: location.href, editors, buttons, components: comps};
}
"""


def _rpcids(url: str) -> list[str]:
    if "batchexecute" not in url or "rpcids=" not in url:
        return []
    return [p for p in unquote(url.split("rpcids=", 1)[1].split("&", 1)[0]).split(",") if p]


async def _inventory(page: Any) -> dict[str, Any]:
    return await page.evaluate(_INVENTORY_JS)


async def _main(args: argparse.Namespace) -> int:
    profile_dir = resolve_profile_dir(args.profile)
    findings: dict[str, Any] = {
        "project": args.project,
        "mode": "generate" if args.generate else "inventory",
    }
    out = default_out_path("migrated_character_face_prompt")
    async with build_client(profile_dir, headless=args.headless) as client:
        page = await client._checkout_page()  # noqa: SLF001 - spike drives the real page
        calls: list[dict[str, Any]] = []
        t0 = time.monotonic()

        def _on_request(req: Any) -> None:
            url = req.url
            host = urlsplit(url).netloc
            if "batchexecute" in url or "aisandbox" in host or "/trpc/" in url:
                calls.append(
                    {
                        "t": round(time.monotonic() - t0, 1),
                        "dir": "req",
                        "host": host,
                        "rpcids": _rpcids(url),
                        "path": urlsplit(url).path[-60:],
                        "body": (req.post_data or "")[:600],
                    }
                )

        async def _on_response(resp: Any) -> None:
            url = resp.url
            host = urlsplit(url).netloc
            if not ("batchexecute" in url or "aisandbox" in host or "/trpc/" in url):
                return
            try:
                body = await resp.text()
            except Exception:  # noqa: BLE001 - streamed or consumed body
                body = ""
            calls.append(
                {
                    "t": round(time.monotonic() - t0, 1),
                    "dir": "resp",
                    "status": resp.status,
                    "host": host,
                    "rpcids": _rpcids(url),
                    "path": urlsplit(url).path[-60:],
                    "len": len(body),
                    "head": body[:900],
                }
            )

        page.on("request", _on_request)
        page.on("response", lambda r: asyncio.create_task(_on_response(r)))
        try:
            known = {
                c.entity_id
                for c in (await migrated_character.read_project(page, args.project)).characters
            }
            findings["characters_before"] = len(known)
            await page.goto(
                migrated_character.DRAFT_URL.format(project_id=args.project),
                wait_until="domcontentloaded",
                timeout=45_000,
            )
            await page.wait_for_timeout(8000)
            await clear_overlays(page)
            findings["before_typing"] = await _inventory(page)
            step("draft", f"url={page.url} editors={len(findings['before_typing']['editors'])}")
            editor = page.locator(".ProseMirror[contenteditable='true']").first
            await editor.click()
            await page.keyboard.type(_PROMPT, delay=15)
            await page.wait_for_timeout(1500)
            findings["after_typing"] = await _inventory(page)
            for b in findings["after_typing"]["buttons"]:
                step("button", f"{b['ligature']!r:28} in {b['component']} disabled={b['disabled']}")
            if args.generate:
                scope = page.locator(args.submit_scope)
                button = scope.locator(
                    f"button:has(mat-icon:text-is('{args.submit_ligature}'))"
                ).first
                calls.clear()
                t0 = time.monotonic()
                await button.click()
                step("click", f"{args.submit_ligature} in {args.submit_scope}")
                urls: list[str] = []
                deadline = time.monotonic() + args.watch_s
                while time.monotonic() < deadline:
                    if not urls or urls[-1] != page.url:
                        urls.append(page.url)
                    await asyncio.sleep(1)
                findings["urls"] = urls
                findings["after_generate"] = await _inventory(page)
                read = await migrated_character.read_project(page, args.project)
                new = [c for c in read.characters if c.entity_id not in known]
                findings["new_characters"] = [
                    {
                        "entity_id": c.entity_id,
                        "name": c.display_name,
                        "workflow_ids": list(c.workflow_ids or ()),
                    }
                    for c in new
                ]
                step("read", f"new characters: {findings['new_characters']}")
                if new and not args.keep:
                    for c in new:
                        await migrated_character.trash_character(page, args.project, c.entity_id)
                        step("cleanup", f"trashed {c.entity_id}")
        finally:
            findings["calls"] = calls
            for c in calls:
                if c["rpcids"] or c["dir"] == "resp" and c.get("status", 200) >= 400:
                    step(
                        c["dir"],
                        f"t={c['t']} {c['host']} {c['rpcids'] or c['path']} {c.get('status', '')}",
                    )
            out.write_text(json.dumps(findings, indent=2, ensure_ascii=False), encoding="utf-8")
            step("wrote", str(out))
            client._checkin_page(page)  # noqa: SLF001
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--profile", required=True)
    ap.add_argument("--project", required=True)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--inventory", action="store_true")
    mode.add_argument("--generate", action="store_true")
    ap.add_argument("--submit-ligature", default="arrow_forward")
    ap.add_argument("--submit-scope", default="body")
    ap.add_argument("--watch-s", type=float, default=150.0)
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--headless", action="store_true")
    raise SystemExit(asyncio.run(_main(ap.parse_args())))
