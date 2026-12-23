"""Generate one image through an explicitly selected existing Chrome Flow tab."""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from contextlib import nullcontext
from pathlib import Path
from typing import Any, cast

import click

from gflow_cli._cli_helpers import spends_credits
from gflow_cli.chrome_batch_guard import CreditLimitError, RenderGuard, read_credit_quote
from gflow_cli.chrome_devtools_mcp import chrome_session, run_chrome
from gflow_cli.chrome_image_references import (
    Thumbnail,
    attach_image_references,
    verify_image_references,
)
from gflow_cli.cli_chrome_i2v import (
    FlowPage,
    nodes,
    prompt_settings,
    publish_download,
    signed_in,
    unique_node,
)

_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
_CHECK_TIMEOUT_S = 30


def image_downloads(directory: Path) -> dict[str, tuple[int, int]]:
    return {
        path.name: (path.stat().st_size, path.stat().st_mtime_ns)
        for path in directory.iterdir()
        if path.is_file() and path.suffix.lower() in _IMAGE_SUFFIXES
    }


def _image_format(header: bytes) -> str | None:
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if header.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if header.startswith(b"RIFF") and header[8:12] == b"WEBP":
        return ".webp"
    return None


async def copy_new_image(
    directory: Path,
    output: Path,
    baseline: dict[str, tuple[int, int]],
    *,
    timeout: float = 120,
    interval: float = 1,
) -> None:
    """Copy one new completed image without overwriting an existing file."""
    if os.path.lexists(output):
        raise FileExistsError(f"Output already exists: {output}")
    previous: tuple[str, tuple[int, int]] | None = None
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = image_downloads(directory)
        if any(state.get(name) != value for name, value in baseline.items()):
            raise ValueError("An existing image changed; the download is ambiguous.")
        fresh = [(name, stat) for name, stat in state.items() if name not in baseline]
        if len(fresh) > 1:
            raise ValueError("Multiple new image files appeared; the download is ambiguous.")
        pending = any(path.name.endswith(".crdownload") for path in directory.iterdir())
        if fresh and fresh[0] == previous and fresh[0][1][0] > 0 and not pending:
            with (directory / fresh[0][0]).open("rb") as src:
                kind = _image_format(src.read(12))
                suffix = ".jpg" if output.suffix.lower() == ".jpeg" else output.suffix.lower()
                if kind is None or kind != suffix:
                    raise ValueError("Downloaded image format does not match the output extension.")
                src.seek(0)
                publish_download(src, output)
            return
        previous = fresh[0] if fresh else None
        await asyncio.sleep(interval)
    raise TimeoutError("No unique completed image appeared in the downloads directory.")


async def image_tiles(page: FlowPage, tree: dict[str, Any]) -> dict[str, list[str]]:
    """Read only visible image-tile IDs, not image URLs or network traffic."""
    ids = [
        n["id"] for n in nodes(tree) if n.get("role") == "image" and isinstance(n.get("id"), str)
    ]
    if not ids:
        return {}
    script = (
        "(...els) => els.map(el => {const tile=el.closest('flow-image-tile'); "
        "const img=tile && tile.querySelector('img[data-media-id]'); "
        "return img ? img.getAttribute('data-media-id') : null;})"
    )
    result: object = await page.invoke(
        "evaluate_script", args=ids, function=script, dialogAction="dismiss", waitForStableDom=False
    )
    message = cast("dict[str, Any]", result).get("message") if isinstance(result, dict) else None
    match = re.search(r"```json\s*(.*?)\s*```", message, re.S) if isinstance(message, str) else None
    values: object = json.loads(match.group(1)) if match else None
    if not isinstance(values, list):
        raise ValueError("Flow image tiles could not be inspected safely.")
    parsed = cast("list[object]", values)
    if len(parsed) != len(ids):
        raise ValueError("Flow image tiles could not be inspected safely.")
    tiles: dict[str, list[str]] = {}
    for uid, value in zip(ids, parsed, strict=True):
        if value is None:
            continue
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F-]{36}", value):
            raise ValueError("Flow returned an unreadable image tile ID.")
        tiles.setdefault(value.lower(), []).append(uid)
    return tiles


