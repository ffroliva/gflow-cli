"""MCP tool ``gflow_movie_run`` (#1459): run a movie manifest, resumable by run id.

The manifest is either a file under the output directory (``manifest_path``) or inline
TOML with a caller-chosen ``run_id``, written to ``<out>/movies/<run_id>/movie.toml``. Its
state, handoff and result files sit beside it, so a repeated call resumes from the state
instead of billing again. Every path the run reads or writes is confined to the output
directory; what flow.google.com cannot drive yet is refused before any browser starts.
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from pathlib import Path
from typing import Annotated, Any

from pydantic import Field

from gflow_cli.config import get_settings
from gflow_cli.display_names import NameRuleError
from gflow_cli.errors import ConfigurationError
from gflow_cli.mcp import tools as common
from gflow_cli.mcp.generation_params import BrowserVisibilityParam
from gflow_cli.mcp.server import server
from gflow_cli.movie_manifest import MovieManifest, MovieState
from gflow_cli.paths import resolve_batch_output_dir
from gflow_cli.services.movie_run import has_display, mcp_refusal, run_lock
from gflow_cli.services.provider_media import refuse_provider_media

_TITLE = "Invalid Movie Run"
_RUN_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")
_WINDOWS_DEVICE = re.compile(r"(?i)CON|PRN|AUX|NUL|COM\d|LPT\d")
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
    "required and caps what this call spends; a resumed call starts a new cap. Instruction "
    "cards replace the project's card set. While GFLOW_CLI_FLOW_HOST is not labs.google, "
    "manifests with instruction cards or face-prompt characters are refused: gflow cannot "
    "drive them on flow.google.com yet. A finished run is `completed`, with "
    "`partial` true when some scenes are not on disk, "
    "and each scene reports ok, billed_not_downloaded (fetch it with gflow_download_media or "
    "call again), unconfirmed (sent, but Flow did not answer or refused it with "
    "PUBLIC_ERROR_IMAGE_OUTPUT_IP_FILTER; never sent again automatically: check the Flow "
    "project and give the scene a new id), failed or not_started. One run holds the profile until "
    "it ends and takes minutes per scene: a client with the SEP-2663 Tasks extension "
    "should prefer wait=false and read it back with "
    "tasks/get. "
    "manifest_path, out_dir and the manifest's output_dir must be inside the configured "
    "output directory."
)


def _bad(detail: str) -> dict[str, Any]:
    return common._bad_param(_TITLE, detail)  # pyright: ignore[reportPrivateUsage]


def _confine(value: str) -> Path:
    """``value`` under the output directory; the shared check refuses network paths first."""
    return common._confine_to_output_dir(value)  # pyright: ignore[reportPrivateUsage]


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


async def _load(
    path: Path, manifest_toml: str | None, clips_dir: Path | None, flow_host: str
) -> tuple[Path, str | None] | None:
    """Refuse a running run id, then parse and check the manifest; ``ValueError`` names the
    problem. An inline manifest replaces the stored one only once every check passes, so a
    refused call never changes what a queued run of the same run id will read.
    Return the clips directory and inline digest, or None when rate limited."""
    try:
        with run_lock(path, "gflow_movie_run (checking the manifest)"):
            return await _checked_and_stored(path, manifest_toml, clips_dir, flow_host)
    except ConfigurationError as exc:
        if exc.route:  # a provider refusal keeps its typed envelope
            raise
        raise ValueError(exc.detail) from None


def _staged(path: Path, content: bytes) -> Path:
    """Write ``content`` beside ``path``. The name is fresh and created exclusively, so the
    write never follows a planted link."""
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".pending")
    try:
        with os.fdopen(fd, "wb") as staged:
            staged.write(content)
    except OSError:
        Path(name).unlink(missing_ok=True)
        raise
    return Path(name)


async def _checked_and_stored(
    path: Path, manifest_toml: str | None, clips_dir: Path | None, flow_host: str
) -> tuple[Path, str | None] | None:
    source = path
    digest = None
    try:
        if manifest_toml is not None:
            content = manifest_toml.encode("utf-8")
            source = _staged(path, content)
            digest = hashlib.sha256(content).hexdigest()
        manifest = _checked(source, flow_host, MovieState.state_path_for(path))
        if clips_dir is None and manifest.output_dir:
            clips_dir = _confine(manifest.output_dir)
        if clips_dir is None:
            default_dir = (
                path.parent
                if manifest_toml is not None
                else resolve_batch_output_dir(
                    cli_override=None,
                    config_value=None,
                    output_root=get_settings().output_dir,
                    kind="videos",
                )
            )
            clips_dir = _confine(str(default_dir))
        if not await common._rate_limiter.acquire():  # pyright: ignore[reportPrivateUsage]
            return None
        if source != path:
            source.replace(path)
        return clips_dir, digest
    finally:
        if source != path:
            source.unlink(missing_ok=True)


def _checked(path: Path, flow_host: str, state_path: Path) -> MovieManifest:
    try:
        manifest = MovieManifest.from_toml_path(path)
    except ConfigurationError as exc:
        raise ValueError(f"Manifest error: {exc.detail}") from None
    # The name rule (#1808) skips characters the run already made, so it needs the state; it
    # runs before the host refusal because it names the exact field to fix.
    state = MovieState.load(state_path, title=manifest.title, project=manifest.project)
    manifest.check_new_character_names(state.characters)
    refuse_provider_media(manifest.card_refs(), route="movie.run")
    refusal = mcp_refusal(manifest, flow_host)
    if refusal is not None:
        raise ValueError(refusal)
    if manifest.output_dir:
        try:
            _confine(manifest.output_dir)
        except ValueError as exc:
            raise ValueError(f"output_dir: {exc}") from None
    return manifest


@server.tool(name="gflow_movie_run", description=_DESCRIPTION)
@common._guarded  # pyright: ignore[reportPrivateUsage]
# One parameter per CLI option of `gflow movie run`.
async def gflow_movie_run(  # noqa: PLR0913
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
    visibility = common._browser_visibility(browser_visibility)  # pyright: ignore[reportPrivateUsage]
    if isinstance(visibility, dict):
        return visibility
    if visibility == "headed" and not has_display():
        return _bad("browser_visibility='headed' needs a display, and this server has none.")
    resolved = common._resolve_and_validate_profile(profile)  # pyright: ignore[reportPrivateUsage]
    if isinstance(resolved, dict):
        return resolved
    try:
        path, clips_dir = _paths(manifest_path, manifest_toml, run_id, out_dir)
        loaded = await _load(path, manifest_toml, clips_dir, settings.flow_host)
    except NameRuleError:
        raise  # _guarded's envelope names the field (#1808)
    except ValueError as exc:
        return _bad(str(exc))
    if loaded is None:
        common.log.warning("mcp.tool.rate_limited", tool="gflow_movie_run")
        return common._rate_limited_envelope()  # pyright: ignore[reportPrivateUsage]
    clips_dir, digest = loaded

    payload: dict[str, Any] = {
        "manifest_path": str(path),
        "out_dir": str(clips_dir.resolve()),
        "max_credits": cap,
        "fail_fast": fail_fast,
        "run_id": run_id,
        "browser_visibility": visibility,
    }
    if digest is not None:
        payload["input_sha256"] = {str(path): digest}
    return await common._run_generation_task(  # pyright: ignore[reportPrivateUsage]
        profile=resolved, task_type="movie", payload=payload, wait=wait
    )
