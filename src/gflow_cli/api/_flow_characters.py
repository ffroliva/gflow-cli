"""Character surface: character entities and character image generation.

Split out of ``client.py`` (#1249); ``FlowApiClient`` composes it. Method
bodies are unchanged.
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, cast
from urllib.parse import quote

import structlog

from gflow_cli.api import routes
from gflow_cli.api._flow_generation import (
    _validate_fife_final_url,  # pyright: ignore[reportPrivateUsage]
)
from gflow_cli.api._flow_media_edit import MediaEditSurface
from gflow_cli.api._flow_session import _APPLICATION_JSON, JsonObject  # pyright: ignore[reportPrivateUsage]
from gflow_cli.api._flow_workspace import (
    _MIGRATED_FLOW_HOST,  # pyright: ignore[reportPrivateUsage]
    _read_magic_header,  # pyright: ignore[reportPrivateUsage]
    _unwrap_trpc,  # pyright: ignore[reportPrivateUsage]
    validate_image_file,
)
from gflow_cli.api.character import (
    Character,
    CharacterImageRequest,
    CharacterNotFoundError,
    parse_characters,
)
from gflow_cli.api.dto import (
    GeneratedImage,
)
from gflow_cli.api.transports.migrated_character import READ_SETTLE_S
from gflow_cli.errors import (
    AuthExpiredError,
    ConfigurationError,
    WireFormatError,
)
from gflow_cli.paths import character_output_path, extension_from_magic
from gflow_cli.services.catalog_sync import ZZL0ZE_LARGEST_MEASURED
from gflow_cli.storage import AnyPath

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from gflow_cli.api.transports.migrated_character import CreatedCharacter, ProjectRead

logger = structlog.get_logger(__name__)


#: How long a workflow missing from ``Zzl0ze`` is re-read before it is given up (#1811):
#: the character editor's own settle window for the same lag.
_MEDIA_ID_SETTLE_S = READ_SETTLE_S
_MEDIA_ID_REREAD_S = 5.0
#: Bounded retry window when a generated slot workflow has not yet appeared on the entity (#1938).
_ENTITY_READBACK_SETTLE_S = 15.0
_ENTITY_READBACK_INTERVAL_S = 2.0
_SLOT_DOWNLOAD_RETRY_S = 1.5


def _full_size_media_url(url: str) -> str:
    """Request the original-size (``=s0``) form of an ``/asb/`` URL (#1940).

    A sized URL has its spec replaced (the agent-only composer's rule); a bare one gets
    ``=s0``. Non-``/asb/`` and query/fragment URLs are left unchanged."""
    from gflow_cli.api.transports.agent_only_composer import (  # noqa: PLC0415
        _full_size_src,  # pyright: ignore[reportPrivateUsage]
    )

    if (sized := _full_size_src(url)) != url:
        return sized
    if not url.startswith("https://") or "?" in url or "#" in url:
        return url
    _, sep, tail = url.partition("/asb/")
    if not sep or not tail or "=" in tail:
        return url
    return f"{url}=s0"


def _labs_primary_media_id(listing: JsonObject, workflow_id: str) -> str | None:
    """*workflow_id*'s ``metadata.primaryMediaId`` in a ``projectInitialData`` listing."""
    contents = _unwrap_trpc(listing).get("projectContents")
    if not isinstance(contents, dict):
        return None
    raw_workflows = cast("JsonObject", contents).get("workflows")
    if not isinstance(raw_workflows, list):
        return None
    for entry in cast("list[object]", raw_workflows):
        if not isinstance(entry, dict) or cast("JsonObject", entry).get("name") != workflow_id:
            continue
        metadata = cast("JsonObject", entry).get("metadata")
        media = (
            cast("JsonObject", metadata).get("primaryMediaId")
            if isinstance(metadata, dict)
            else None
        )
        if isinstance(media, str) and media:
            return media
    return None


class CharacterSurface(MediaEditSurface):
    """Character surface: character entities and character image generation."""

    #: The last ``Zzl0ze`` read, kept for the media-id lookup that follows a read-back (#1811).
    _fresh_project_read: tuple[str, ProjectRead] | None = None
    #: Media id -> URL from the last ``Zzl0ze`` read, tried before the labs media route (#1940).
    _last_project_media_urls: tuple[str, Mapping[str, str]] | None = None

    # --- Character entity API (issue #145) -----------------------------------

    async def create_entity(self, project_id: str) -> str:
        """Mint a fresh CHARACTER entity for *project_id*. Returns the new entityId.

        Maps to ``POST .../trpc/flow.createEntity``.  Session-cookie auth
        (``application/json`` content-type, same as ``createProject``).
        FREE — no reCAPTCHA, no credit.
        """
        body = {"json": {"projectId": project_id}}
        data = await self._post_json(
            routes.CREATE_ENTITY_URL,
            body,
            content_type=_APPLICATION_JSON,
            route_name="createEntity",
        )
        payload = _unwrap_trpc(data)
        entity_id = payload.get("entityId")
        if not entity_id:
            raise WireFormatError(
                detail=f"createEntity returned no entityId; keys={sorted(payload)}",
                route="createEntity",
            )
        logger.debug("character.entity_created", project_id=project_id, entity_id=entity_id)
        return str(entity_id)

    async def _read_migrated_project(self, project_id: str) -> ProjectRead:
        from gflow_cli.api.transports import migrated_character  # noqa: PLC0415

        page = await self._checkout_page()
        try:
            read = await migrated_character.read_project(page, project_id)
        finally:
            self._checkin_page(page)
        self._fresh_project_read = (project_id, read)
        return read

    def _take_fresh_read(self, project_id: str) -> ProjectRead | None:
        """The last ``Zzl0ze`` read of *project_id*, once; ``None`` when there is none."""
        fresh, self._fresh_project_read = self._fresh_project_read, None
        return fresh[1] if fresh is not None and fresh[0] == project_id else None

    async def list_characters(
        self, project_id: str, *, migrated_read: bool = True
    ) -> list[Character]:
        """Return the CHARACTER entities in *project_id* (on flow.google.com, not those in Trash).

        Maps to ``GET .../trpc/flow.projectInitialData?input=…``, and to
        ``flow.google.com``'s ``Zzl0ze`` project read when that route refuses
        with the measured 404/401 or when ``flow_host=flow.google.com`` (#875).
        Pass ``migrated_read=False`` to keep the ``projectInitialData`` read only.
        Session-cookie auth.  FREE — no reCAPTCHA, no credit.
        """
        chars, _ = await self._list_characters(project_id, migrated_read=migrated_read)
        return chars

    async def _list_characters(
        self, project_id: str, *, migrated_read: bool = True
    ) -> tuple[list[Character], str]:
        route = "batchexecute:Zzl0ze"
        if not migrated_read or self.settings.flow_host != _MIGRATED_FLOW_HOST:
            trpc_input = json.dumps({"json": {"projectId": project_id}}, separators=(",", ":"))
            url = f"{routes.PROJECT_INITIAL_DATA_URL}?input={quote(trpc_input, safe='')}"
            try:
                data = await self._get_json(url, route_name="projectInitialData")
                chars = parse_characters(_unwrap_trpc(data))
                route = "projectInitialData"
            except (AuthExpiredError, WireFormatError) as exc:
                if not migrated_read or not self._labs_project_route_refused(
                    exc, event="character.labs_route_refused"
                ):
                    raise
                chars = list((await self._read_migrated_project(project_id)).characters)
        else:
            chars = list((await self._read_migrated_project(project_id)).characters)
        logger.debug("character.list_fetched", project_id=project_id, count=len(chars))
        return chars, route

    async def get_character(
        self,
        project_id: str,
        *,
        entity_id: str | None = None,
        name: str | None = None,
    ) -> Character:
        """Fetch a single :class:`Character` by ``entity_id`` or ``name``.

        On flow.google.com, a missing active character raises
        :class:`~gflow_cli.api.character.CharacterNotFoundError`. A labs.google miss or an
        ambiguous name raises :class:`~gflow_cli.errors.ConfigurationError`.

        Exactly one of ``entity_id`` or ``name`` must be supplied.

        Note: ``name`` matching is case-sensitive (exact ``display_name`` equality)
        in Phase 1.
        """
        if entity_id is None and name is None:
            msg = "Provide either entity_id or name"
            raise ValueError(msg)
        chars, route = await self._list_characters(project_id)
        if entity_id is not None:
            match = [c for c in chars if c.entity_id == entity_id]
        else:
            match = [c for c in chars if c.display_name == name]
        if not match:
            lookup = entity_id if entity_id is not None else repr(name)
            if route == "projectInitialData":
                raise ConfigurationError(
                    detail=f"character not found: {lookup}",
                    route=route,
                    remediation_hint="Run `gflow character list` to see available characters.",
                )
            raise CharacterNotFoundError(
                detail=f"No active character matches {lookup}.",
                route=route,
                remediation_hint=(
                    "Run `gflow character list` to see available characters; a removed "
                    "character may be in the project's Trash on flow.google.com."
                ),
            )
        if len(match) > 1:
            ids = ", ".join(c.entity_id for c in match)
            raise ConfigurationError(
                detail=f"ambiguous character name {name!r} matches multiple entities: {ids}",
                route=route,
                remediation_hint="Use --entity-id to select one character unambiguously.",
            )
        return match[0]

    async def patch_entity(
        self,
        *,
        project_id: str,
        entity_id: str,
        display_name: str,
        workflow_ids: list[str],
        voice: str | None = None,
        personality: str | None = None,
    ) -> None:
        """Update a CHARACTER entity's display name, image references, and optional
        voice/personality fields via Bearer PATCH to ``flow/entities``.

        Maps to ``PATCH .../flow/entities``.  Bearer auth (aisandbox).
        FREE — no reCAPTCHA, no credit.

        Only the fields supplied are written; absent optional fields are omitted
        from both the request body and the ``updateMask``.
        """
        character_info: JsonObject = {
            "imageReferences": [{"workflowId": w} for w in workflow_ids],
        }
        update_mask_parts = [
            "entityInfo.displayName",
            "entityInfo.characterInfo.imageReferences",
        ]

        if personality is not None:
            character_info["personalityNotes"] = personality
            update_mask_parts.append("entityInfo.characterInfo.personalityNotes")

        if voice is not None:
            character_info["audioReferences"] = [{"presetVoiceId": voice}]
            update_mask_parts.append("entityInfo.characterInfo.audioReferences")

        entity_info: JsonObject = {
            "displayName": display_name,
            "characterInfo": character_info,
        }
        body: JsonObject = {
            "entity": {
                "projectId": project_id,
                "entityId": entity_id,
                "entityInfo": entity_info,
            },
            "updateMask": ",".join(update_mask_parts),
        }
        await self._patch_json(
            routes.FLOW_ENTITIES_URL,
            body,
            route_name="patchEntity",
        )
        logger.debug(
            "character.entity_patched",
            project_id=project_id,
            entity_id=entity_id,
            workflow_count=len(workflow_ids),
        )

    async def create_character_from_files(
        self,
        project_id: str,
        *,
        name: str,
        portrait: Path,
        body: Path | None = None,
        voice: str | None = None,
        personality: str | None = None,
    ) -> CreatedCharacter:
        """Build a character from local images on flow.google.com (#639).

        Every file is checked first (exists, size, image header), so nothing leaves the
        machine and no page is touched for a bad path. FREE: uploads and edits only.
        """
        from gflow_cli.api.transports import migrated_character  # noqa: PLC0415

        if self.settings.flow_host == "labs.google":
            raise ConfigurationError(
                detail="building a character from local files is driven on flow.google.com; "
                "GFLOW_CLI_FLOW_HOST pins labs.google, where it is not ported yet (#639)"
            )
        for path in (portrait, body):
            if path is None:
                continue
            try:
                await validate_image_file(path)
            except (OSError, ValueError) as exc:
                raise ConfigurationError(
                    detail=f"cannot use {path.name} as a character image: {exc}"
                ) from exc
        page = await self._checkout_page()
        try:
            return await migrated_character.create_from_files(
                page,
                project_id,
                name=name,
                portrait=portrait,
                body=body,
                personality=personality,
                voice=voice,
            )
        finally:
            self._checkin_page(page)

    async def create_character_from_prompts(
        self,
        project_id: str,
        *,
        name: str,
        face_prompt: str,
        body_prompt: str | None = None,
        voice: str | None = None,
        personality: str | None = None,
        format_prompt: bool = False,
        locale: str | None = None,
    ) -> CreatedCharacter:
        """Generate a character from prompts on flow.google.com's character editor (#1587).

        Costs image quota, never credits."""
        from gflow_cli.api.transports import migrated_character  # noqa: PLC0415

        if self.settings.flow_host == "labs.google":
            raise ConfigurationError(
                detail="generating a character in flow.google.com's character editor; "
                "GFLOW_CLI_FLOW_HOST pins labs.google, where the labs saga runs instead (#1587)"
            )
        page = await self._checkout_page()
        try:
            return await migrated_character.create_from_prompts(
                page,
                project_id,
                name=name,
                face_prompt=face_prompt,
                body_prompt=body_prompt,
                personality=personality,
                voice=voice,
                format_prompt=format_prompt,
                locale=locale,
            )
        finally:
            self._checkin_page(page)

    async def trash_character(self, project_id: str, entity_id: str) -> None:
        """Move one character to Flow's Trash on the migrated host.

        The character stays restorable from the project's Trash in Flow.  FREE.
        """
        from gflow_cli.api.transports import migrated_character  # noqa: PLC0415

        page = await self._checkout_page()
        try:
            await migrated_character.trash_character(page, project_id, entity_id)
        finally:
            self._checkin_page(page)

    async def delete_characters(self, project_id: str, entity_ids: list[str]) -> None:
        """Delete one or more CHARACTER entities from *project_id*.

        Maps to ``POST .../v1/flow:batchDeleteAssets`` with body
        ``{"projectId": …, "entityIds": [...]}``.  Bearer auth (aisandbox).
        FREE — no reCAPTCHA, no credit.  Reverse-engineered from the editor's
        "Excluir personagem" button (scripts/dev/spike_char_delete.py).
        """
        if not entity_ids:
            msg = "entity_ids must be non-empty"
            raise ValueError(msg)
        body = {"projectId": project_id, "entityIds": list(entity_ids)}
        await self._post_json(
            routes.BATCH_DELETE_ASSETS_URL,
            body,
            route_name="batchDeleteAssets",
        )
        logger.debug(
            "character.entities_deleted",
            project_id=project_id,
            count=len(entity_ids),
        )

    async def generate_character_image(
        self,
        *,
        project_id: str,
        entity_id: str,
        req: CharacterImageRequest,
        image_reference_index: int = 0,
        locale: str | None = None,
        format_prompt: bool = False,
    ) -> tuple[str, str, AnyPath | None]:
        """Incident/typed-error boundary for the character generation path —
        the same wrap+capture the generate_* methods get (a UI-driven path can
        equally hit WAF/wire-format failures or a closed target)."""
        try:
            return await self._generate_character_image_impl(
                project_id=project_id,
                entity_id=entity_id,
                req=req,
                image_reference_index=image_reference_index,
                locale=locale,
                format_prompt=format_prompt,
            )
        except Exception as e:
            await self._raise_with_incident(e, phase="character_generation")

    async def _zzl0ze_primary_media_id(
        self, project_id: str, workflow_id: str, read: ProjectRead | None, *, wait: bool
    ) -> str | None:
        """*workflow_id*'s primary media id from ``Zzl0ze``'s item slot.

        Reads lag writes by up to about a minute, so with *wait* a workflow not listed yet
        is read again every :data:`_MEDIA_ID_REREAD_S` until :data:`_MEDIA_ID_SETTLE_S`
        passes, as the character editor waits; a failed re-read keeps the window open.
        *read*, when given, is the first read."""
        if read is None:
            read = await self._read_migrated_project(project_id)
            self._fresh_project_read = None
        self._last_project_media_urls = (project_id, read.media_urls)
        if media_id := read.primary_media_ids.get(workflow_id):
            return media_id
        if not wait:
            return None
        if read.item_count >= ZZL0ZE_LARGEST_MEASURED:
            # A first page at the measured size: a re-read returns the same page.
            logger.warning(
                "character.workflow_media_listing_capped",
                project_id=project_id,
                workflow_id=workflow_id,
                item_count=read.item_count,
            )
            return None
        logger.info(
            "character.workflow_media_waiting",
            project_id=project_id,
            workflow_id=workflow_id,
            settle_s=_MEDIA_ID_SETTLE_S,
        )
        return await self._reread_until_listed(project_id, workflow_id)

    async def _reread_until_listed(self, project_id: str, workflow_id: str) -> str | None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _MEDIA_ID_SETTLE_S
        while loop.time() < deadline:
            await asyncio.sleep(_MEDIA_ID_REREAD_S)
            try:
                read = await self._read_migrated_project(project_id)
            except Exception:  # noqa: BLE001 - one failed re-read does not end the window
                logger.info("character.workflow_media_reread_failed", exc_info=True)
                continue
            finally:
                self._fresh_project_read = None
            self._last_project_media_urls = (project_id, read.media_urls)
            if media_id := read.primary_media_ids.get(workflow_id):
                return media_id
        logger.warning(
            "character.workflow_media_unlisted",
            project_id=project_id,
            workflow_id=workflow_id,
            settle_s=_MEDIA_ID_SETTLE_S,
        )
        return None

    async def _read_primary_media_id(
        self, project_id: str, workflow_id: str, *, wait: bool
    ) -> str | None:
        # A Zzl0ze read just made for this project means the labs listing was refused (or
        # the host is pinned): reuse it and do not ask labs again (#1811).
        fresh = self._take_fresh_read(project_id)
        if fresh is not None or self.settings.flow_host == _MIGRATED_FLOW_HOST:
            return await self._zzl0ze_primary_media_id(project_id, workflow_id, fresh, wait=wait)
        try:
            listing = await self.fetch_project_listing(project_id)
        except (AuthExpiredError, WireFormatError) as exc:
            if not self._labs_project_route_refused(exc, event="character.labs_route_refused"):
                raise
            return await self._zzl0ze_primary_media_id(project_id, workflow_id, None, wait=wait)
        return _labs_primary_media_id(listing, workflow_id)

    async def workflow_primary_media_id(
        self, project_id: str, workflow_id: str, *, wait: bool = True
    ) -> str | None:
        """Flow's own primary media id for *workflow_id*, or ``None``.

        Read from Flow rather than inferred, because inferring it is what
        corrupted a body workflow: the entity exposes one thumbnail id, and
        reusing it across slots wrote the portrait's media onto the body.
        Best-effort — any fault leaves the caller to fall back. The labs listing
        answers 401/404 on an account served flow.google.com; there, and under
        ``flow_host=flow.google.com``, the id comes from ``Zzl0ze``'s item slot
        instead (#1811), as :meth:`_list_characters` routes. When no read yields
        it, the saga reports the empty id as a ``character_media_unread`` warning.
        ``wait=False`` reads once and does not wait for ``Zzl0ze`` to list it.
        """
        try:
            return await self._read_primary_media_id(project_id, workflow_id, wait=wait)
        except Exception:  # noqa: BLE001 - diagnostic read, never fatal
            logger.warning(
                "character.workflow_media_lookup_failed",
                project_id=project_id,
                workflow_id=workflow_id,
                exc_info=True,
            )
            return None

    async def _read_character_slot_entity(
        self,
        *,
        project_id: str,
        entity_id: str,
        image_reference_index: int,
    ) -> Character | None:
        """Read *entity_id* back within the 15 s settle deadline (#1938)."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _ENTITY_READBACK_SETTLE_S
        attempt = 0
        while True:
            attempt += 1
            remaining = deadline - loop.time()
            if attempt > 1 and remaining <= 0:
                return None
            try:
                coro = self.get_character(project_id, entity_id=entity_id)
                character = (
                    await asyncio.wait_for(coro, timeout=remaining) if remaining > 0 else await coro
                )
                workflow_ids = tuple(character.workflow_ids or ())
                if len(workflow_ids) > image_reference_index:
                    return character
                if loop.time() >= deadline:
                    logger.info(
                        "character.result_read_back_empty",
                        entity_id=entity_id,
                        bound_workflows=len(workflow_ids),
                        image_reference_index=image_reference_index,
                    )
                    return None
                logger.info(
                    "character.result_read_back_retry",
                    entity_id=entity_id,
                    attempt=attempt,
                    bound_workflows=len(workflow_ids),
                    image_reference_index=image_reference_index,
                )
            except Exception:  # noqa: BLE001 - a rescue must not mask the real error
                if loop.time() >= deadline:
                    logger.warning(
                        "character.result_read_back_failed",
                        entity_id=entity_id,
                        exc_info=True,
                    )
                    return None
                logger.info(
                    "character.result_read_back_retry",
                    entity_id=entity_id,
                    attempt=attempt,
                    error_in_read=True,
                )
            remaining = deadline - loop.time()
            if remaining <= 0:
                return None
            await asyncio.sleep(min(_ENTITY_READBACK_INTERVAL_S, remaining))

    async def _character_slot_from_entity(
        self,
        *,
        project_id: str,
        entity_id: str,
        image_reference_index: int,
    ) -> tuple[str, str, AnyPath | None] | None:
        """Read a generated slot's ids back off the entity, or ``None``.

        Returns ``(workflow_id, primary_media_id, local_path)`` in the shape
        :meth:`_generate_character_image_impl` returns, with ``local_path``
        always ``None`` — this path binds ids, it does not download a file.

        ``None`` means "the backend has nothing for this slot", which is the
        honest answer when a generation really did fail: the caller re-raises
        the original timeout rather than inventing a success. A fault in the
        read-back itself is swallowed for the same reason — it is a rescue
        attempt, and it must never displace the failure the user came to see.
        """
        character = await self._read_character_slot_entity(
            project_id=project_id,
            entity_id=entity_id,
            image_reference_index=image_reference_index,
        )
        if character is None:
            return None
        workflow_ids = tuple(character.workflow_ids or ())
        workflow_id = workflow_ids[image_reference_index]
        # Each workflow carries its OWN primaryMediaId; the entity carries only the
        # thumbnail. Handing the thumbnail to every slot made the body slot claim
        # the face's media, and the saga's commit_workflow then PATCHed that id
        # onto the body workflow — corrupting it (observed live 2026-09-06).
        # Reading Flow's value instead makes that commit a no-op.
        # Slot 0 IS the thumbnail by definition, so with one in hand it is not waited for.
        thumbnail = character.thumbnail_media_id if image_reference_index == 0 else None
        media_id = (
            await self.workflow_primary_media_id(project_id, workflow_id, wait=not thumbnail)
            or thumbnail
            or ""
        )

        # The ids are the character; the file is a convenience. Download it so
        # `--out-file` and `image_paths` behave the same on both hosts, but never
        # let a CDN hiccup cost the user a generation they already spent quota
        # on — a failed fetch degrades to `None`, it does not raise.
        #
        # `media.getMediaUrlRedirect` is a labs route. It answered HTTP 200 for this
        # path's portrait id on 2026-09-06, but a live character-create e2e later saw
        # it answer 401 (#1940), so the URL from the project's own `Zzl0ze` read is
        # tried first and again after a labs refusal.
        local_path: AnyPath | None = None
        if media_id:
            local_path = await self._download_character_slot_image(
                project_id=project_id,
                entity_id=entity_id,
                slot=image_reference_index,
                media_id=media_id,
            )
        return workflow_id, media_id, local_path

    async def _migrated_media_url(self, project_id: str, media_id: str) -> str | None:
        """Resolve *media_id*'s authorized HTTPS URL from a ``Zzl0ze`` read (#1940)."""
        read = self._take_fresh_read(project_id)
        if read is None:
            read = await self._read_migrated_project(project_id)
            self._fresh_project_read = None
        self._last_project_media_urls = (project_id, read.media_urls)
        return read.media_urls.get(media_id)

    async def _download_migrated(self, url: str, out_path: Path) -> AnyPath:
        """Fetch a ``Zzl0ze`` media URL at original size (#1940).

        SSRF guard: the URL comes off the wire and is fetched with session cookies, so its
        host, and the host its redirects end on, must be one of Google's download hosts.
        """
        _validate_fife_final_url(url)
        path = await self.download(_full_size_media_url(url), out_path, check_final_host=True)
        # A redirect can end on a 200 page that is not the image (a sign-in page).
        if extension_from_magic(_read_magic_header(path)) is None:
            path.unlink(missing_ok=True)
            msg = "Zzl0ze media URL returned a body that is not an image"
            raise ValueError(msg)
        return path

    async def _download_migrated_with_retry(
        self,
        *,
        project_id: str,
        entity_id: str,
        slot: int,
        media_id: str,
        out_path: Path,
        initial_url: str,
    ) -> AnyPath | None:
        """Fetch *initial_url* and retry once with a fresh ``Zzl0ze`` URL (#1938)."""
        _validate_fife_final_url(initial_url)
        try:
            return await self._download_migrated(initial_url, out_path)
        except Exception as exc:  # noqa: BLE001 - never log signed URLs
            logger.info(
                "character.result_read_back_download_retry",
                entity_id=entity_id,
                slot=slot,
                error_type=type(exc).__name__,
            )
        await asyncio.sleep(_SLOT_DOWNLOAD_RETRY_S)
        self._last_project_media_urls = None
        if refreshed := await self._migrated_media_url(project_id, media_id):
            _validate_fife_final_url(refreshed)
            try:
                return await self._download_migrated(refreshed, out_path)
            except Exception as retry_exc:  # noqa: BLE001 - never log signed URLs
                logger.warning(
                    "character.result_read_back_download_failed",
                    entity_id=entity_id,
                    slot=slot,
                    error_type=type(retry_exc).__name__,
                )
        return None

    async def _download_character_slot_image(
        self,
        *,
        project_id: str,
        entity_id: str,
        slot: int,
        media_id: str,
    ) -> AnyPath | None:
        """Download a character slot image, falling back to ``Zzl0ze`` on labs 401/404 (#1940)."""
        try:
            out_path = character_output_path(
                self.settings.output_dir,
                entity_id=entity_id,
                slot=slot,
            )
            cached = self._last_project_media_urls
            if cached is not None and cached[0] == project_id:
                if migrated_url := cached[1].get(media_id):
                    try:
                        return await self._download_migrated(migrated_url, out_path)
                    except Exception as exc:  # noqa: BLE001 - fall through to media-ID route
                        logger.warning(
                            "character.cached_media_url_download_failed",
                            entity_id=entity_id,
                            slot=slot,
                            error_type=type(exc).__name__,
                        )
            try:
                return await self.download(media_id, out_path)
            except (AuthExpiredError, WireFormatError) as exc:
                refused = self._labs_project_route_refused(
                    exc, event="character.media_labs_route_refused"
                ) or (self.settings.flow_host == _MIGRATED_FLOW_HOST and exc.status in (401, 404))
                if not refused:
                    raise
                if migrated_url := await self._migrated_media_url(project_id, media_id):
                    return await self._download_migrated_with_retry(
                        project_id=project_id,
                        entity_id=entity_id,
                        slot=slot,
                        media_id=media_id,
                        out_path=out_path,
                        initial_url=migrated_url,
                    )
                logger.warning(
                    "character.result_read_back_download_failed",
                    entity_id=entity_id,
                    slot=slot,
                    reason="migrated_media_url_missing",
                )
                return None
        except Exception:  # noqa: BLE001 - a missing file never loses the ids
            logger.warning(
                "character.result_read_back_download_failed",
                entity_id=entity_id,
                slot=slot,
                exc_info=True,
            )
            return None

    async def _generate_character_image_impl(
        self,
        *,
        project_id: str,
        entity_id: str,
        req: CharacterImageRequest,
        image_reference_index: int = 0,
        locale: str | None = None,
        format_prompt: bool = False,
    ) -> tuple[str, str, AnyPath | None]:
        """Generate a character reference image via the UI transport and return
        ``(workflow_id, primary_media_id, local_path)``.

        All generation is UI-driven (Option B passive capture) — this method
        NEVER posts directly to a generation REST endpoint.  The transport's
        ``generate_character_images`` is the only call that may trigger network
        I/O.

        The generated image is downloaded INSIDE this client boundary using the
        signed ``fifeUrl`` carried by the captured response.  That signed URL is
        used ONLY for the download and is NEVER returned to the caller or logged
        in cleartext — the saga/recorder/DB only ever see the local file path and
        stable ids (scenario #16).  When the captured response carries no
        downloadable image, ``local_path`` is ``None`` (a warning is logged) and
        the method still returns the ids so the saga can proceed.

        Args:
            project_id: Flow project that owns the character entity.
            entity_id: The CHARACTER entity whose editor will be driven.
            req: :class:`~gflow_cli.api.character.CharacterImageRequest` DTO
                (prompt, aspect, model, face_media_id, …).
            image_reference_index: 0-based slot index for the character image
                reference (0 = face/first slot).
            locale: BCP-47 locale forwarded to the UI transport so Flow renders
                in the correct language.  Defaults to ``"en-US"``.
            format_prompt: Whether to click Flow's prompt-format button before
                submitting (rewrites the prompt into Flow's character shape).

        Returns:
            ``(workflow_id, primary_media_id, local_path)`` — the two stable ids
            extracted from the first returned workflow plus the LOCAL path the
            generated image was downloaded to (``None`` if it could not be
            downloaded).  No value is a signed URL.

        Raises:
            RuntimeError: transport is ``None`` (client not entered / not set up).
            :class:`~gflow_cli.errors.WireFormatError`: the returned workflow's
                ``parentEntityId`` does not match ``entity_id`` (foreign workflow
                guard, scenario #5), or no workflows were returned.
        """
        if self.transport is None:
            msg = (
                "FlowApiClient.transport is None — call generate_character_image "
                "inside 'async with client' with a Chrome-strategy profile"
            )
            raise RuntimeError(msg)

        try:
            _raw = await self.transport.generate_character_images(  # type: ignore[attr-defined]
                project_id=project_id,
                entity_id=entity_id,
                request=req,
                image_reference_index=image_reference_index,
                # #580: caller override wins; otherwise the ACCOUNT's own locale.
                # Never "en-US" — a wrong segment bounces the character route, which
                # is how #395 presented.
                locale=locale if locale is not None else self._account_locale,
                format_prompt=format_prompt,
            )
        except TimeoutError:
            # The passive capture listens for `flowMedia:batchGenerateImages`,
            # which is the LABS wire. flow.google.com generates the portrait
            # over its own `batchexecute` (rpcid ogiZ0b) and never calls it, so
            # the listener times out on work that SUCCEEDED — measured live
            # 2026-09-06 on ci-probe, where the entity carried a workflow id and
            # a thumbnail media id the moment the timeout fired.
            #
            # Ask the backend instead of decoding an undocumented envelope. The
            # ids come off the entity itself, so the binding this method exists
            # to verify is true by construction — strictly stronger than the
            # labs path's self-reported parentEntityId.
            bound = await self._character_slot_from_entity(
                project_id=project_id,
                entity_id=entity_id,
                image_reference_index=image_reference_index,
            )
            if bound is None:
                raise
            logger.info(
                "character.result_read_back_from_entity",
                entity_id=entity_id,
                workflow_id=bound[0],
                image_reference_index=image_reference_index,
            )
            return bound
        _images, workflows = cast(
            "tuple[list[GeneratedImage], list[JsonObject]]",
            _raw,
        )

        if not workflows:
            raise WireFormatError(
                detail="generate_character_images returned no workflows",
                route="generateCharacterImage",
            )

        wf: JsonObject = workflows[0]
        parent: str | None = wf.get("parentEntityId")
        if parent != entity_id:
            # This guard is CORRECT and must stay strict: a missing/mismatched
            # parentEntityId means Flow accepted the generation but filed it as
            # an ordinary project image instead of binding it to the character
            # entity. Verified live 2026-07-27 — runs that tripped this left the
            # entity "Untitled Character" with a null thumbnail, while a bound
            # run the day before carried its thumbnail_media_id. Relaxing this
            # would report a hollow character as success.
            missing = "omitted it entirely" if parent is None else f"set it to {parent!r}"
            raise WireFormatError(
                detail=(
                    f"Flow did not bind this generation to character entity "
                    f"{entity_id!r} — the returned workflow {missing}. The image "
                    "was generated but filed as a plain project image, so the "
                    "character has no portrait. This is a Flow-side binding "
                    "failure, not a malformed response: retry, and if it "
                    "persists check whether Flow's character editor still opens "
                    "for this account."
                ),
                route="generateCharacterImage",
            )

        workflow_id: str = cast(str, wf["name"])
        media_id: str = cast(str, wf["metadata"]["primaryMediaId"])

        # ------------------------------------------------------------------
        # Download the generated image INSIDE the client boundary.
        # The signed fifeUrl lives on images[0]; it is used ONLY for the
        # download here and is NEVER returned to the saga or logged in
        # cleartext (scenario #16). The caller receives only the local path.
        # ------------------------------------------------------------------
        local_path: AnyPath | None = None
        image: GeneratedImage | None = _images[0] if _images else None
        if image is not None and image.fife_url:
            out_path = character_output_path(
                self.settings.output_dir,
                entity_id=entity_id,
                slot=image_reference_index,
            )
            local_path = await self.download_image(image, out_path)
        else:
            logger.warning(
                "character.image_no_download_url",
                entity_id=entity_id,
                workflow_id=workflow_id,
                slot=image_reference_index,
            )

        logger.info(
            "character.image_generated",
            entity_id=entity_id,
            workflow_id=workflow_id,
            slot=image_reference_index,
            saved=local_path is not None,
        )
        return workflow_id, media_id, local_path
