"""#1581 ($0): what the Extend prompt box renders after ``@`` when a local ``--ref`` is attached.

Measured 2026-12-19: the first editor listing omitted a successful upload.
Reopening the picker after 60 seconds did not refresh it; reloading the editor
about three seconds later listed the reference and reached the credit-cap refusal.

Runs the real ``video extend`` with ``--max-credits 0`` (refused before any submit) and
dumps the open overlays and the focused element at the moment the picker is committed.

    uv run python scripts/dev/spike_1581_extend_picker.py <project> <media> <ref.png> <profile>
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from gflow_cli.api.transports import _mc_mention, migrated_extend
from gflow_cli.api.transports.migrated_composer import MigratedComposer
from gflow_cli.cli import main

OUT = Path(__file__).parent / "_spike_out" / "1581"

_DUMP_JS = """() => ({
  focused: document.activeElement && document.activeElement.outerHTML.slice(0, 300),
  overlays: [...document.querySelectorAll('.cdk-overlay-container > *')]
    .map(e => e.outerHTML.replace(/ _ng[a-z0-9-]+=""/g, '').slice(0, 6000)),
  promptBox: (document.querySelector('flow-edit-video-prompt-box') || {}).outerHTML
    ?.replace(/ _ng[a-z0-9-]+=""/g, '').slice(0, 4000),
})"""


async def _titles(page: Any) -> list[str]:
    await page.wait_for_timeout(2500)
    found = await page.locator("button.asset-item[role='option'] .asset-title").all_text_contents()
    return [t.strip() for t in found][:8]


async def _probe_lists(page: Any, name: str) -> dict[str, Any]:
    """What the picker lists with no search term, per tab, then for the name after a delay."""
    search = page.locator("flow-add-menu-popover-content input[type='text']").first
    out: dict[str, Any] = {}
    await search.fill("")
    out["all_no_query"] = await _titles(page)
    for icon in ("image", "drive_folder_upload"):
        item = page.locator(f"flow-add-menu-side-nav mat-list-item:has(mat-icon:text-is('{icon}'))")
        await item.first.click()
        out[f"{icon}_no_query"] = await _titles(page)
        await search.fill(name)
        out[f"{icon}_name"] = await _titles(page)
        await search.fill("")
    await page.locator("flow-add-menu-side-nav mat-list-item").first.click()
    older = [t for t in out["all_no_query"] if t != name][:1]
    for label, query in [
        ("stem", name.rsplit(".", 1)[0]),
        ("word", name.split("-")[0]),
        *[("older_full_name", t) for t in older],
    ]:
        await search.fill(query)
        out[f"query_{label}:{query}"] = await _titles(page)
    return out


RPC: list[dict[str, Any]] = []
UPLOADS: list[tuple[str, str]] = []


def _watch(page: Any) -> None:
    """Record, per batchexecute reply, whether it carries the fresh upload's id or name."""
    start = time.monotonic()

    async def on_response(response: Any) -> None:
        if "batchexecute" not in response.url:
            return
        try:
            text = await response.text()
        except Exception:  # noqa: BLE001 - an aborted body
            return
        if any(i in text for i, _ in UPLOADS):
            # Kept for offline parsing of the record that holds the upload (gitignored).
            OUT.mkdir(parents=True, exist_ok=True)
            rpc = parse_qs(urlsplit(response.url).query).get("rpcids", ["x"])[0]
            (OUT / f"reply-{rpc.replace(',', '-')}.txt").write_text(text, encoding="utf-8")
            (OUT / "upload-id.txt").write_text(UPLOADS[-1][0], encoding="utf-8")
        RPC.append(
            {
                "t": round(time.monotonic() - start, 1),
                "rpc": parse_qs(urlsplit(response.url).query).get("rpcids", ["?"])[0],
                "page": urlsplit(page.url).path.rsplit("/", 2)[-2],
                "has_id": any(i in text for i, _ in UPLOADS),
                "has_name": any(n in text for _, n in UPLOADS),
                "bytes": len(text),
            }
        )

    page.on("response", on_response)


def _install() -> None:
    original_upload = MigratedComposer.upload

    async def upload(self: Any, page: Any, project_id: str, path: Path) -> tuple[str, str]:
        _watch(page)
        uploaded = await original_upload(self, page, project_id, path)
        UPLOADS.append(uploaded)
        RPC.append({"t": "uploaded", "name": uploaded[1]})
        return uploaded

    MigratedComposer.upload = upload  # type: ignore[method-assign]
    original_load = migrated_extend._load_source_clip  # noqa: SLF001

    async def load(page: Any, **kwargs: Any) -> Any:
        """Reload the clip editor until its project read carries the fresh upload."""
        clip = await original_load(page, **kwargs)
        start = time.monotonic()
        for attempt in range(1, 13):
            async with page.expect_response(lambda r: "rpcids=Zzl0ze" in r.url) as info:
                await page.reload(wait_until="domcontentloaded")
            listed = UPLOADS[-1][0] in await (await info.value).text()
            RPC.append({"reload": attempt, "s": round(time.monotonic() - start), "listed": listed})
            print(RPC[-1], flush=True)
            if listed:
                break
            await page.wait_for_timeout(15_000)
        return clip

    migrated_extend._load_source_clip = load  # type: ignore[assignment]  # noqa: SLF001
    original = _mc_mention.MentionMixin._commit_requested_upload  # noqa: SLF001
    attempts = 0

    async def spy(page: Any, name: str) -> Any:
        nonlocal attempts
        attempts += 1
        OUT.mkdir(parents=True, exist_ok=True)
        await page.wait_for_timeout(1500)
        state = await page.evaluate(_DUMP_JS)
        (OUT / f"attempt{attempts}.json").write_text(
            json.dumps({"name": name, **state}, indent=1), encoding="utf-8"
        )
        await page.screenshot(path=str(OUT / f"attempt{attempts}.png"))
        if attempts == 1:
            lists = await _probe_lists(page, name)
            RPC.append({"t": "picker_probed"})
            await page.wait_for_timeout(60_000)
            await page.keyboard.press("Escape")
            await page.keyboard.press("Escape")
            box = page.locator("flow-edit-video-prompt-box .ProseMirror")
            await box.click()
            await page.keyboard.press("Control+A")
            await page.keyboard.type("@")
            lists["reopened_after_60s"] = await _titles(page)
            (OUT / "lists.json").write_text(json.dumps(lists, indent=1), encoding="utf-8")
            (OUT / "rpc.json").write_text(json.dumps(RPC, indent=1), encoding="utf-8")
        return await original(page, name)

    _mc_mention.MentionMixin._commit_requested_upload = staticmethod(spy)  # noqa: SLF001


if __name__ == "__main__":
    project, media, ref, profile = sys.argv[1:5]
    _install()
    main(
        [
            "video",
            "extend",
            media,
            "the boat keeps drifting",
            "--project",
            project,
            "--duration",
            "5",
            "--max-credits",
            "0",
            "--ref",
            ref,
            "--profile",
            profile,
            "--yes",
            "--json",
        ]
    )
