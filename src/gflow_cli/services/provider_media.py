"""Checks that provider-owned media IDs do not cross into Flow routes."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from typing import Any

from gflow_cli.api.video import is_media_uuid
from gflow_cli.config import get_settings
from gflow_cli.data.models import AssetLookup
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from gflow_cli.errors import ConfigurationError, DataStoreError
from gflow_cli.services.image_ports import GEMINI_PROFILE


def refuse_provider_media(media_ids: Sequence[str], *, route: str) -> None:
    """Reject IDs whose catalog matches all belong to the Gemini API provider."""
    ids = {_normalize_media_id(media_id) for media_id in media_ids if media_id and media_id.strip()}
    if not ids:
        return
    db = get_settings().resolved_db_path()
    if not db.exists():  # no catalog, so no id is known; a check must not create one
        return
    try:
        with DataStore.open_readonly(db) as store:
            repo = DataRepository(store)
            for media_id in ids:
                refuse_provider_matches(repo.find_assets_by_any_id(media_id), media_id, route=route)
    except (DataStoreError, sqlite3.Error):
        return


def refuse_provider_matches(matches: Sequence[AssetLookup], media_id: str, *, route: str) -> None:
    """The same refusal from a caller's own lookup, so the catalog is not read twice."""
    normalized = _normalize_media_id(media_id)
    if matches and all(match.profile_name == GEMINI_PROFILE for match in matches):
        refuse_provider_asset(GEMINI_PROFILE, normalized, route=route)
    elif not matches and normalized != media_id.strip():
        refuse_provider_media([normalized], route=route)


def _normalize_media_id(media_id: str) -> str:
    """UUID hex is case-insensitive; catalog slugs remain case-sensitive."""
    clean_id = media_id.strip()
    return clean_id.lower() if is_media_uuid(clean_id) else clean_id


def refuse_provider_asset(profile_name: str, media_id: str, *, route: str) -> None:
    """Reject a resolved catalog asset owned by a non-Flow provider."""
    if profile_name != GEMINI_PROFILE:
        return
    raise ConfigurationError(
        detail=(
            f"Media ID {media_id!r} belongs to the Gemini API provider and "
            f"cannot be used with {route}."
        ),
        remediation_hint=(
            "Use this image with `gflow image i2i --provider gemini`, or use a "
            "Flow generated media ID for this command."
        ),
        route=route,
    )


def validate_payload_provider_media(payload: dict[str, Any], task_type: str) -> None:
    """Refuse Gemini IDs in an MCP request that will execute through Flow."""
    refs = list(payload.get("refs") or [])
    if task_type == "i2v":
        refs.extend(
            ref for ref in (payload.get("start_image_ref"), payload.get("end_image_ref")) if ref
        )
    if refs:
        refuse_provider_media(
            [ref for ref in refs if isinstance(ref, str)], route=f"mcp.{task_type}"
        )
