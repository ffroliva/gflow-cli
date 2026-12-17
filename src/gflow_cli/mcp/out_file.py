"""Schema type for the generate tools' file destination: ``out_file`` (#1158).

MCP clients read this description, not the docstrings.
"""

from __future__ import annotations

from pathlib import Path, PureWindowsPath
from typing import Annotated

from pydantic import Field

__all__ = ["OutFileParam", "confine_to_output_dir", "is_network_path", "network_input_is_refused"]

_OUT_FILE_DESCRIPTION = (
    "Optional file to write, inside the configured output dir: a relative path "
    "is taken relative to it; an escape or a directory is refused."
)
OutFileParam = Annotated[str | None, Field(description=_OUT_FILE_DESCRIPTION)]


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
    base_text = str(output_dir)
    if not is_network_path(base_text):
        # A mapped drive (Z:) resolves to UNC, and gflow returns its outputs resolved (#2150).
        base_text = str(output_dir.resolve())
        if not is_network_path(base_text):
            return False
    candidate = PureWindowsPath(value.replace("/", "\\"))
    base = PureWindowsPath(base_text.replace("/", "\\"))
    if ".." in candidate.parts or candidate.anchor.casefold() != base.anchor.casefold():
        return False
    candidate_parts = tuple(part.casefold() for part in candidate.parts)
    base_parts = tuple(part.casefold() for part in base.parts)
    return candidate_parts[: len(base_parts)] == base_parts
