"""The path rules of the MCP tools: where a file may be written, and which may be read.

MCP clients read the ``out_file`` description (#1158), not the docstrings.
"""

from __future__ import annotations

from collections.abc import Iterable
from contextvars import ContextVar
from pathlib import Path, PureWindowsPath
from typing import Annotated

from pydantic import Field

from gflow_cli.config import get_settings

__all__ = [
    "OutFileParam",
    "checked_input",
    "checked_refs",
    "confine_inputs_for_http",
    "confine_to_output_dir",
    "is_network_path",
    "network_input_is_refused",
    "server_files",
]

_OUT_FILE_DESCRIPTION = (
    "Optional file to write, inside the configured output dir: a relative path "
    "is taken relative to it; an escape or a directory is refused."
)
OutFileParam = Annotated[str | None, Field(description=_OUT_FILE_DESCRIPTION)]

#: Set once, by the server that is starting; never from a request.
_http_server = False
#: A folder of files this server wrote itself for the current call (``/v1/images/edits``).
server_files: ContextVar[Path | None] = ContextVar("gflow_mcp_server_files", default=None)


def confine_inputs_for_http() -> None:
    """Confine local inputs for the life of this process: its callers may be remote."""
    global _http_server  # noqa: PLW0603
    _http_server = True


def checked_input(value: str) -> tuple[str, str | None]:
    """``(path to open, None)`` for a caller's local input path, or ``("", refusal)``.

    The only place that decides which local files an MCP caller may name. Nothing here says
    whether the file exists. A confined path comes back resolved, so the caller opens the file
    that was checked; an unconfined one (stdio, setting empty) comes back as given.
    """
    settings = get_settings()
    listed = settings.mcp_input_roots()
    own = server_files.get()
    roots = (settings.output_dir, *listed, *((own,) if own else ()))
    if all(network_input_is_refused(value, root) for root in roots):
        return "", f"'{value}' is a network path; use a local file."
    if not _http_server and not listed:
        return value, None
    try:
        resolved = str(Path(value).expanduser().resolve())
    except (OSError, RuntimeError, ValueError):  # a symlink loop, an unknown ~user, a NUL
        resolved, roots = "", ()
    for root in roots:
        try:
            return str(confine_to_output_dir(resolved, root)), None
        except ValueError:
            continue
    return "", (
        f"'{value}' is outside the directories this server may read: the configured output "
        "directory and those listed in GFLOW_CLI_MCP_INPUT_DIRS."
    )


def checked_refs(refs: Iterable[str]) -> tuple[dict[str, str | None], str | None]:
    """:func:`checked_input` for instruction refs, where a bare word may be a character name.

    Maps each ref to the path to look up, or to None for a name that must not be looked up on
    disk.
    """
    checked: dict[str, str | None] = {}
    for ref in refs:
        path, refusal = checked_input(ref)
        if refusal and PureWindowsPath(ref).name != ref:
            return {}, refusal
        checked[ref] = None if refusal else path
    return checked, None


def is_network_path(value: str) -> bool:
    """A UNC, device or NT-namespace (``\\??\\``) path, which resolving can send to SMB."""
    head = value[:4].replace("/", "\\")
    return head.startswith(("\\\\", "\\??\\"))


def network_input_is_refused(value: str, output_dir: Path) -> bool:
    """Whether a network input is outside the configured output directory."""
    return is_network_path(value) and not _network_value_is_inside_output(value, output_dir)


def confine_to_output_dir(value: str, output_dir: Path) -> Path:
    """Resolve *value* inside *output_dir*, rejecting network and escaping paths first."""
    if is_network_path(value) and not _network_value_is_inside_output(value, output_dir):
        raise ValueError(
            f"path {value!r} is a network path; use a local path inside the output directory"
        )
    base = output_dir.resolve()
    candidate = (base / Path(value)).resolve()  # absolute `value` replaces base; checked below
    if not candidate.is_relative_to(base):
        raise ValueError(
            f"path {value!r} is outside the configured output directory; pass a path relative to it"
        )
    return candidate


def _network_value_is_inside_output(value: str, output_dir: Path) -> bool:
    """Compare two network paths lexically; only the configured output dir is ever resolved."""
    candidate = PureWindowsPath(value.replace("/", "\\"))
    if ".." in candidate.parts:
        return False
    # Configured, then resolved: a mapped drive (Z:) or a `..` in the configured dir resolves
    # to the UNC form gflow returns its outputs in (#2150).
    return _lexically_inside(candidate, str(output_dir)) or _lexically_inside(
        candidate, str(output_dir.resolve())
    )


def _lexically_inside(candidate: PureWindowsPath, base_text: str) -> bool:
    if not is_network_path(base_text):
        return False
    base_parts = PureWindowsPath(base_text.replace("/", "\\")).parts
    candidate_parts = candidate.parts[: len(base_parts)]
    return [p.casefold() for p in candidate_parts] == [p.casefold() for p in base_parts]
