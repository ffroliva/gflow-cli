"""Hold a queued job to the local files that were checked when it was queued.

The MCP tools confine and check an input path at the tool call; the worker opens the file
later. A digest taken at the enqueue site turns a swap in between into a refusal before any
client exists. It does not cover a swap after that check, while the job is running, nor the
files a movie manifest names (only the manifest itself).
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from gflow_cli.errors import ConfigurationError
from gflow_cli.file_integrity import matches_recorded_file

if TYPE_CHECKING:
    from collections.abc import Iterable

# Payload keys whose values are local paths the worker opens. A catalogued i2v frame
# (`*_ref_local_path`) carries its own `*_ref_local_sha256`.
_PATH_KEYS = ("start_image", "end_image", "source_video", "manifest_path")
_PATH_LIST_KEYS = ("ref_paths", "reference_images")


def _local_paths(payload: dict[str, Any]) -> Iterable[str]:
    yield from (payload[key] for key in _PATH_KEYS if payload.get(key))
    for key in _PATH_LIST_KEYS:
        yield from cast("list[str]", payload.get(key) or [])
    yield from cast("dict[str, str]", payload.get("prompt_files") or {}).values()


def input_digests(payload: dict[str, Any]) -> dict[str, str]:
    """SHA-256 by path of every local input in ``payload``; empty for an unreadable file."""
    digests: dict[str, str] = {}
    for path in dict.fromkeys(_local_paths(payload)):
        try:
            with Path(path).open("rb") as stream:
                digests[path] = hashlib.file_digest(stream, "sha256").hexdigest()
        except OSError:
            digests[path] = ""  # matches nothing, so the job is refused rather than trusted
    return digests


def refuse_changed_inputs(payload: dict[str, Any]) -> None:
    """Refuse the job when a file is not the one that was queued.

    A row queued before digests existed has none and runs as before.
    """
    for path, sha256 in cast("dict[str, str]", payload.get("input_sha256") or {}).items():
        if not matches_recorded_file(Path(path), sha256=sha256):
            raise ConfigurationError(
                detail=(
                    f"The input file {Path(path).name!r} changed or became unreadable after the "
                    "job was queued. Nothing was sent."
                ),
                remediation_hint="Check the file, then submit the job again.",
            )
