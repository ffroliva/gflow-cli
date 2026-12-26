"""``chrome-i2v --rpc``: argument rules and the bounded run of one in-tab image-to-video clip."""

from __future__ import annotations

import asyncio
import os
from typing import TYPE_CHECKING

import click

from gflow_cli.api.transports.migrated_tab_video import AFTER_SEND
from gflow_cli.chrome_rpc_image import rpc_generate_image, rpc_generate_video
from gflow_cli.cli_existing_chrome import validate_endpoint

if TYPE_CHECKING:
    from pathlib import Path

_CHECK_TIMEOUT_S = 30


def _validated(  # noqa: PLR0913
    endpoint: str | None,
    rpc: bool,
    page_id: int | None,
    check: bool,
    frame: Path | None,
    prompt: str | None,
    out_file: Path | None,
    ui_only: tuple[object, ...],
    yes: bool,
) -> str:
    if not rpc:
        raise click.UsageError("chrome-i2v accepts --endpoint only together with --rpc.")
    if endpoint is None:
        raise click.UsageError("--rpc requires --endpoint.")
    if page_id is not None:
        raise click.UsageError(
            "--rpc selects the tab by --project-url; keep one tab of that project open "
            "instead of passing --page-id."
        )
    if any(value is not None for value in ui_only):
        raise click.UsageError(
            "--rpc sends Veo 3.1 Lite, portrait, default length, and downloads in the browser: "
            "drop --downloads-dir, --model-label, --aspect-label and --max-credits."
        )
    try:
        endpoint = validate_endpoint(endpoint)
    except ValueError as exc:
        raise click.UsageError(str(exc)) from exc
    if check:
        return endpoint
    _validate_render(frame, prompt, out_file, yes)
    return endpoint


def _validate_render(
    frame: Path | None, prompt: str | None, out_file: Path | None, yes: bool
) -> None:
    if frame is None or not prompt or not prompt.strip() or out_file is None:
        raise click.UsageError(
            "Rendering with --rpc requires --initial-frame, --prompt, --out-file."
        )
    if not yes:
        raise click.UsageError("Rendering spends Veo credits; pass --yes to confirm.")
    if os.path.lexists(out_file):
        raise click.UsageError("Output file already exists.")
    if out_file.suffix.lower() != ".mp4" or not out_file.parent.is_dir():
        raise click.UsageError("Output must be an MP4 in an existing directory.")


def run_rpc_video(  # noqa: PLR0913
    *,
    endpoint: str | None,
    rpc: bool,
    page_id: int | None,
    project_url: str,
    account: str,
    check: bool,
    frame: Path | None,
    prompt: str | None,
    out_file: Path | None,
    ui_only: tuple[object, ...],
    yes: bool,
    timeout: float,
) -> None:
    endpoint = _validated(endpoint, rpc, page_id, check, frame, prompt, out_file, ui_only, yes)
    if check:
        operation = rpc_generate_image(
            endpoint=endpoint, project_url=project_url, account=account, check=True
        )
        limit: float = _CHECK_TIMEOUT_S
    else:
        assert frame is not None and prompt is not None and out_file is not None
        operation = rpc_generate_video(
            endpoint=endpoint,
            project_url=project_url,
            account=account,
            prompt=prompt,
            frame=frame,
            output=out_file,
            poll_timeout_s=timeout,
        )
        limit = timeout + 120  # the poll's own bound, plus the upload and the download
    try:
        asyncio.run(asyncio.wait_for(operation, timeout=limit))
    except TimeoutError as exc:
        after = "Nothing was generated." if check else AFTER_SEND
        raise click.ClickException(f"Timed out after {limit:g}s. {after}") from exc
    except Exception as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo("Flow tab and account are reachable." if check else f"Saved video to {out_file}")
