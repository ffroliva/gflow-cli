"""Attach local references through the selected Flow tab's media picker."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, cast

from gflow_cli.cli_chrome_i2v import FlowPage, asset_option, nodes, unique_node

# Flow may use different signed URLs for the same media. Strip their query
# strings only when the path itself carries a media UUID.
_THUMBNAILS = """(el) => {
    const root = SELECT_ROOT;
    if (!root) return null;
    return Array.from(root.querySelectorAll('img')).map(img => {
        const src = img.currentSrc || img.getAttribute('src');
        const url = src && new URL(src, location.href);
        let assetUrl = '';
        if (url && url.protocol === 'https:') {
            const hasMediaId = /[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}/i.test(url.pathname);
            assetUrl = hasMediaId ? url.origin + url.pathname : url.href;
        }
        return [img.alt || '', img.getAttribute('data-media-id') || '', assetUrl];
    });
}"""
_PROMPT = "What do you want to create?"
_PICKER = "Asset list"
_ATTACH = "Add ingredients to the prompt box"

Thumbnail = tuple[str, str, str]


async def _thumbnails(page: FlowPage, uid: str, root: str) -> list[Thumbnail]:
    result: object = await page.invoke(
        "evaluate_script",
        args=[uid],
        function=_THUMBNAILS.replace("SELECT_ROOT", root),
        dialogAction="dismiss",
        waitForStableDom=False,
    )
    message = cast("dict[str, object]", result).get("message") if isinstance(result, dict) else None
    match = re.search(r"```json\s*(.*?)\s*```", message, re.S) if isinstance(message, str) else None
    values: object = json.loads(match.group(1)) if match else None
    if not isinstance(values, list):
        raise ValueError("Flow reference thumbnails could not be inspected.")
    thumbnails: list[Thumbnail] = []
    for item in cast("list[object]", values):
        if not isinstance(item, list):
            raise ValueError("Flow returned an unreadable reference thumbnail.")
        fields = cast("list[object]", item)
        if len(fields) != 3 or not all(isinstance(part, str) for part in fields):
            raise ValueError("Flow returned an unreadable reference thumbnail.")
        name, media_id, url = cast("list[str]", fields)
        thumbnails.append((name, media_id, url))
    return thumbnails


async def verify_image_references(
    page: FlowPage, tree: dict[str, Any], expected: list[Thumbnail]
) -> None:
    uid = unique_node(tree, "textbox", _PROMPT)
    actual = await _thumbnails(page, uid, "el.closest('flow-base-prompt-box')")
    remaining = list(actual)
    for name, media_id, url in expected:
        matches = [
            thumb
            for thumb in remaining
            if thumb[0] == name or (media_id and thumb[1] == media_id) or (url and thumb[2] == url)
        ]
        if len(matches) != 1:
            raise ValueError("Flow did not retain the requested reference images.")
        remaining.remove(matches[0])
    if remaining:
        raise ValueError("Flow has unexpected images in the prompt box; clear them first.")


async def _wait_for_uploaded_option(page: FlowPage, filename: str) -> tuple[str, Thumbnail]:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        uid = asset_option(await page.snapshot(), filename)
        if uid is not None:
            images = await _thumbnails(page, uid, "el")
            exact = [image for image in images if image[0] == filename]
            if len(exact) == 1 and (exact[0][1] or exact[0][2]):
                return uid, exact[0]
        await asyncio.sleep(0.5)
    raise TimeoutError("The uploaded reference did not appear in Flow's media picker.")


async def attach_image_references(
    page: FlowPage, tree: dict[str, Any], references: tuple[Path, ...]
) -> list[Thumbnail]:
    attached: list[Thumbnail] = []
    await verify_image_references(page, tree, attached)
    with tempfile.TemporaryDirectory(prefix="gflow-reference-") as directory:
        for reference in references:
            staged = Path(directory) / f"gflow-{uuid.uuid4().hex}{reference.suffix.lower()}"
            shutil.copyfile(reference, staged)
            await page.click(tree, "button", _ATTACH)
            tree = await page.snapshot()
            unique_node(tree, "listbox", _PICKER)
            upload = unique_node(tree, "button", "Upload media")
            await page.invoke("upload_file", uid=upload, filePaths=[str(staged)])
            uid, thumbnail = await _wait_for_uploaded_option(page, staged.name)
            await page.invoke("click", uid=uid)
            tree = await page.snapshot()
            if any(n.get("role") == "listbox" and n.get("name") == _PICKER for n in nodes(tree)):
                await page.click(tree, "button", "Add to prompt")
                tree = await page.snapshot()
            attached.append(thumbnail)
            await verify_image_references(page, tree, attached)
    return attached
