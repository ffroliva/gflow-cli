"""MCP tool ``gflow_movie_run`` (#1459): run a movie manifest, resumable by run id.

The manifest is either a file under the output directory (``manifest_path``) or inline
TOML with a caller-chosen ``run_id``, written to ``<out>/movies/<run_id>/movie.toml``. Its
state, handoff and result files sit beside it, so a repeated call resumes from the state
instead of billing again. Every path the run reads or writes is confined to the output
directory; what flow.google.com cannot drive yet is refused before any browser starts.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path, PureWindowsPath
from typing import Annotated, Any

from pydantic import Field

from gflow_cli.config import get_settings
from gflow_cli.errors import ConfigurationError
from gflow_cli.mcp import tools as common
from gflow_cli.mcp.generation_params import BrowserVisibilityParam
from gflow_cli.mcp.server import server
from gflow_cli.movie_manifest import MovieManifest
from gflow_cli.paths import resolve_batch_output_dir
from gflow_cli.services.movie_run import run_lock, uses_cards_or_face_prompts

_TITLE = "Invalid Movie Run"
_RUN_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")
_WINDOWS_DEVICE = re.compile(r"(?i)CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9]")
#: An inline manifest above this is refused; a 100-scene manifest is about 20 KB.
MAX_MANIFEST_BYTES = 64 * 1024
_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"})

_DESCRIPTION = (
    "Run a multi-scene movie manifest (the `gflow movie run` pipeline): one video generation "
    "per scene, so it SPENDS CREDITS for every scene it generates. Pass exactly one of "
    "manifest_path (a movie.toml under the output directory) or manifest_toml (the manifest "
    "as text, with a run_id). A repeated call with the same manifest or run_id resumes: "
    "scenes already delivered are skipped, and a scene Flow billed whose clip is not on disk "
    "is downloaded without a new generation. A scene whose prompt changed is generated (and "
    "billed) again and listed in `regenerated`. max_credits (or GFLOW_CLI_MAX_CREDITS) is "
    "required and caps the whole run. Instruction cards replace the project's card set. On "
    "an account served flow.google.com, gflow cannot drive instruction cards or face-prompt "
    "characters yet, so those manifests are refused. A finished run is `completed`, with "
    "`partial` true when some scenes are not on disk, "
    "and each scene reports ok, billed_not_downloaded (fetch it with gflow_download_media or "
    "call again), failed or not_started. One run holds the profile until it ends. "
    "manifest_path, out_dir and the manifest's output_dir must be inside the configured "
    "output directory."
)


def _bad(detail: str) -> dict[str, Any]:
    return common._bad_param(_TITLE, detail)  # pyright: ignore[reportPrivateUsage]


def _confine(value: str) -> Path:
    """``value`` under the output directory; a UNC or device path is refused before any
    filesystem call, so Windows never opens an SMB connection for it."""
    if value.startswith(("\\\\", "//")) or PureWindowsPath(value).drive.startswith("\\\\"):
        raise ValueError(f"{value!r} is a network path; use a path under the output directory.")
    return common._confine_to_output_dir(value)  # pyright: ignore[reportPrivateUsage]


def _has_display() -> bool:
    return sys.platform in ("win32", "darwin") or bool(
        os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    )


def _refusal(manifest: MovieManifest, flow_host: str) -> str | None:
    """Why this manifest cannot run over MCP here, or None."""
    for card in manifest.instructions + tuple(
        c for s in manifest.scenes if s.instructions for c in s.instructions.card
    ):
        for ref in card.ref:
            if Path(ref).suffix.lower() in _IMAGE_SUFFIXES or any(ch in ref for ch in "/\\:"):
                return (
                    f"Instruction card {card.title!r} references the file {ref!r}. Over MCP, "
                    "card references must be Flow media ids or character names."
                )
    if flow_host != "labs.google" and uses_cards_or_face_prompts(manifest):
        return (
            "This manifest has instruction cards or face-prompt characters. On an account "
            "served flow.google.com, gflow cannot drive instruction cards or face-prompt "
            "characters yet (#639, #1587). Remove them, or describe characters in text."
        )
    plain = not (manifest.characters or any(s.characters for s in manifest.scenes))
    if not plain and not _has_display():
        return (
            "This manifest names characters, which needs a headed browser, and this server "
            "has no display; browser_visibility cannot make that surface headless. Run a "
            "plain manifest (no characters) here, or run this one where a display is available."
        )
    return None


def _input_problem(
    manifest_path: str | None, manifest_toml: str | None, run_id: str | None, cap: int | None
) -> str | None:
    """The first input rule the call breaks, or None."""
    if (manifest_path is None) == (manifest_toml is None):
        return "Pass exactly one of manifest_path or manifest_toml."
    if manifest_toml is not None and run_id is None:
        return (
            "manifest_toml needs a run_id: the run id is how a repeated call resumes the "
            "run instead of billing its scenes again."
        )
    if run_id is not None and (
        not _RUN_ID.fullmatch(run_id)
        or set(run_id) == {"."}
        or _WINDOWS_DEVICE.fullmatch(run_id.split(".")[0])
    ):
        return (
            "run_id must be 1-64 characters from A-Z, a-z, 0-9, '.', '_' and '-', not only "
            "dots and not a Windows device name such as NUL."
        )
    if manifest_toml is not None and len(manifest_toml.encode("utf-8")) > MAX_MANIFEST_BYTES:
        return f"manifest_toml is larger than {MAX_MANIFEST_BYTES} bytes."
    if cap is None:
        return (
            "gflow_movie_run needs a credit cap for the whole run: pass max_credits or set "
            "GFLOW_CLI_MAX_CREDITS."
        )
    return None


def _paths(
    manifest_path: str | None, manifest_toml: str | None, run_id: str | None, out_dir: str | None
) -> tuple[Path, Path | None]:
    """The confined manifest path and clips directory; ``ValueError`` names an escape."""
    if manifest_toml is not None:
        path = _confine(f"movies/{run_id}") / "movie.toml"
    else:
        path = _confine(str(manifest_path))
    return path, (_confine(out_dir) if out_dir else None)


def _load(
    path: Path, manifest_toml: str | None, clips_dir: Path | None
) -> tuple[MovieManifest, Path | None]:
    """Refuse a running run id, write an inline manifest, and parse it; ``ValueError`` names
    the problem."""
    try:
        with run_lock(path.parent, "check"):
            pass
    except ConfigurationError as exc:
        raise ValueError(exc.detail) from None
    if manifest_toml is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(manifest_toml, encoding="utf-8")
    try:
        manifest = MovieManifest.from_toml_path(path)
    except ConfigurationError as exc:
        raise ValueError(f"Manifest error: {exc.detail}") from None
    if clips_dir is None and manifest.output_dir:
        try:
            clips_dir = _confine(manifest.output_dir)
        except ValueError as exc:
            raise ValueError(f"output_dir: {exc}") from None
    return manifest, clips_dir


@server.tool(name="gflow_movie_run", description=_DESCRIPTION)
@common._guarded  # pyright: ignore[reportPrivateUsage]
async def gflow_movie_run(  # noqa: PLR0913 - the CLI's options, one parameter each
    manifest_path: Annotated[
        str | None,
        Field(
            description="A movie.toml under the configured output directory (relative to it). "
            "Its state and handoff files are written beside it. Exclusive with manifest_toml."
        ),
    ] = None,
    manifest_toml: Annotated[
        str | None,
        Field(
            description="The manifest as TOML text (at most 64 KiB), stored at "
            "<output dir>/movies/<run_id>/movie.toml. Needs run_id. Exclusive with manifest_path."
        ),
    ] = None,
    run_id: Annotated[
        str | None,
        Field(
            description="1-64 characters from A-Z a-z 0-9 . _ -. The same run_id resumes the "
            "run: finished scenes are not billed again. Required with manifest_toml."
        ),
    ] = None,
    max_credits: Annotated[
        int | None,
        Field(
            ge=0,
            description="Credit cap for the whole run, checked against Flow's quote before "
            "each scene. Omitted: GFLOW_CLI_MAX_CREDITS; with neither, the call is refused.",
        ),
    ] = None,
    fail_fast: Annotated[
        bool,
        Field(
            description="Stop at the first failed scene (CLI --fail-fast). Default false: the "
            "remaining scenes still run (CLI --continue-on-error)."
        ),
    ] = False,
    out_dir: Annotated[
        str | None,
        Field(
            description="Where the clips go, inside the configured output directory. Omitted: "
            "the manifest's output_dir (also confined), else the run's folder or videos/<date>."
        ),
    ] = None,
    profile: str = common._DEFAULT_PROFILE,  # pyright: ignore[reportPrivateUsage]
    wait: common._WaitParam = True,  # pyright: ignore[reportPrivateUsage]
    browser_visibility: BrowserVisibilityParam = None,
) -> dict[str, Any]:
    """Run a movie manifest; see the tool description."""
    settings = get_settings()
    cap = max_credits if max_credits is not None else settings.max_credits
    problem = _input_problem(manifest_path, manifest_toml, run_id, cap)
    if problem is not None:
        return _bad(problem)
    try:
        path, clips_dir = _paths(manifest_path, manifest_toml, run_id, out_dir)
        manifest, clips_dir = _load(path, manifest_toml, clips_dir)
    except ValueError as exc:
        return _bad(str(exc))
    refusal = _refusal(manifest, settings.flow_host)
    if refusal is not None:
        return _bad(refusal)
    if clips_dir is None:
        clips_dir = (
            path.parent
            if manifest_toml is not None
            else resolve_batch_output_dir(
                cli_override=None,
                config_value=None,
                output_root=settings.output_dir,
                kind="videos",
            )
        )

    resolved = common._resolve_and_validate_profile(profile)  # pyright: ignore[reportPrivateUsage]
    if isinstance(resolved, dict):
        return resolved
    payload: dict[str, Any] = {
        "manifest_path": str(path),
        "out_dir": str(clips_dir.resolve()),
        "max_credits": cap,
        "fail_fast": fail_fast,
        "run_id": run_id or path.stem,
        "browser_visibility": browser_visibility,
    }
    return await common._run_generation_task(  # pyright: ignore[reportPrivateUsage]
        profile=resolved, task_type="movie", payload=payload, wait=wait
    )
