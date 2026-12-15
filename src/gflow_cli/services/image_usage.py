"""The ``data usage`` payload, shared by the CLI and the MCP tool (#2000)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import structlog

from gflow_cli import paths
from gflow_cli.config import get_settings
from gflow_cli.data.image_usage import current_windows, pool_of
from gflow_cli.data.queries import image_events

_NOTE = (
    "Counts only images gflow generated, from its local catalog: Flow reports no count. "
    "Generations in the web app or on another machine are missing, as are incomplete "
    "character creations, character images without a recorded model, image upscales, "
    "image layers and image svg, so counts are a minimum and reset times are estimates. Flow "
    "limits Nano Banana 3 at 1K and 2K separately; both are counted together."
)


log = structlog.get_logger(__name__)


def collect_image_usage(profile: str | None, db_path: Path | None = None) -> dict[str, Any]:
    """The open limit windows of one profile, or of every profile."""
    target = db_path or paths.env_db_path() or get_settings().resolved_db_path()
    windows = [
        {
            "profile": w.profile,
            "pool": w.pool,
            "images": w.images,
            "first_use": w.first_use.isoformat(),
            "resets_at": w.resets_at.isoformat(),
        }
        for w in current_windows(
            image_events(db_path=target, profile=profile), now=datetime.now(UTC)
        )
    ]
    return {"windows": windows, "note": _NOTE}


def quota_reset_estimate(profile: str, model: str, db_path: Path) -> str | None:
    """When ``model``'s open window on ``profile`` ends, by gflow's own catalog, or ``None``."""
    try:
        windows = collect_image_usage(profile, db_path)["windows"]
    except Exception:  # an estimate must never replace the quota error it is added to
        log.debug("image_usage.reset_estimate_unavailable", exc_info=True)
        return None
    pool = pool_of(model)
    return next((w["resets_at"] for w in windows if w["pool"] == pool), None)