async def configure_image(page: FlowPage, tree: dict[str, Any]) -> None:
    """Select image mode and one output; keep the account's model and aspect settings."""
    await page.click(tree, "button", "Settings trigger")
    for label in ("Image", "x1"):
        tree = await page.snapshot()
        await page.click(tree, "radio", label)
        tree = await page.snapshot()
        selected = [
            n
            for n in nodes(tree)
            if n.get("role") == "radio" and n.get("name") == label and n.get("checked") is True
        ]
        if len(selected) != 1:
            raise ValueError(f"Flow did not confirm the {label!r} setting.")
    await page.click(tree, "button", "Settings trigger")


async def verify_image_settings(
    page: FlowPage, tree: dict[str, Any], *, require_quote: bool = False
) -> int | None:
    """Re-read mode and output count immediately before submission."""
    await page.click(tree, "button", "Settings trigger")
    try:
        tree = await page.snapshot()
        for label in ("Image", "x1"):
            selected = [
                n
                for n in nodes(tree)
                if n.get("role") == "radio" and n.get("name") == label and n.get("checked") is True
            ]
            if len(selected) != 1:
                raise ValueError("Flow image settings changed; no generation was submitted.")
        if require_quote:
            panel = await prompt_settings(page, tree, ("Image", "x1"))
            return read_credit_quote(nodes(panel))
        return None
    finally:
        tree = await page.snapshot()
        await page.click(tree, "button", "Settings trigger")


async def wait_for_image(page: FlowPage, baseline: set[str], timeout: float) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        tree = await page.snapshot()
        current = await image_tiles(page, tree)
        fresh = set(current) - baseline
        if len(fresh) > 1:
            raise ValueError("More than one new image appeared; the result is ambiguous.")
        if fresh:
            candidates = current[next(iter(fresh))]
            if len(candidates) != 1:
                raise ValueError("The new image tile is ambiguous.")
            return candidates[0]
        await asyncio.sleep(2)
    raise TimeoutError("No unique new image appeared before the timeout.")


async def prepare_image(
    page: FlowPage,
    tree: dict[str, Any],
    prompt: str,
    references: tuple[Path, ...],
    guard: RenderGuard | None,
) -> tuple[set[str], list[Thumbnail]]:
    prompt_id = unique_node(tree, "textbox", "What do you want to create?")
    fields = [n for n in nodes(tree) if n.get("id") == prompt_id]
    if len(fields) != 1 or str(fields[0].get("value", "")).strip():
        raise ValueError("The Flow prompt is not empty; clear or save it first.")
    if guard:
        await guard.refresh(page)
        tree = await page.snapshot()
    await configure_image(page, tree)
    tree = await page.snapshot()
    if guard:
        quote = await verify_image_settings(page, tree, require_quote=True)
        assert quote is not None
        guard.check(quote)
        tree = await page.snapshot()
        if not references:
            await verify_image_references(page, tree, [])
    attached = await attach_image_references(page, tree, references) if references else []
    tree = await page.snapshot() if references else tree
    baseline = set(await image_tiles(page, tree))
    prompt_id = unique_node(tree, "textbox", "What do you want to create?")
    await page.invoke("fill", uid=prompt_id, value=prompt)
    return baseline, attached


async def image_submit_button(
    page: FlowPage, account: str, prompt: str, attached: list[Thumbnail], guard: RenderGuard | None
) -> str:
    if guard:
        await guard.refresh(page)
        tree = await page.snapshot()
    else:
        tree = await signed_in(page, account)
    quote = await verify_image_settings(page, tree, require_quote=guard is not None)
    tree = await page.snapshot()
    fields = [
        n
        for n in nodes(tree)
        if n.get("role") == "textbox" and n.get("name") == "What do you want to create?"
    ]
    if len(fields) != 1 or fields[0].get("value") != prompt:
        raise ValueError("Flow did not retain the requested prompt.")
    if attached or guard:
        await verify_image_references(page, tree, attached)
    submit = unique_node(tree, "button", "Start generation")
    if guard:
        assert quote is not None
        guard.submit(quote)
    return submit


async def collect_image(
    page: FlowPage,
    baseline: set[str],
    downloads: Path,
    output: Path,
    timeout: float,
    guard: RenderGuard | None,
) -> None:
    image_uid = await wait_for_image(page, baseline, timeout)
    async with guard.download_lock if guard else nullcontext():
        before = image_downloads(downloads)
        page.allow_detail = True
        await page.invoke("click", uid=image_uid)
        await asyncio.sleep(1)
        tree = await page.snapshot()
        await page.click(tree, "button", "Download media")
        await copy_new_image(downloads, output, before)


