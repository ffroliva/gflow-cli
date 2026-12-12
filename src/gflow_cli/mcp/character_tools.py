"""MCP twin of ``gflow character create``: a character built from local files (#639) or
generated from prompts in Flow's character editor (#1587).

Never billed in credits. A file-built character generates nothing; a prompt-generated one
spends image quota, so ``face_prompt`` is refused under ``GFLOW_MCP_NO_SPEND`` like the
other image generation surfaces.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import structlog

from gflow_cli.api.character import VOICES, canonical_voice
from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.transports.migrated_character import validate_character_locale
from gflow_cli.config import get_settings
from gflow_cli.data.recorder import OperationRecorder
from gflow_cli.display_names import check_name
from gflow_cli.mcp import tools as common
from gflow_cli.mcp.server import no_spend_active, server
from gflow_cli.services.character_create import (
    character_create_from_files,
    character_create_from_prompts,
)

log = structlog.get_logger(__name__)


def _check_sources(
    image: str | None,
    body_image: str | None,
    face_prompt: str | None,
    body_prompt: str | None,
    format_prompt: bool,
    locale: str | None,
) -> dict[str, Any] | None:
    """The refusal for a portrait source that is not exactly one of ``image`` and
    ``face_prompt``, or a body source that does not match it (as the CLI refuses)."""
    if face_prompt is not None and not face_prompt.strip():
        return common._bad_param(  # pyright: ignore[reportPrivateUsage]
            "Invalid Character Source", "face_prompt is blank."
        )
    if body_prompt is not None and not body_prompt.strip():
        return common._bad_param(  # pyright: ignore[reportPrivateUsage]
            "Invalid Character Source", "body_prompt is blank."
        )
    if (image is None) == (face_prompt is None):
        return common._bad_param(  # pyright: ignore[reportPrivateUsage]
            "Invalid Character Source", "give exactly one of image or face_prompt."
        )
    if image is None and body_image is not None:
        return common._bad_param(  # pyright: ignore[reportPrivateUsage]
            "Invalid Character Source",
            "body_image needs image; a generated face takes body_prompt.",
        )
    if image is not None and body_prompt is not None:
        return common._bad_param(  # pyright: ignore[reportPrivateUsage]
            "Invalid Character Source",
            "a character built from image takes body_image, not body_prompt.",
        )
    if image is not None and format_prompt:
        return common._bad_param(  # pyright: ignore[reportPrivateUsage]
            "Invalid Character Source", "format_prompt applies to a generated face_prompt."
        )
    if image is not None and locale is not None:
        return common._bad_param(  # pyright: ignore[reportPrivateUsage]
            "Invalid Character Source", "locale applies to a generated face_prompt."
        )
    if face_prompt is not None and no_spend_active():
        return common._bad_param(  # pyright: ignore[reportPrivateUsage]
            "Generation Disabled",
            "face_prompt generates images, which GFLOW_MCP_NO_SPEND disables; pass image instead.",
        )
    return None


def _check_inputs(
    project: str, name: str, image: str | None, body_image: str | None
) -> tuple[dict[str, Any] | None, Path | None, Path | None]:
    """The refusal for a bad project id, blank name or missing image file, else the paths.

    Checked before any browser opens, so a bad argument costs nothing."""
    none = (None, None)
    if (bad := common._validate_project(project)) is not None:  # pyright: ignore[reportPrivateUsage]
        return bad, *none
    check_name(name, field="name")
    if image is None:
        return None, *none
    portrait, bad = common._resolve_image_path(image, title="Invalid Image", label="image")  # pyright: ignore[reportPrivateUsage]
    if bad is not None or portrait is None:
        return bad, *none
    if body_image is None:
        return None, Path(portrait), None
    body, bad = common._resolve_image_path(  # pyright: ignore[reportPrivateUsage]
        body_image, title="Invalid Body Image", label="body_image"
    )
    if bad is not None or body is None:
        return bad, *none
    return None, Path(portrait), Path(body)


@server.tool(
    name="gflow_character_create",
    description=(
        "Create a Flow CHARACTER, from local image files or generated from prompts. Give "
        "exactly one portrait source: `image` (a path on the machine running this MCP "
        "server; `body_image` optional; nothing generated, no credits, no image quota) or "
        "`face_prompt` (`body_prompt` optional, a body and outfit description; Flow "
        "generates the images with its selected model, spending image quota, never "
        "credits; refused under GFLOW_MCP_NO_SPEND). Drives the character editor on "
        "flow.google.com in a browser, then sets the name, personality and voice (see "
        "gflow_character_voices). A failure after the portrait request names the "
        "character's entity_id in remediation_hint when known, otherwise says one may "
        "exist, and is not retryable: check gflow_character_list before calling again. "
        "gflow deletes nothing. For prompts, format_prompt asks Flow to rewrite each "
        "prompt before generation and locale selects the editor language. The measured "
        "picker did not offer Nano Banana Pro, so the CLI has not ported `nanopro` yet. With "
        "GFLOW_CLI_FLOW_HOST=labs.google set on the server, "
        "the CLI runs its labs path for a face prompt but this tool refuses (exit 11); "
        "under the default host setting a project Flow opens on labs.google is refused "
        "too."
    ),
)
@common._guarded  # pyright: ignore[reportPrivateUsage]
async def gflow_character_create(
    project: str,
    name: str,
    image: str | None = None,
    body_image: str | None = None,
    face_prompt: str | None = None,
    body_prompt: str | None = None,
    voice: str | None = None,
    personality: str | None = None,
    format_prompt: bool = False,
    locale: str | None = None,
    profile: str = "default",
) -> dict[str, Any]:
    """Create a character (mirrors ``gflow character create``).

    ``next_action: "consent"`` on a local image upload (exit 46): ask the account owner to accept
    Flow's upload-rights confirmation. Another dialog: 27, ``none``; already open, ``fix_input``.

    Args:
        project: Flow project to create it in.
        name: Display name.
        image: Portrait image path, on the server's filesystem.
        body_image: Optional body image path, on the server's filesystem; only with image.
        face_prompt: Prompt for a generated portrait, instead of image.
        body_prompt: Body and outfit description for a generated body; only with face_prompt.
        voice: Preset voice name, case-insensitive (see gflow_character_voices).
        personality: Personality notes.
        format_prompt: Ask Flow to rewrite each generated prompt before submission.
        locale: BCP-47 language for the character editor; omitted values send no ``hl``
            parameter to flow.google.com.
        profile: gflow-cli profile name; resolves like the CLI when left as "default".

    Returns:
        ``{"status": "ok", "project": ..., "character": {entity_id, name, voice,
        workflow_ids, primary_media_ids}}``, plus a top-level ``warnings`` list
        (``character_media_unread``) when a slot's media id could not be read.
    """
    try:
        locale = validate_character_locale(locale)
    except ValueError as exc:
        return common._bad_param(  # pyright: ignore[reportPrivateUsage]
            "Invalid Locale", str(exc)
        )
    if (
        refusal := _check_sources(
            image, body_image, face_prompt, body_prompt, format_prompt, locale
        )
    ) is not None:
        return refusal
    refusal, portrait, body = _check_inputs(project, name, image, body_image)
    if refusal is not None:
        return refusal
    voice_name = canonical_voice(voice) if voice is not None else None
    if voice is not None and voice_name is None:
        return common._bad_param(  # pyright: ignore[reportPrivateUsage]
            "Unknown Voice",
            f"unknown voice: {voice!r}; call gflow_character_voices for valid names.",
        )
    log.info(
        "mcp.tool.character_create",
        project=project,
        source="prompts" if face_prompt is not None else "files",
        body=body_image is not None or body_prompt is not None,
    )
    resolved = common._resolve_and_validate_profile(profile)  # pyright: ignore[reportPrivateUsage]
    if isinstance(resolved, dict):
        return resolved
    settings = get_settings()
    profile_dir = settings.profile_subdir(resolved)
    async with (
        common._profile_lock(resolved),  # pyright: ignore[reportPrivateUsage]
        FlowApiClient(profile_dir=profile_dir) as client,
    ):
        recorder = OperationRecorder.open(settings)
        try:
            if face_prompt is not None:
                result = await character_create_from_prompts(
                    client,
                    recorder,
                    profile_name=resolved,
                    profile_dir=profile_dir,
                    project_id=project,
                    name=name,
                    face_prompt=face_prompt,
                    body_prompt=body_prompt,
                    voice=voice_name,
                    personality=personality,
                    format_prompt=format_prompt,
                    locale=locale,
                )
            else:
                result = await character_create_from_files(
                    client,
                    recorder,
                    profile_name=resolved,
                    profile_dir=profile_dir,
                    project_id=project,
                    name=name,
                    portrait=cast("Path", portrait),
                    body=body,
                    voice=voice_name,
                    personality=personality,
                )
        finally:
            recorder.close()
    return {
        "status": "ok",
        "project": project,
        "character": {
            "entity_id": result.entity_id,
            "name": result.name,
            "voice": result.voice,
            "workflow_ids": list(result.workflow_ids),
            "primary_media_ids": list(result.primary_media_ids),
        },
        **({"warnings": list(result.warnings)} if result.warnings else {}),
    }


@server.tool(
    name="gflow_character_voices",
    description=(
        "List the preset voices available for a Flow Character's TTS. Static lookup — "
        "no network, no browser, no cost. Call it before creating a character to choose "
        "a valid voice name."
    ),
)
@common._guarded  # pyright: ignore[reportPrivateUsage]
async def gflow_character_voices() -> dict[str, Any]:
    """List preset Character TTS voices.

    Reads the in-process ``VOICES`` table, so unlike the other character tools it
    opens no Flow session and needs no profile.

    Returns:
        ``{"status": "ok", "voices": [{"name", "description", "sample_url"}], "count": N}``
    """
    return {
        "status": "ok",
        "voices": [
            {"name": v.name, "description": v.description, "sample_url": v.sample_url}
            for v in VOICES
        ],
        "count": len(VOICES),
    }
