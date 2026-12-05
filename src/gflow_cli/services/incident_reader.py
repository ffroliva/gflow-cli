"""Read one complete incident bundle's manifest for ``gflow feedback`` (#1803).

Read-only: it creates nothing (``validated_incidents_root`` would create the folder),
follows no link and opens nothing before the incident id is validated.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import cast

from gflow_cli.diagnostics import (
    _SAFE_INCIDENT_ID_RE,  # pyright: ignore[reportPrivateUsage]
    _is_reparse_point,  # pyright: ignore[reportPrivateUsage]
    _valid_manifest,  # pyright: ignore[reportPrivateUsage]
)
from gflow_cli.errors import ConfigurationError

UNSAFE_ID_MESSAGE = "incident id must be 1-80 letters, digits, '_' or '-'"
_CAPTURE_HINT = (
    "gflow writes a bundle when a command fails on a captured error class while "
    "GFLOW_CLI_INCIDENT_CAPTURE is on (the default). Run the failing command again, "
    "then `gflow feedback`."
)


def read_manifest(home: Path, incident_id: str | None = None) -> dict[str, object]:
    """The manifest of the newest complete bundle under ``<home>/incidents``, or of *incident_id*.

    Raises ``ValueError`` for an unsafe id, before any read, and ``ConfigurationError``
    when the folder is a link or holds no matching complete bundle.
    """
    if incident_id is not None and not _SAFE_INCIDENT_ID_RE.fullmatch(incident_id):
        raise ValueError(UNSAFE_ID_MESSAGE)
    root = home / "incidents"
    if _is_reparse_point(home) or _is_reparse_point(root):
        raise ConfigurationError(
            detail="The incidents folder is a link, and gflow feedback does not follow links."
        )
    for bundle in sorted(_bundles(root), key=lambda path: path.name, reverse=True):
        if incident_id is not None and not _named(bundle.name, incident_id):
            continue
        manifest = _complete_manifest(bundle)
        if manifest is not None:
            return manifest
    which = "" if incident_id is None else f" with id {incident_id}"
    raise ConfigurationError(
        detail=f"No complete incident bundle{which} was found. {_CAPTURE_HINT}"
    )


def _bundles(root: Path) -> list[Path]:
    """Bundle folders one level under each day folder; links at either level are skipped."""
    try:
        days = [day for day in root.iterdir() if not _is_reparse_point(day) and day.is_dir()]
        return [
            bundle
            for day in days
            for bundle in day.iterdir()
            if not _is_reparse_point(bundle) and bundle.is_dir()
        ]
    except OSError:
        return []


def _named(bundle_name: str, incident_id: str) -> bool:
    """``<UTC stamp>-<incident id>-<6 hex>``, as ``BundleDir.create_exclusive`` names it."""
    pattern = rf"\d{{8}}T\d{{6}}Z-{re.escape(incident_id)}-[0-9a-f]{{6}}"
    return re.fullmatch(pattern, bundle_name) is not None


def _complete_manifest(bundle: Path) -> dict[str, object] | None:
    if os.path.lexists(bundle / ".pending") or not _valid_manifest(bundle):
        return None
    try:
        parsed: object = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return cast("dict[str, object]", parsed) if isinstance(parsed, dict) else None