async def run_image(  # noqa: PLR0913
    project_url: str,
    page_id: int | None,
    account: str,
    *,
    check: bool,
    prompt: str | None,
    downloads: Path | None,
    output: Path | None,
    timeout: float,
    references: tuple[Path, ...] = (),
    guard: RenderGuard | None = None,
) -> None:
    failure: Exception | None = None
    submitted = False
    page: FlowPage | None = None
    async with chrome_session() as session:
        try:
            page = FlowPage(session, page_id, project_url)
            tree = await signed_in(page, account)
            unique_node(tree, "textbox", "What do you want to create?")
            if check:
                return
            assert prompt is not None and downloads is not None and output is not None
            baseline, attached = await prepare_image(page, tree, prompt, references, guard)
            submit = await image_submit_button(page, account, prompt, attached, guard)
            submitted = True
            await page.invoke("click", uid=submit)
            await collect_image(page, baseline, downloads, output, timeout, guard)
        except Exception as exc:
            failure = exc
        finally:
            if page is not None and page.allow_detail:
                try:
                    await page.invoke(
                        "navigate_page",
                        type="url",
                        url=project_url,
                        handleBeforeUnload="dismiss",
                        timeout=15000,
                    )
                except Exception:
                    if failure is None:
                        failure = ValueError(
                            "Image saved, but the project tab could not be restored."
                        )
    if failure is not None:
        if guard and isinstance(failure, CreditLimitError) and not submitted:
            raise failure
        message = str(failure)
        if submitted:
            message += " Flow may have generated an image and used quota; check before retrying."
        raise ValueError(message) from failure


def validate_image_paths(out_file: Path, references: tuple[Path, ...]) -> None:
    if any(ref.suffix.lower() not in _IMAGE_SUFFIXES for ref in references):
        raise click.UsageError("Reference images must be PNG, JPEG or WebP.")
    if os.path.lexists(out_file):
        raise click.UsageError("Output file already exists.")
    if out_file.suffix.lower() not in _IMAGE_SUFFIXES or not out_file.parent.is_dir():
        raise click.UsageError("Output must be PNG, JPEG or WebP in an existing directory.")


@spends_credits(False)
@click.command("chrome-t2i")
@click.option("--project-url", required=True, help="Exact URL of the open Flow project.")
@click.option("--page-id", type=click.IntRange(min=0), help="Explicit tab ID, if needed.")
@click.option("--account", required=True, help="Expected visible Flow account email.")
@click.option("--check", is_flag=True, help="Check the tab and account without generating.")
@click.option("--prompt", help="Image prompt.")
@click.option(
    "--ref",
    "references",
    type=click.Path(exists=True, dir_okay=False, readable=True, path_type=Path),
    multiple=True,
    help="Local reference image to attach. Repeat for multiple images.",
)
@click.option("--downloads-dir", type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.option("--out-file", type=click.Path(dir_okay=False, path_type=Path))
@click.option("--yes", is_flag=True, help="Confirm that generation may use the account's quota.")
@click.option("--timeout", type=click.FloatRange(min=1), default=600.0, show_default=True)
def chrome_t2i(  # noqa: PLR0913
    project_url: str,
    page_id: int | None,
    account: str,
    check: bool,
    prompt: str | None,
    references: tuple[Path, ...],
    downloads_dir: Path | None,
    out_file: Path | None,
    yes: bool,
    timeout: float,
) -> None:
    """Generate one image using an existing signed-in Chrome project tab."""
    if not re.fullmatch(r"https://flow\.google\.com/project/[0-9a-fA-F-]{36}", project_url):
        raise click.UsageError("Project URL must be an exact flow.google.com project URL.")
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", account):
        raise click.UsageError("--account must be the exact Flow account email.")
    if not check and (
        not prompt or not prompt.strip() or downloads_dir is None or out_file is None
    ):
        raise click.UsageError("Rendering requires --prompt, --downloads-dir and --out-file.")
    if not check and not yes:
        raise click.UsageError("Rendering uses image quota; pass --yes to confirm.")
    if not check and out_file is not None:
        validate_image_paths(out_file, references)
    try:
        operation = run_image(
            project_url,
            page_id,
            account,
            check=check,
            prompt=prompt,
            downloads=downloads_dir,
            output=out_file,
            timeout=timeout,
            references=references,
        )
        run_chrome(asyncio.wait_for(operation, timeout=_CHECK_TIMEOUT_S) if check else operation)
    except TimeoutError as exc:
        raise click.ClickException("Chrome check timed out; check connection approval.") from exc
    except Exception as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo("Flow tab and account are reachable." if check else f"Saved image to {out_file}")
