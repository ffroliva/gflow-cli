"""Characters on flow.google.com: the ``Zzl0ze`` project read.

The labs routes gflow used for characters (``flow.createEntity``,
``flow.projectInitialData``) are retired on this host. The migrated frontend reads a
project with one ``batchexecute`` rpc, ``Zzl0ze``, sent on project load with
``["projects/<id>", null, null, null, [1]]``. Its reply carries everything a character
needs, positionally (measured 2026-10-16,
``docs/superpowers/spikes/2026-10-16-migrated-character-lifecycle-wire.md``):

* slot 1 — workflows: ``[workflow_id, _, _, [filename, …, media_id, …], project, entity_id?]``
* slot 2 — media: ``[media_id, project, workflow_id, …, <download links>…]``
* slot 3 — the live voice catalog: ``[id, kind, "Name", [id, …, [[Name, description, …]]]]``
* slot 5 — characters: ``[project, entity_id, _, [1, name, [images, voices, personality]],
  thumbnail_media_id, [w, h], created, updated]``

``images`` is ``[[workflow_id], …]`` (slot 0 portrait, 1 body), ``voices`` is
``[[null, "<wire id>"]]`` or null, and the third cell is absent on a character that never
had a personality. A fresh character is ``[1, name, []]``. The optional flag at
``row[3][4]`` is true for an archived character and false after restoration.

Parsing is pure. Signed/capability download links are kept apart from
:class:`~gflow_cli.api.character.Character`, which by design never holds a URL.

Building a character from local files (:func:`create_from_files`, #639) drives the
character editor instead, because the host offers no other write: the first image a draft
receives creates the entity (``C4BZMd``), each image is an upload (``maseQ``) bound to it,
and each field the editor commits is one ``rzMKMb`` write that echoes the whole entity.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
from dataclasses import dataclass
from dataclasses import field as dc_field
from functools import partial
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlencode

import structlog
from playwright.async_api import Error as PlaywrightError

from gflow_cli.api._engine import engine_timeout_errors
from gflow_cli.api.character import Character, Voice, voice_from_wire
from gflow_cli.api.image import Model as ImageModel
from gflow_cli.api.refusal import quota_restate_hint
from gflow_cli.api.submit_policy import mark_possibly_billed
from gflow_cli.api.transports import migrated_composer
from gflow_cli.api.transports._common import (
    flow_host_kind,
    raise_if_known_landing,
    safe_page_url,
)
from gflow_cli.api.transports._mc_common import (
    DIALOG,
    IMAGE_MODEL_WIRE_TOKENS,
    IMAGE_STATUS_SUBMIT_RPC,
    request_body,
)
from gflow_cli.api.transports._mc_editor_gate import clear_overlays
from gflow_cli.api.transports._mc_page_guards import insert_prompt_text
from gflow_cli.api.transports._mc_refusal import (
    _submit_refusal,  # pyright: ignore[reportPrivateUsage]
)
from gflow_cli.api.transports._mc_upload_consent import UPLOAD_CONSENT_DIALOG, blocked_upload
from gflow_cli.api.transports._ui_prompt import PromptInputMixin
from gflow_cli.api.transports.batchexecute import (
    RpcError,
    discovery_head,
    parse_frames,
    rpc_errors,
)
from gflow_cli.api.video import is_media_uuid
from gflow_cli.data.redaction import scrub_secrets
from gflow_cli.errors import (
    BrowserSessionClosedError,
    ConfigurationError,
    GFlowError,
    MediaUploadRejectedError,
    NetworkError,
    ReferenceNotFoundError,
    RpcResponseUnavailableError,
    TransportTimeoutError,
    UiSelectorDriftError,
    WireFormatError,
)
from gflow_cli.redaction import redact_sensitive_text

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping
    from pathlib import Path

    from playwright.async_api import Page

log = structlog.get_logger(__name__)

PROJECT_READ_RPC = "Zzl0ze"
#: The editor's field write: ``[[project, entity, null, [1, name|null, [_, voices, notes]]],
#: [[<mask>]]]`` -> the whole entity, echoed. One rpc per committed field.
PATCH_RPC = "rzMKMb"
#: Creates the entity, fired by the FIRST image a draft character receives:
#: ``[[project, null, null, [1, "<default name>", []]]]`` -> ``[[project, entity, …]]``.
CREATE_RPC = "C4BZMd"
#: The upload; bound to a character when its request ends ``[null, null, [entity, [slot]]]``.
UPLOAD_RPC = "maseQ"

#: Editor anchors (spike ``docs/superpowers/spikes/2026-10-16-migrated-character-lifecycle-
#: wire.md``). Structural only: component tags, classes and icon ligatures, never a label.
CHARACTER_URL = "https://flow.google.com/project/{project_id}/character/{entity_id}"
#: The draft page: no name field until the first image creates the entity.
DRAFT_URL = "https://flow.google.com/project/{project_id}/character"
#: The draft footer's Upload, the create gesture (slot 0, the portrait).
FOOTER_UPLOAD = "flow-create-character-footer button:has(mat-icon:text-is('upload'))"
#: Slot chips in the preview panel: nth 0 portrait, nth 1 body.
SLOT_CHIP = "flow-slot-chip-button button"
#: The selected empty slot's own Upload, which binds into that slot. NOT the prompt box's
#: add-menu Upload, which sends no binding and only adds project media.
SLOT_UPLOAD = "flow-character-image-preview button:has(mat-icon:text-is('upload'))"
NAME_INPUT = "flow-character-form input.name-input"
PERSONALITY_INPUT = "flow-character-form textarea.personality-textarea"
#: With no voice yet the component renders one plain button; ``voice-card-start-btn`` once set.
VOICE_BUTTON = "flow-character-voice-button button"
VOICE_DIALOG = "mat-dialog-container"
VOICE_SEARCH = "input.search-input"
VOICE_OPTION = "[role='option']"
VOICE_CONFIRM = "button[class*='detail-add']"
#: Reads lag writes by seconds (up to about 60 s measured); a decision-driving re-read
#: polls this long, with margin.
READ_SETTLE_S = 90.0
#: How long a voice the editor shows may take to appear after a confirm with no reply.
VOICE_SHOWN_WAIT_S = 5.0
_POLL_S = 0.25
_REREAD_S = 8.0

_ITEMS, _MEDIA, _CHARACTERS, _VOICES = 1, 2, 5, 3
_CHARACTER_AT = "migrated.character"
_CREATE_REPLY_LOST = "migrated.character_create_reply_lost"
_CHARACTER_ROUTE = re.compile(
    r"/project/(?P<project>[0-9a-f-]{36})/character/(?P<entity>[0-9a-f-]{36})"
)


# eq=False: compared and hashed by identity; a generated hash would fail on the mapping.
@dataclass(frozen=True, eq=False)
class ProjectRead:
    characters: tuple[Character, ...]
    voices: tuple[Voice, ...]
    #: Workflow (an image item's id) -> its primary media id, from slot 1 (#1811).
    primary_media_ids: Mapping[str, str] = dc_field(default_factory=dict[str, str])
    #: Media UUID -> its authorized HTTPS URL, from slot 2 (#1940).
    media_urls: Mapping[str, str] = dc_field(default_factory=dict[str, str])
    #: How many items slot 1 held: a reply at the measured page size may be capped.
    item_count: int = 0


def _drift(payload: object, what: str, rpcid: str = PROJECT_READ_RPC) -> WireFormatError:
    return WireFormatError(
        detail=f"batchexecute {rpcid}: {what}",
        route=f"batchexecute:{rpcid}",
        discovery={"rpcid": rpcid, "payload_head": discovery_head(payload)},
    )


def _list(node: object) -> list[Any] | None:
    return cast("list[Any]", node) if isinstance(node, list) else None


def _str(node: object) -> str | None:
    return node if isinstance(node, str) and node else None


def _character_row_header(
    cells: list[Any], payload: object, rpcid: str = PROJECT_READ_RPC
) -> tuple[str, str, list[Any]]:
    info = _list(cells[3]) if len(cells) > 3 else None
    project = _str(cells[0]) if cells else None
    entity = _str(cells[1]) if len(cells) > 1 else None
    if (
        info is None
        or project is None
        or entity is None
        or len(info) < 2
        or type(info[0]) is not int
    ):
        raise _drift(payload, "a character row has no [project, entity, _, [kind, name, …]]", rpcid)
    return project, entity, info


def _workflow_ids(
    parts: list[Any], payload: object, rpcid: str = PROJECT_READ_RPC
) -> tuple[str, ...]:
    images_cell = parts[0] if parts else None
    images = _list(images_cell)
    if images_cell is not None and images is None:
        raise _drift(payload, "character images are not [[workflow_id, …], …]", rpcid)
    ids: list[str] = []
    for ref in images or []:
        cells = _list(ref)
        if cells is None:
            raise _drift(payload, "a character image ref is not [workflow_id, …]", rpcid)
        if cells and (wf := _str(cells[0])) is not None:
            ids.append(wf)
    return tuple(ids)


def _character_voice(
    parts: list[Any], payload: object, rpcid: str = PROJECT_READ_RPC
) -> str | None:
    voice_cell = parts[1] if len(parts) > 1 else None
    voice_refs = _list(voice_cell)
    if voice_cell is not None and voice_refs is None:
        raise _drift(payload, "character voice refs are not [[_, wire_id], …]", rpcid)
    voice_id: str | None = None
    if voice_refs:
        first_ref = _list(voice_refs[0])
        if first_ref is None or len(first_ref) < 2:
            raise _drift(payload, "character voice ref has no [_, wire_id]", rpcid)
        voice_id = _str(first_ref[1])
    return voice_from_wire(voice_id) if voice_id else None


def _character_parts(info: list[Any], payload: object, rpcid: str = PROJECT_READ_RPC) -> list[Any]:
    raw = info[2] if len(info) > 2 else None
    if raw is None:
        return []
    parts = _list(raw)
    if parts is None:
        raise _drift(payload, "character parts (info[2]) is not a list", rpcid)
    return parts


def _is_archived(info: list[Any]) -> bool:
    # Zzl0ze and rzMKMb carry entity_info.archived at slot 4. New rows omit it.
    return len(info) > 4 and info[4] is True


def _character(
    row: object,
    payload: object,
    rpcid: str = PROJECT_READ_RPC,
    *,
    active_only: bool = False,
) -> Character | None:
    cells = _list(row) or []
    project, entity, info = _character_row_header(cells, payload, rpcid)
    if info[0] != 1 or (active_only and _is_archived(info)):
        return None
    parts = _character_parts(info, payload, rpcid)
    workflow_ids = _workflow_ids(parts, payload, rpcid)
    voice = _character_voice(parts, payload, rpcid)
    personality = _str(parts[2]) if len(parts) > 2 else None
    return Character(
        entity_id=entity,
        display_name=_str(info[1]) or "",
        project_id=project,
        workflow_ids=workflow_ids,
        voice=voice,
        personality=personality,
        thumbnail_media_id=_str(cells[4]) if len(cells) > 4 else None,
    )


def _voice(entry: object) -> Voice | None:
    cells = _list(entry) or []
    name = _str(cells[2]) if len(cells) > 2 else None
    if name is None:
        return None
    detail = _list(cells[3]) if len(cells) > 3 else None
    labels = _list(detail[10]) if detail and len(detail) > 10 else None
    first = _list(labels[0]) if labels else None
    return Voice(name, _str(first[1]) if first and len(first) > 1 else None)


def _matches_project(payload: object, project_id: str) -> bool:
    top = _list(payload)
    if top is None or len(top) <= _CHARACTERS:
        return True
    rows = _list(top[_CHARACTERS])
    if not rows:
        return True
    projects = {_str(cells[0]) for r in rows if (cells := _list(r))}
    projects.discard(None)
    return not projects or project_id in projects


def _primary_media_ids(items: object) -> dict[str, str]:
    """Slot 1 items ``[item id, _, _, [caption, ts, archived, _, primary media id, ...], ..]``.

    Best-effort: an item of another shape is skipped, since a miss is reported upstream."""
    out: dict[str, str] = {}
    for raw in _list(items) or []:
        item = _list(raw) or []
        meta = (_list(item[3]) if len(item) > 3 else None) or []
        item_id, media_id = (
            _str(item[0]) if item else None,
            _str(meta[4]) if len(meta) > 4 else None,
        )
        # A media id is later fetched with the session's cookies: keep only UUID-shaped ones.
        if item_id and media_id and is_media_uuid(media_id):
            out[item_id] = media_id
    return out


def _media_urls(media_items: object) -> dict[str, str]:
    """Slot 2 media records ``[media id, project id, wf id, _, _, [ts, ..., url, ...]]`` (#1940).

    Best-effort: returns ``{media_id: https_url}`` for UUID-shaped media ids with an
    ``https://`` URL, skipping any other shape."""
    out: dict[str, str] = {}
    for raw in _list(media_items) or []:
        rec = _list(raw) or []
        media_id = _str(rec[0]) if rec else None
        detail = (_list(rec[5]) if len(rec) > 5 else None) or []
        url = _str(detail[5]) if len(detail) > 5 else None
        if media_id and url and is_media_uuid(media_id) and url.startswith("https://"):
            out[media_id] = url
    return out


def parse_project_read(payload: object, *, project_id: str | None = None) -> ProjectRead:
    """Parse a decoded ``Zzl0ze`` reply into characters and live voices.

    A slot that is null is an empty project (no characters yet), not drift; a slot
    whose rows do not have the measured shape raises :class:`WireFormatError` rather
    than being skipped, so a changed wire never reads as "no characters"."""
    top = _list(payload)
    if top is None or len(top) <= _CHARACTERS:
        raise _drift(payload, "the reply is not the measured 8-slot project read")
    rows = top[_CHARACTERS]
    if rows is not None and _list(rows) is None:
        raise _drift(payload, "slot 5 (characters) is not a list")
    characters = tuple(
        char
        for row in _list(rows) or []
        if (char := _character(row, payload, active_only=True)) is not None
        and (project_id is None or char.project_id == project_id)
    )
    voices = tuple(v for e in _list(top[_VOICES]) or [] if (v := _voice(e)) is not None)
    return ProjectRead(
        characters=characters,
        voices=voices,
        primary_media_ids=_primary_media_ids(top[_ITEMS]),
        media_urls=_media_urls(top[_MEDIA]),
        item_count=len(_list(top[_ITEMS]) or []),
    )


async def read_project(
    page: Page,
    project_id: str,
    *,
    timeout_s: float = 45.0,
) -> ProjectRead:
    """Navigate *page* to ``/project/<id>`` (or reload it) and parse ``Zzl0ze``."""
    is_at, rpc_reply = migrated_composer.is_at, migrated_composer.rpc_reply
    target = migrated_composer.MIGRATED_PROJECT_URL.format(project_id=project_id)

    async def trigger() -> None:
        if is_at(getattr(page, "url", ""), target):
            await page.reload(wait_until="domcontentloaded", timeout=45_000)
        else:
            await page.goto(target, wait_until="domcontentloaded", timeout=45_000)

    async def retry() -> None:
        await page.goto(target, wait_until="domcontentloaded", timeout=45_000)

    def accept(payload: object) -> bool:
        return _matches_project(payload, project_id)

    try:
        try:
            raw = await rpc_reply(
                page, PROJECT_READ_RPC, trigger, timeout_s=timeout_s, accept=accept
            )
        except (TransportTimeoutError, *engine_timeout_errors()):
            await raise_if_known_landing(page, requested=target, at=_CHARACTER_AT)
            log.warning("character.project_read_retry", project_id=project_id, timeout_s=timeout_s)
            raw = await rpc_reply(page, PROJECT_READ_RPC, retry, timeout_s=timeout_s, accept=accept)
    except engine_timeout_errors() as e:
        await raise_if_known_landing(page, requested=target, at=_CHARACTER_AT)
        raise TransportTimeoutError(
            detail=(
                f"flow.google.com navigation to {safe_page_url(target)} timed out "
                f"before {PROJECT_READ_RPC} replied (host=migrated)"
            ),
        ) from e
    except TransportTimeoutError:
        await raise_if_known_landing(page, requested=target, at=_CHARACTER_AT)
        raise
    return parse_project_read(raw, project_id=project_id)


# --- editor writes: reply readers (pure) ---------------------------------------------


def _lf(text: str) -> str:
    """The editor's textarea keeps LF line ends only; a CRLF typed in reads back as LF."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _same(field: str, got: str | None, want: str) -> bool:
    # Only the voice id changes case on the wire (canonical ``Aoede``, wire ``aoede``); a
    # name or personality must come back exactly, or a dropped case-only edit reads as set.
    if field == "voice":
        return (got or "").casefold() == want.casefold()
    if field == "personality":
        return _lf(got or "") == _lf(want)
    return got == want


def verify_patch(
    payload: object,
    *,
    entity_id: str,
    name: str | None = None,
    voice: str | None = None,
    personality: str | None = None,
) -> Character:
    """Confirm an ``rzMKMb`` echo carries what was asked, field by field.

    The editor commits on blur; success is read from the reply Flow sends back, never
    from the DOM: a field can show the typed text while the write was dropped."""
    rows = _list(payload)
    char = _character(rows[0], payload, PATCH_RPC) if rows else None
    if char is None:
        raise _drift(payload, "the reply carries no character", PATCH_RPC)
    asked = {"name": name, "voice": voice, "personality": personality}
    got = {"name": char.display_name, "voice": char.voice, "personality": char.personality}
    wrong = [
        f"{field} is {got[field]!r}, not {want!r}"
        for field, want in asked.items()
        if want is not None and not _same(field, got[field], want)
    ]
    if char.entity_id != entity_id:
        wrong.insert(0, f"it names entity {char.entity_id}, not {entity_id}")
    if wrong:
        raise _drift(payload, "the write was not applied: " + "; ".join(wrong), PATCH_RPC)
    return char


@dataclass(frozen=True)
class CreatedCharacter:
    """What an editor-built create (from files or prompts) leaves behind: the entity and
    its bound images, in slot order (portrait first). ``media_ids`` stays aligned with
    ``workflow_ids``: a media id lost with its reply is an empty string, as the catalog
    records it. ``models``, when non-empty, stays slot-aligned with ``workflow_ids`` from
    observed generation requests; empty when unobserved or built from local files."""

    entity_id: str
    workflow_ids: tuple[str, ...]
    media_ids: tuple[str, ...]
    models: tuple[str | None, ...] = ()


def created_entity(payload: object, *, project_id: str) -> str:
    """The new entity id from a ``C4BZMd`` reply, for the project it was created in."""
    rows = _list(payload) or []
    row = _list(rows[0]) if rows else None
    project = _str(row[0]) if row else None
    entity = _str(row[1]) if row and len(row) > 1 else None
    if entity is None or project != project_id:
        raise _drift(payload, f"the reply names no new entity in {project_id}", CREATE_RPC)
    return entity


def _upload_fields(payload: object) -> tuple[str | None, str | None, str | None]:
    """``(media_id, workflow_id, bound entity)`` from a ``maseQ`` reply, each or ``None``."""
    rows = _list(payload) or []
    media = _list(rows[0]) if rows else None
    workflow = _list(rows[1]) if len(rows) > 1 else None
    return (
        _str(media[0]) if media else None,
        _str(workflow[0]) if workflow else None,
        _str(workflow[5]) if workflow and len(workflow) > 5 else None,
    )


def bound_upload(payload: object, *, entity_id: str) -> tuple[str, str]:
    """``(workflow_id, media_id)`` from a ``maseQ`` reply, refusing an upload that did not
    land in ``entity_id``: the add-menu Upload binds nothing, and an image bound elsewhere
    is not this character's."""
    media_id, workflow_id, bound = _upload_fields(payload)
    if media_id is None or workflow_id is None:
        raise _drift(payload, "the reply names no media and workflow", UPLOAD_RPC)
    if bound != entity_id:
        raise _drift(
            payload, f"the upload was not bound to {entity_id} (bound to {bound})", UPLOAD_RPC
        )
    return workflow_id, media_id


def _recover_created(got: dict[str, Any], url: object, project_id: str) -> str | None:
    """The created character's id when its ``C4BZMd`` reply was lost, or ``None``.

    The upload reply says which character the image went into, and Flow moves the page to
    the new character's editor; either proves the create. Neither means nothing was
    created (an unbound upload is plain project media)."""
    if UPLOAD_RPC in got:
        bound = _upload_fields(got[UPLOAD_RPC])[2]
        if bound is not None:
            log.warning(_CREATE_REPLY_LOST, source="upload_reply")
            return bound
    match = _CHARACTER_ROUTE.search(str(url or ""))
    if match and match["project"] == project_id:
        log.warning(_CREATE_REPLY_LOST, source="page_url")
        return match["entity"]
    return None


def _names(text: str, voice: str) -> bool:
    """Whether one LINE of ``text`` is ``voice``. The voice name is an untranslated proper
    noun; the description under it is translated, so the whole text is never matched."""
    return voice.casefold() in (line.strip().casefold() for line in text.splitlines())


def _refused(got: dict[str, Any], rpcid: str) -> RpcError | None:
    reply = got.get(rpcid)
    return reply if isinstance(reply, RpcError) else None


def _refusal_error(rpcid: str, err: RpcError) -> GFlowError:
    """Flow's error frame for ``rpcid``, with its code and reasons, as a typed error."""
    detail = (
        f"flow.google.com refused {rpcid} (code={err.code}, reasons={list(err.reasons)}) "
        f"(host=migrated)"
    )
    if rpcid == UPLOAD_RPC:
        return MediaUploadRejectedError(detail=detail, route=f"batchexecute:{rpcid}")
    return WireFormatError(detail=detail, route=f"batchexecute:{rpcid}")


def _browser_error(exc: PlaywrightError, when: str) -> GFlowError:
    """A browser failure as a typed error: a closed page or a network failure keeps its own
    class; anything else (a control that never appeared) is selector drift, exit 23."""
    text = str(exc)
    if type(exc).__name__ == "TargetClosedError" or "has been closed" in text:
        return BrowserSessionClosedError(detail=f"the browser page closed {when} (host=migrated)")
    if "net::ERR_" in text:
        first_line = redact_sensitive_text(text.splitlines()[0])[:300]
        return NetworkError(detail=f"a network failure {when}: {first_line} (host=migrated)")
    return _editor_drift(exc, when)


def _unsafe_to_retry(exc: GFlowError, hint: str, *, possibly_billed: bool = True) -> GFlowError:
    """Mark ``exc`` as one a re-run must not repeat blindly: Flow may hold a character."""
    if possibly_billed:
        mark_possibly_billed(exc)
        quota_restate_hint(exc)
    else:
        exc.retryable = False
    exc.remediation_hint = f"{hint} {exc.remediation_hint or ''}".strip()
    # After a possibly billed step, a signed-out profile cannot reconcile until it signs in.
    if not (possibly_billed and exc.next_action == "reauth"):
        exc.next_action = "reconcile"
    return exc


def _editor_drift(exc: PlaywrightError, when: str) -> UiSelectorDriftError:
    first_line = redact_sensitive_text(str(exc).splitlines()[0] if str(exc) else "")[:300]
    return UiSelectorDriftError(
        detail=(
            f"the character editor did not respond {when} "
            f"({type(exc).__name__}: {first_line}) (host=migrated)"
        ),
    )


def _maybe_created_hint(entity_id: str | None, project_id: str) -> str:
    named = f" (entity {entity_id})" if entity_id else ""
    return (
        f"The portrait request left the page, so Flow may have created a character{named} "
        f"in project {project_id}. Check `gflow character list --project {project_id}` "
        f"before re-running: a re-run would create another."
    )


async def _dialog_count(page: Page, selector: str = DIALOG) -> int | None:
    try:
        return await page.locator(selector).count()
    except Exception as exc:  # noqa: BLE001 - a probe is never the failure it reports
        log.info("migrated.character_dialog_probe_failed", error=type(exc).__name__)
        return None


def _head_tail(text: str, *, head: int = 300, tail: int = 1500) -> str:
    return text if len(text) <= head + tail else f"{text[:head]} … {text[-tail:]}"


def _orphan_hint(entity_id: str, name: str, project_id: str) -> str:
    return (
        f"Flow already created this character (entity {entity_id}, named {name!r} if the "
        f"name step ran) in project {project_id}. gflow does not delete it: finish it in "
        f"Flow, or delete it there before re-running."
    )


def _upload_into(upload: Any, entity_id: str) -> Any:
    """The upload reply when it names ``entity_id``, else ``None``: an upload bound to
    nothing does not belong to a character adopted from a re-read."""
    if upload is None or isinstance(upload, RpcError):
        return None
    return upload if _upload_fields(upload)[2] == entity_id else None


# --- editor gestures ----------------------------------------------------------------


async def _batchexecute_text(response: Any) -> str | None:
    if "batchexecute" not in str(getattr(response, "url", "")):
        return None
    try:
        return await response.text()
    except Exception:  # noqa: BLE001 - an aborted body is not a frame we can read
        return None


async def _first_then_grace(first: asyncio.Event, done: asyncio.Event, grace_s: float) -> None:
    await first.wait()
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(done.wait(), timeout=grace_s)


#: Key in a replies dict for the typed refusal of an error frame, beside its RpcError.
_TYPED_REFUSAL = "refusal:typed"
#: Key in a replies dict for the canonical model token read off the outgoing generate POST.
_OBSERVED_MODEL = "generate:model"
_WIRE_ALIAS_MAP: dict[str, str] = {
    alias: model.value for model, aliases in IMAGE_MODEL_WIRE_TOKENS.items() for alias in aliases
}
_KNOWN_IMAGE_MODELS = frozenset(m.value for m in ImageModel)


def _collect_frames(got: dict[str, Any], text: str, rpcids: tuple[str, ...]) -> bool:
    """Record the first frame of each watched rpcid in ``got``, an error frame as its
    :class:`RpcError`; return whether one of them was an error frame."""
    refused = False
    for err in rpc_errors(text):
        if err.rpcid in rpcids and err.rpcid not in got:
            got[err.rpcid] = err
            refused = True
    if refused and _TYPED_REFUSAL not in got:
        if (typed := _submit_refusal(text, rpcids)) is not None:
            got[_TYPED_REFUSAL] = typed
    for rid, frame in parse_frames(text):
        if rid in rpcids and rid not in got:
            got[rid] = frame
    return refused


async def _record_rpc_response(
    response: Any,
    got: dict[str, Any],
    rpcids: tuple[str, ...],
    closed: asyncio.Event,
    first: asyncio.Event,
    done: asyncio.Event,
    trigger: str,
) -> None:
    text = await _batchexecute_text(response)
    if closed.is_set():  # a body read that outlived the collector must not change its result
        return
    _record_response_model(got, rpcids, response)
    refused = _collect_frames(got, text, rpcids) if text else False
    if refused or trigger in got:
        first.set()
    if refused or all(r in got for r in rpcids):
        done.set()


def _record_rpc_request(
    request: Any,
    got: dict[str, Any],
    rpcids: tuple[str, ...],
    closed: asyncio.Event,
    sent: set[str] | None,
) -> None:
    if closed.is_set():
        return
    url = str(getattr(request, "url", ""))
    if sent is not None and "batchexecute" in url:
        sent.update(r for r in rpcids if r in url)
    _record_observed_model(got, rpcids, request)


async def _rpc_replies(
    page: Page,
    rpcids: tuple[str, ...],
    action: Callable[[], Awaitable[None]],
    *,
    timeout_s: float,
    grace_s: float = 15.0,
    sent: set[str] | None = None,
    trigger: str = UPLOAD_RPC,
) -> dict[str, Any]:
    """Run ``action`` and collect the first reply of each rpcid, for up to ``timeout_s``.

    Returns whatever arrived; a missing rpcid is absent from the dict, never raised here.
    An error frame for a watched rpcid is returned as its :class:`RpcError` and ends the
    wait at once. By default the upload's reply (``maseQ``) alone starts the ``grace_s``
    wait for the rest: it says what was created, so a ``C4BZMd`` that
    never follows it is not waited out. A ``C4BZMd`` that arrives first does not shorten
    the upload's own budget: navigating away mid-upload would abort it. ``sent``, when
    given, collects the watched rpcids whose request left the page, so a lost reply can
    be told from a request that was never made. ``trigger`` names the reply that starts the
    grace wait: the upload by default, the generation for a prompt-built character."""
    got: dict[str, Any] = {}
    first, done = asyncio.Event(), asyncio.Event()
    closed = asyncio.Event()

    async def on_response(response: Any) -> None:
        await _record_rpc_response(response, got, rpcids, closed, first, done, trigger)

    def on_request(request: Any) -> None:
        _record_rpc_request(request, got, rpcids, closed, sent)

    page.on("response", on_response)
    page.on("request", on_request)
    try:
        await action()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(_first_then_grace(first, done, grace_s), timeout=timeout_s)
        if not all(r in got for r in rpcids):
            log.warning(
                "migrated.character_reply_missing", missing=[r for r in rpcids if r not in got]
            )
    finally:
        closed.set()
        page.remove_listener("response", on_response)
        page.remove_listener("request", on_request)
    return got


async def _settle(page: Page, *, timeout_s: float = 10.0) -> None:
    """Let a freshly loaded editor finish loading before the first interaction.

    A cold load is still fetching fonts, voice samples and the character's image while
    the app wires its handlers, and edits sent then go unanswered. Network idle, capped
    and best-effort: a page that never idles is driven anyway."""
    try:
        await page.wait_for_load_state("networkidle", timeout=int(timeout_s * 1000))
    except PlaywrightError:
        log.info("migrated.character_settle_capped", seconds=timeout_s)


async def _wait_form_loaded(page: Page, *, timeout_s: float = 15.0) -> None:
    """Wait until the editor has loaded the character into its form.

    The name input is visible but EMPTY for about 1.5 s after load, then the app fills it;
    a value typed before that is overwritten and nothing commits. Every character has a
    name (Flow gives a new one a default), so a non-empty name is the loaded signal."""
    box = page.locator(NAME_INPUT).first
    await box.wait_for(state="visible", timeout=30_000)
    for _ in range(int(timeout_s / _POLL_S)):
        if await box.input_value():
            return
        await page.wait_for_timeout(int(_POLL_S * 1000))
    raise UiSelectorDriftError(
        detail=(
            f"the character editor showed its name field but never loaded a name into it "
            f"within {timeout_s:.0f}s (host=migrated)"
        ),
    )


def _with_locale(url: str, locale: str | None) -> str:
    """Set Flow's measured ``hl`` query to the primary BCP-47 subtag."""
    primary = locale.strip().split("-", 1)[0].lower() if locale else ""
    return f"{url}?{urlencode({'hl': primary})}" if primary else url


def validate_character_locale(locale: str | None) -> str | None:
    """Validate and canonicalise a character-editor locale at its input boundary."""
    if locale is None:
        return None
    if re.fullmatch(r"[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{1,8})*", locale) is None:
        raise ValueError("locale must match BCP-47 language-subtag syntax")
    return locale.replace("_", "-")


async def _open_editor(
    page: Page, project_id: str, entity_id: str, *, locale: str | None = None
) -> None:
    await page.goto(
        _with_locale(CHARACTER_URL.format(project_id=project_id, entity_id=entity_id), locale),
        wait_until="domcontentloaded",
        timeout=45_000,
    )
    await _settle(page)
    await clear_overlays(page)
    await _wait_form_loaded(page)


async def trash_character(page: Page, project_id: str, entity_id: str) -> None:
    """Use Flow's character editor to move one character to the project Trash."""

    check_trash = "Check the project's Trash on flow.google.com before running character rm again."

    def accept(payload: object) -> bool:
        # Skip rzMKMb echoes that name another character; any other shape goes to the drift check.
        rows = _list(payload) or []
        row = _list(rows[0]) if rows else None
        if row is None or len(row) < 2:
            return True
        ids = ((_str(row[0]), project_id), (_str(row[1]), entity_id))
        return all(got is None or got == want for got, want in ids)

    try:
        await _open_editor(page, project_id, entity_id)
        button = page.locator("flow-character-edit-header button:has(mat-icon:text-is('delete'))")
        reply = await migrated_composer.rpc_reply(
            page, PATCH_RPC, button.click, timeout_s=45.0, write=True, accept=accept
        )
    except PlaywrightError as exc:
        raise _browser_error(exc, "while moving the character to Trash") from exc
    except (RpcResponseUnavailableError, TransportTimeoutError) as exc:
        raise RpcResponseUnavailableError(
            detail="Flow did not confirm whether the character moved to Trash.",
            route=f"batchexecute:{PATCH_RPC}",
            charged="no",
            remediation_hint=check_trash,
        ) from exc
    rows = _list(reply) or []
    row = _list(rows[0]) if rows else None
    if row is None:
        raise _drift(reply, "trash reply carries no character", PATCH_RPC)
    project, entity, info = _character_row_header(row, reply, PATCH_RPC)
    if project != project_id or entity != entity_id or info[0] != 1 or not _is_archived(info):
        # Flow may have trashed it anyway (#1663): never retry blindly.
        raise _unsafe_to_retry(
            _drift(
                reply, "trash reply did not confirm the requested character was archived", PATCH_RPC
            ),
            check_trash,
            possibly_billed=False,
        )


async def _commit_text(box: Any, value: str) -> None:
    await box.fill(value)
    await box.press("Tab")


async def _patch_text(
    page: Page,
    project_id: str,
    entity_id: str,
    field: tuple[str, str],
    value: str,
    timeout_s: float,
) -> None:
    """Type ``value`` into one field and confirm it from its ``rzMKMb`` echo.

    A field already showing ``value`` is left alone: the editor sends nothing for an
    unchanged field. The first edit after a create can go unanswered on a cold profile
    although the form shows the character, so an unanswered edit is redone once after a
    reload; an edit that did land then reads back as already set."""
    selector, name = field
    for attempt in (1, 2):
        box = page.locator(selector).first
        if await box.input_value() == value:
            return
        try:
            reply = await migrated_composer.rpc_reply(
                page, PATCH_RPC, partial(_commit_text, box, value), timeout_s=timeout_s
            )
        except TransportTimeoutError:
            if attempt == 2:
                raise
            log.warning("migrated.character_patch_retry", field=name)
            await _open_editor(page, project_id, entity_id)
            continue
        verify_patch(reply, entity_id=entity_id, **{name: value})
        log.info("migrated.character_patched", field=name, entity_id=entity_id)
        return


async def _voice_hits(dialog: Any, voice: str, *, timeout_s: float = 10.0) -> tuple[Any, list[int]]:
    """The options whose own line is ``voice``, read from a list that has stopped changing.

    The list re-renders while the search filters it, so an index is only meaningful once
    two consecutive snapshots agree; a list that never settles yields no hit. One
    ``all_inner_texts`` read per poll, so a slow option cannot stall the wait."""
    options = dialog.locator(VOICE_OPTION)
    previous: list[str] | None = None
    for _ in range(int(timeout_s / _POLL_S)):
        texts = await options.all_inner_texts()
        hits = [i for i, text in enumerate(texts) if _names(text, voice)]
        if texts == previous and len(hits) == 1:
            return options, hits
        previous = texts
        await asyncio.sleep(_POLL_S)
    return options, []


async def _voice_shown(page: Page, voice: str) -> bool:
    """Whether the editor's voice button names ``voice`` before ``VOICE_SHOWN_WAIT_S``
    runs out. Each read is bounded by the time left, so one slow read cannot outlast it."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + VOICE_SHOWN_WAIT_S
    while (left := deadline - loop.time()) > 0:
        try:
            text = await page.locator(VOICE_BUTTON).first.inner_text(
                timeout=max(1, int(left * 1000))
            )
        except PlaywrightError:
            text = ""
        if _names(text, voice):
            return True
        await asyncio.sleep(_POLL_S)
    return False


async def _confirm_enabled(button: Any, *, timeout_s: float = 10.0) -> bool:
    for _ in range(int(timeout_s / _POLL_S)):
        if await button.is_enabled():
            return True
        await asyncio.sleep(_POLL_S)
    return False


async def _voice_option(page: Page, voice: str) -> tuple[Any, Any]:
    """Open the picker, search ``voice``; return ``(dialog, its one option)``.

    The option is found by the voice's own name, an untranslated proper noun; only one
    locale's picker has been measured, so a miss is reported as drift (exit 23) rather
    than as a missing voice: the name list itself is validated before the browser opens."""
    await page.locator(VOICE_BUTTON).first.click()
    dialog = page.locator(VOICE_DIALOG).last
    await dialog.locator(VOICE_SEARCH).fill(voice)
    options, hits = await _voice_hits(dialog, voice)
    if len(hits) != 1:
        await page.keyboard.press("Escape")
        raise UiSelectorDriftError(
            detail=(
                f"the voice picker showed no single settled option named {voice!r} after "
                f"searching; nothing was changed (host=migrated)"
            ),
        )
    return dialog, options.nth(hits[0])


async def _confirm_voice(
    page: Page, entity_id: str, voice: str, button: Any, *, timeout_s: float
) -> None:
    try:
        reply = await migrated_composer.rpc_reply(
            page, PATCH_RPC, partial(button.click, timeout=15_000), timeout_s=timeout_s
        )
    except (PlaywrightError, TransportTimeoutError):
        # Flow can set the voice and close the picker while the click still waits, so
        # neither the click nor its reply completes. The editor's voice button is Flow's
        # own state: if it shows the voice, it is set; otherwise the failure stands.
        if not await _voice_shown(page, voice):
            raise
        log.warning("migrated.character_voice_set_without_reply", entity_id=entity_id)
        return
    verify_patch(reply, entity_id=entity_id, voice=voice)
    log.info("migrated.character_patched", field="voice", entity_id=entity_id)


async def _click_option(option: Any, voice: str) -> None:
    """Click ``option`` only if it still names ``voice``: the list can re-render between the
    settled read and the click, and a different voice must never reach the confirm."""
    text = await option.inner_text(timeout=5_000)
    if not _names(text, voice):
        raise UiSelectorDriftError(
            detail=(
                f"the voice picker's option changed before it was clicked: it no longer names "
                f"{voice!r}; nothing was changed (host=migrated)"
            ),
        )
    await option.click()


async def _pick_voice(page: Page, entity_id: str, voice: str, *, timeout_s: float) -> None:
    """Search the voice picker for ``voice``, pick its one option, confirm it.

    On a cold profile the option click can fail to take, so the confirm never becomes
    actionable. The confirm is clicked only once it is ENABLED, and a pick that never
    enables is redone once from a freshly opened picker."""
    if _names(await page.locator(VOICE_BUTTON).first.inner_text(), voice):
        return
    for attempt in (1, 2):
        dialog, option = await _voice_option(page, voice)
        await _click_option(option, voice)
        button = dialog.locator(VOICE_CONFIRM).first
        if await _confirm_enabled(button):
            await _confirm_voice(page, entity_id, voice, button, timeout_s=timeout_s)
            return
        log.warning("migrated.character_voice_retry", attempt=attempt, entity_id=entity_id)
        await page.keyboard.press("Escape")
        await page.wait_for_timeout(500)
    raise ReferenceNotFoundError(
        detail=f"the voice picker never accepted {voice!r} (2 attempts); the voice was not set"
    )


async def _patch_fields(
    page: Page,
    project_id: str,
    entity_id: str,
    *,
    name: str | None,
    personality: str | None,
    voice: str | None,
    timeout_s: float,
) -> None:
    url = CHARACTER_URL.format(project_id=project_id, entity_id=entity_id)
    if not migrated_composer.is_at(getattr(page, "url", ""), url):
        await page.goto(url, wait_until="domcontentloaded", timeout=45_000)
        await _settle(page)
    await clear_overlays(page)
    await _wait_form_loaded(page)
    personality = _lf(personality) if personality is not None else None
    fields = (((NAME_INPUT, "name"), name), ((PERSONALITY_INPUT, "personality"), personality))
    for field, value in fields:
        if value is not None:
            await _patch_text(page, project_id, entity_id, field, value, timeout_s)
    if voice is not None:
        await _pick_voice(page, entity_id, voice, timeout_s=timeout_s)


async def patch_character(
    page: Page,
    project_id: str,
    entity_id: str,
    *,
    name: str | None = None,
    personality: str | None = None,
    voice: str | None = None,
    timeout_s: float = 30.0,
) -> None:
    """Set a character's name, personality and voice through its editor.

    Each field is committed by the editor's own gesture and confirmed from its own
    ``rzMKMb`` echo. A browser timeout (a control that never appeared) is selector drift,
    exit 23; a closed page or a network failure keeps its own error class."""
    try:
        await _patch_fields(
            page,
            project_id,
            entity_id,
            name=name,
            personality=personality,
            voice=voice,
            timeout_s=timeout_s,
        )
    except PlaywrightError as exc:
        raise _browser_error(exc, "while editing the character") from exc


async def _choose_file(page: Page, selector: str, path: Path) -> None:
    async with page.expect_file_chooser(timeout=15_000) as chooser:
        await page.locator(selector).first.click()
    await (await chooser.value).set_files(str(path))


async def _character_ids(page: Page, project_id: str) -> set[str]:
    return {c.entity_id for c in (await read_project(page, project_id)).characters}


async def _settled_refs(page: Page, project_id: str, entity_id: str, want: int) -> tuple[str, ...]:
    """Re-read the project until the entity lists ``want`` images or the settle window ends;
    return what the last read showed. Reads lag writes, so one early read decides nothing."""
    deadline = asyncio.get_running_loop().time() + READ_SETTLE_S
    while True:
        read = await read_project(page, project_id)
        char = next((c for c in read.characters if c.entity_id == entity_id), None)
        refs = char.workflow_ids if char else ()
        if len(refs) >= want or asyncio.get_running_loop().time() >= deadline:
            return refs
        await asyncio.sleep(_REREAD_S)


async def _created_since(page: Page, project_id: str, known: set[str]) -> str | None:
    """The one character the project gained since ``known``, read until the settle window
    ends (reads lag writes); ``None`` when none appeared. Two new ones are refused: which
    is this run's cannot be told."""
    deadline = asyncio.get_running_loop().time() + READ_SETTLE_S
    while True:
        new = sorted((await _character_ids(page, project_id)) - known)
        if len(new) > 1:
            raise _drift(
                None,
                f"both create replies were lost and the project gained {len(new)} characters "
                f"({', '.join(new)}); not creating another",
                CREATE_RPC,
            )
        if new:
            return new[0]
        if asyncio.get_running_loop().time() >= deadline:
            return None
        await asyncio.sleep(_REREAD_S)


async def _open_draft(page: Page, project_id: str, *, locale: str | None = None) -> None:
    await page.goto(
        _with_locale(DRAFT_URL.format(project_id=project_id), locale),
        wait_until="domcontentloaded",
        timeout=45_000,
    )
    # labs.google answers with a server redirect, so the URL is final here. A sign-in or
    # other client-side landing is diagnosed later, once a readiness wait has failed.
    if flow_host_kind(page.url) == "labs":
        raise ConfigurationError(
            detail=(
                "creating a character is driven on flow.google.com's character editor; this "
                "project opened on labs.google, where it is not ported yet (#639)"
            ),
            remediation_hint=(
                "For a prompt-generated character on this account, set "
                "GFLOW_CLI_FLOW_HOST=labs.google so gflow runs the labs path instead; "
                "building from --image is not ported to labs.google."
            ),
        )


async def _create_attempt(
    page: Page, project_id: str, portrait: Path, sent: set[str]
) -> tuple[dict[str, Any], set[str]]:
    """One portrait upload from a fresh draft: the replies that came, and which of the
    create and upload requests left the page.

    An account's first upload is held behind Flow's one-time "rights to use this image"
    dialog, and Flow sends nothing until a person accepts it (#719). A dialog that opened
    after the file was chosen while no request left the page is reported as that, not
    retried: the dialogs are counted, never matched, as ``_mc_upload_frame`` does."""
    await _open_draft(page, project_id)
    await clear_overlays(page)
    await page.locator(FOOTER_UPLOAD).first.wait_for(state="visible", timeout=30_000)
    dialogs_before = await _dialog_count(page)
    consent_before = await _dialog_count(page, UPLOAD_CONSENT_DIALOG)
    upload = partial(_choose_file, page, FOOTER_UPLOAD, portrait)
    got = await _rpc_replies(page, (CREATE_RPC, UPLOAD_RPC), upload, timeout_s=90, sent=sent)
    dialogs_after = await _dialog_count(page) if not got and not sent else None
    if dialogs_before is not None and dialogs_after is not None and dialogs_after > dialogs_before:
        consent_after = await _dialog_count(page, UPLOAD_CONSENT_DIALOG)
        consent = (
            consent_before is not None
            and consent_after is not None
            and consent_after > consent_before
        )
        raise blocked_upload(
            consent,
            f"a dialog opened after the portrait was chosen and no {UPLOAD_RPC} request "
            "left the page",
            route=f"batchexecute:{UPLOAD_RPC}",
            noun="image",
        )
    return got, sent


async def _created_id(
    page: Page, project_id: str, attempt: tuple[dict[str, Any], set[str]], known: set[str]
) -> str | None:
    """The entity an attempt created, proven by its own reply, the upload reply or the
    page; ``None`` only when no create or upload request left the page.

    A refused create or upload is raised with Flow's reason. A request that left the page
    with no reply that proves the outcome is not retried: a character may exist, and one
    the project gained since the run began cannot be tied to this upload, so it is named
    and left unedited."""
    got, sent = attempt
    if (refusal := _refused(got, CREATE_RPC)) is not None:
        raise _refusal_error(CREATE_RPC, refusal)
    if CREATE_RPC in got:
        entity_id: str | None = created_entity(got[CREATE_RPC], project_id=project_id)
    else:
        entity_id = _recover_created(got, getattr(page, "url", ""), project_id)
    if (refusal := _refused(got, UPLOAD_RPC)) is not None:
        raise _unsafe_to_retry(
            _refusal_error(UPLOAD_RPC, refusal),
            _maybe_created_hint(entity_id, project_id),
            possibly_billed=False,
        )
    if entity_id is not None or not sent:
        return entity_id
    candidate = await _created_since(page, project_id, known)
    raise _unsafe_to_retry(
        _drift(
            None,
            "the portrait upload left the page but no reply proved what it created",
            CREATE_RPC,
        ),
        _maybe_created_hint(candidate, project_id),
        possibly_billed=False,
    )


async def _attempt_once(
    page: Page, project_id: str, portrait: Path, known: set[str]
) -> tuple[str | None, dict[str, Any]]:
    """One create attempt, with its failures classified: before any request left the page
    nothing exists; after one did, a character may exist and the error is not retryable."""
    draft = DRAFT_URL.format(project_id=project_id)
    # Owned here, not by the attempt: a gesture can fail after its request left the page,
    # and that request decides whether a character may already exist.
    sent: set[str] = set()
    after_upload = _maybe_created_hint(None, project_id)
    try:
        got, _ = await _create_attempt(page, project_id, portrait, sent)
    except PlaywrightError as exc:
        if sent:
            raise _unsafe_to_retry(
                _browser_error(exc, "after the portrait upload"),
                after_upload,
                possibly_billed=False,
            ) from exc
        await raise_if_known_landing(page, requested=draft, at=_CHARACTER_AT)
        raise _charged_nothing(_browser_error(exc, "before the character was created")) from exc
    try:
        return await _created_id(page, project_id, (got, sent), known), got
    except PlaywrightError as exc:
        raise _unsafe_to_retry(
            _browser_error(exc, "after the portrait upload"),
            after_upload,
            possibly_billed=False,
        ) from exc
    except GFlowError as exc:
        if exc.retryable is not False:  # not already marked, with the entity id
            _unsafe_to_retry(exc, after_upload, possibly_billed=False)
        raise


async def _create_entity(page: Page, project_id: str, portrait: Path) -> tuple[str, Any]:
    """Create the character by uploading its portrait; return its id and the upload reply
    (``None`` when that reply was lost)."""
    try:
        await _open_draft(page, project_id)
        # The characters already here, so one a lost-reply create made can be named
        # rather than created again.
        known = await _character_ids(page, project_id)
    except PlaywrightError as exc:
        draft = DRAFT_URL.format(project_id=project_id)
        await raise_if_known_landing(page, requested=draft, at=_CHARACTER_AT)
        raise _charged_nothing(_browser_error(exc, "before the character was created")) from exc
    for attempt in (1, 2):
        entity_id, got = await _attempt_once(page, project_id, portrait, known)
        if entity_id is not None:
            return entity_id, _upload_into(got.get(UPLOAD_RPC), entity_id)
        log.warning("migrated.character_create_retry", attempt=attempt, project_id=project_id)
    raise _unsafe_to_retry(
        _drift(None, "uploading the portrait created no character (2 attempts)", CREATE_RPC),
        _maybe_created_hint(None, project_id),
        possibly_billed=False,
    )


async def _upload_body(
    page: Page, project_id: str, entity_id: str, body: Path
) -> tuple[str, str | None]:
    """Upload ``body`` into slot 1. A lost reply is settled by a re-read: bound means done
    (a blind retry would bind a second copy); unbound earns exactly one retry. A refusal
    is raised with Flow's reason."""
    for attempt in (1, 2):
        await page.locator(SLOT_CHIP).nth(1).click()
        await page.locator(SLOT_UPLOAD).first.wait_for(state="visible", timeout=15_000)
        upload = partial(_choose_file, page, SLOT_UPLOAD, body)
        got = await _rpc_replies(page, (UPLOAD_RPC,), upload, timeout_s=90)
        if (refusal := _refused(got, UPLOAD_RPC)) is not None:
            raise _refusal_error(UPLOAD_RPC, refusal)
        if UPLOAD_RPC in got:
            return bound_upload(got[UPLOAD_RPC], entity_id=entity_id)
        refs = await _settled_refs(page, project_id, entity_id, want=2)
        if len(refs) >= 2:
            log.info("migrated.character_upload_bound_without_reply", slot=1)
            return refs[1], None  # bound, but the lost reply took its media id with it
        log.warning("migrated.character_upload_unbound", slot=1, attempt=attempt)
        if attempt == 1:
            await _open_editor(page, project_id, entity_id)
    raise MediaUploadRejectedError(
        detail=f"flow.google.com never bound {body.name} as the body image (2 attempts)"
    )


async def _bound_portrait(page: Page, project_id: str, entity_id: str, portrait: Path) -> str:
    """The portrait's workflow id read back, for a create whose upload reply was lost."""
    refs = await _settled_refs(page, project_id, entity_id, want=1)
    if not refs:
        raise MediaUploadRejectedError(
            detail=f"flow.google.com created the character but bound no {portrait.name}"
        )
    await _open_editor(page, project_id, entity_id)
    return refs[0]


async def _follow_to_editor(page: Page, entity_id: str) -> None:
    """Let the app finish its own move to the editor before navigating there. A create
    recovered from the upload reply can leave the page on the draft; the character exists
    and the editor is opened directly next, so that is not a failed create."""
    try:
        await page.wait_for_url(f"**/character/{entity_id}*", timeout=30_000)
    except engine_timeout_errors():
        log.info("migrated.character_route_not_followed", entity_id=entity_id)


@dataclass(frozen=True)
class _Fill:
    name: str
    portrait: Path
    body: Path | None
    personality: str | None
    voice: str | None


async def _fill_character(
    page: Page, project_id: str, entity_id: str, upload: Any, fill: _Fill
) -> CreatedCharacter:
    """Name the created character, then add its body image and voice.

    The editor is always reopened by direct navigation: the in-app draft-to-editor switch
    after a create often never loads the name, while a direct load fills the form in
    about 2 s. Media ids stay slot-aligned with the workflow ids; one lost with its upload
    reply is an empty string."""
    workflows: list[str] = []
    media: list[str] = []
    if upload is not None:
        wf, mid = bound_upload(upload, entity_id=entity_id)
        workflows.append(wf)
        media.append(mid)
    await _follow_to_editor(page, entity_id)
    await _open_editor(page, project_id, entity_id)
    await patch_character(page, project_id, entity_id, name=fill.name, personality=fill.personality)
    if not workflows:
        workflows.append(await _bound_portrait(page, project_id, entity_id, fill.portrait))
        media.append("")
    if fill.body is not None:
        wf, body_media = await _upload_body(page, project_id, entity_id, fill.body)
        workflows.append(wf)
        media.append(body_media or "")
    if fill.voice is not None:
        await patch_character(page, project_id, entity_id, voice=fill.voice)
    return CreatedCharacter(entity_id, tuple(workflows), tuple(media))


async def create_from_files(
    page: Page,
    project_id: str,
    *,
    name: str,
    portrait: Path,
    body: Path | None = None,
    personality: str | None = None,
    voice: str | None = None,
) -> CreatedCharacter:
    """Build a character from local images through the character editor.

    The order is forced by the host: a character only exists once its first image does,
    so the portrait upload creates it; the name is set immediately after, so anything
    that fails later leaves an identifiable character; then the body, then the voice.
    Nothing here deletes: a failure after the create names the entity in the error and is
    marked not retryable, since a re-run would create a second character."""
    entity_id, upload = await _create_entity(page, project_id, portrait)
    log.info("migrated.character_created", entity_id=entity_id, project_id=project_id)
    fill = _Fill(name=name, portrait=portrait, body=body, personality=personality, voice=voice)
    return await finish_created(
        _fill_character(page, project_id, entity_id, upload, fill),
        entity_id=entity_id,
        name=name,
        project_id=project_id,
        possibly_billed=False,
    )


async def finish_created(
    steps: Awaitable[CreatedCharacter],
    *,
    entity_id: str,
    name: str,
    project_id: str,
    possibly_billed: bool,
) -> CreatedCharacter:
    """Run the steps after a create; any failure names the entity and is not retryable.
    Nothing here deletes: a re-run would create a second character."""
    hint = _orphan_hint(entity_id, name, project_id)
    try:
        return await steps
    except PlaywrightError as exc:
        # A browser failure is not a GFlowError: on its own it would surface unclassified
        # and lose the id of a character Flow already holds. The call log's END names why
        # the action waited (disabled, intercepted by …), so its head and tail are kept.
        log.warning(
            "migrated.character_orphaned",
            entity_id=entity_id,
            project_id=project_id,
            playwright=_head_tail(scrub_secrets(str(exc))),
        )
        raise _unsafe_to_retry(
            _browser_error(exc, "after the create"), hint, possibly_billed=possibly_billed
        ) from exc
    except GFlowError as exc:
        log.warning("migrated.character_orphaned", entity_id=entity_id, project_id=project_id)
        _unsafe_to_retry(exc, hint, possibly_billed=possibly_billed)
        raise


# --- a character generated from prompts (#1587) ---------------------------------------
#: Spike ``scripts/dev/spike_migrated_character_face_prompt.py``: on the
#: draft page a typed prompt and the generate button create the entity (``C4BZMd``) and
#: generate the portrait into it (``ogiZ0b``, about 16 s); on the editor the body chip
#: selects slot 1 and the same box generates into it.
GENERATE_RPC = "ogiZ0b"
_MODEL_REQUEST_RPCS = (GENERATE_RPC, IMAGE_STATUS_SUBMIT_RPC)
PROMPT_BOX = "flow-character-prompt-box .ProseMirror[contenteditable='true']"
GENERATE_BUTTON = "flow-generate-icon-button button:has(mat-icon:text-is('arrow_forward'))"
BODY_CHIP = "flow-slot-chip-button:has(mat-icon:text-is('accessibility_new')) button"
GENERATE_TIMEOUT_S = 180.0
#: Same preamble the labs editor path sends (``_ui_common._BODY_TRIPTYCH_PREAMBLE``).
BODY_PREAMBLE = (
    "Full-body triptych in three angles: front, side (3/4), and back. "
    "High resolution, uniform studio lighting, consistent anatomical proportions "
    "across all angles, solid white background. "
)


def _canonical_wire_model(wire_token: str) -> str:
    return _WIRE_ALIAS_MAP.get(wire_token, wire_token)


def _submit_entry_models(rpcid: str, raw_inner: str) -> list[str] | None:
    inner = _list(json.loads(raw_inner))
    if inner is None:
        return None
    slot = 1 if rpcid == GENERATE_RPC else 0
    entries = _list(inner[slot]) if len(inner) > slot else None
    if not entries:
        return None
    models: list[str] = []
    for entry in entries:
        fields = _list(entry)
        token = _str(fields[5]) if fields is not None and len(fields) > 5 else None
        models.append(token or "")
    return models


def _frame_submit_models(frame: object) -> tuple[bool, list[str] | None]:
    cells = _list(frame)
    if not cells or len(cells) < 2:
        return False, None
    rpcid = _str(cells[0])
    if rpcid not in _MODEL_REQUEST_RPCS:
        return False, None
    raw_inner = _str(cells[1])
    if raw_inner is None:
        return True, None
    return True, _submit_entry_models(rpcid, raw_inner)


def _image_submit_models(body: str) -> list[str] | None:
    start = body.find("f.req=")
    if start < 0:
        return None
    try:
        outer, _ = json.JSONDecoder().raw_decode(body, start + len("f.req="))
        models: list[str] = []
        found = False
        for batch in _list(outer) or ():
            for frame in _list(batch) or ():
                matched, parsed = _frame_submit_models(frame)
                if matched:
                    if parsed is None:
                        return None
                    models.extend(parsed)
                    found = True
    except (ValueError, IndexError, TypeError):
        return None
    return models if found else None


def _observed_generate_model(request: Any) -> str | None:
    body = request_body(request)
    if not body:
        return None
    raw_models = _image_submit_models(body)
    if not raw_models or any(not m for m in raw_models):
        return None
    canonical = {_canonical_wire_model(m) for m in raw_models}
    if len(canonical) != 1:
        return None
    model = next(iter(canonical))
    # Z9cAtf's request layout is unmeasured: only a known model token counts as one.
    return model if model in _KNOWN_IMAGE_MODELS else None


def _record_response_model(got: dict[str, Any], rpcids: tuple[str, ...], response: Any) -> None:
    if (req := getattr(response, "request", None)) is not None:
        _record_observed_model(got, rpcids, req)


def _record_observed_model(got: dict[str, Any], rpcids: tuple[str, ...], request: Any) -> None:
    if GENERATE_RPC not in rpcids or _OBSERVED_MODEL in got:
        return
    url = str(getattr(request, "url", ""))
    if "batchexecute" not in url or not any(rpc in url for rpc in _MODEL_REQUEST_RPCS):
        return
    if (model := _observed_generate_model(request)) is not None:
        got[_OBSERVED_MODEL] = model


def _observed_model(got: dict[str, Any]) -> str | None:
    model = got.get(_OBSERVED_MODEL)
    return model if isinstance(model, str) and model else None


def generated_image(payload: object) -> tuple[str, str] | None:
    """``(workflow_id, media_id)`` from an ``ogiZ0b`` reply, or ``None`` for any other
    shape: the ids are then read back off the entity instead."""
    rows = _list(payload) or []
    first = _list(rows[0]) if rows else None
    item = _list(first[0]) if first else None
    media = _str(item[0]) if item else None
    workflow = _str(item[2]) if item and len(item) > 2 else None
    return (workflow, media) if workflow and media else None


async def _generate(
    page: Page,
    prompt: str,
    rpcids: tuple[str, ...],
    sent: set[str] | None = None,
    *,
    format_prompt: bool = False,
) -> dict[str, Any]:
    """Replace the prompt box's text with ``prompt`` (the body slot pre-fills a template)
    and click generate; return the replies collected."""
    box = page.locator(PROMPT_BOX).first
    await box.wait_for(state="visible", timeout=30_000)
    await box.click()
    await page.keyboard.press("ControlOrMeta+a")
    await page.keyboard.press("Backspace")
    # insert_text, not type: a newline typed is an Enter, which would generate early.
    await insert_prompt_text(page, prompt, selector=PROMPT_BOX, replace=True)
    if format_prompt:
        await page.wait_for_timeout(500)
        await PromptInputMixin().format_character_prompt(page, prompt_box=box, typed_text=prompt)
    click = page.locator(GENERATE_BUTTON).first.click
    return await _rpc_replies(
        page, rpcids, click, timeout_s=GENERATE_TIMEOUT_S, sent=sent, trigger=GENERATE_RPC
    )


def _generation_refusal(got: dict[str, Any]) -> GFlowError | None:
    """A refused ``ogiZ0b`` typed as the other migrated submits type it (unusual activity,
    content policy exit 5), else as Flow's raw error frame."""
    err = _refused(got, GENERATE_RPC)
    if err is None:
        return None
    typed = got.get(_TYPED_REFUSAL)
    return typed if isinstance(typed, GFlowError) else _refusal_error(GENERATE_RPC, err)


def _charged_nothing(exc: GFlowError) -> GFlowError:
    """No request left the page, so nothing was created or spent."""
    exc.charged = "no"
    return exc


async def _prompt_created_id(
    page: Page, project_id: str, got: dict[str, Any], sent: set[str], known: set[str]
) -> str:
    if (refusal := _refused(got, CREATE_RPC)) is not None:
        raise _refusal_error(CREATE_RPC, refusal)
    if CREATE_RPC in got:
        entity_id: str | None = created_entity(got[CREATE_RPC], project_id=project_id)
    else:
        entity_id = _recover_created(got, getattr(page, "url", ""), project_id)
    if entity_id is not None:
        return entity_id
    if not sent:
        raise _charged_nothing(
            _drift(None, "the generate click sent no request; nothing was created", CREATE_RPC)
        )
    candidate = await _created_since(page, project_id, known)
    raise _unsafe_to_retry(
        _drift(
            None,
            "the portrait request left the page but no reply proved what it created",
            CREATE_RPC,
        ),
        _maybe_created_hint(candidate, project_id),
    )


async def _create_from_prompt(
    page: Page,
    project_id: str,
    prompt: str,
    *,
    format_prompt: bool = False,
    locale: str | None = None,
) -> tuple[str, Any, str | None]:
    """Create the character by generating its portrait on the draft page; return its id,
    the generation reply (``None`` when lost), and the model observed on the outgoing
    generate request (``None`` when unobserved). Never retried: a second click would spend
    quota again and may create a second character."""
    draft = DRAFT_URL.format(project_id=project_id)
    sent: set[str] = set()
    after_request = _maybe_created_hint(None, project_id)
    try:
        # The project read navigates to the project page, so it must come before the draft.
        known = await _character_ids(page, project_id)
        await _open_draft(page, project_id, locale=locale)
        await clear_overlays(page)
        got = await _generate(
            page,
            prompt,
            (CREATE_RPC, GENERATE_RPC),
            sent,
            format_prompt=format_prompt,
        )
    except PlaywrightError as exc:
        if sent:
            raise _unsafe_to_retry(
                _browser_error(exc, "after the portrait request"), after_request
            ) from exc
        await raise_if_known_landing(page, requested=draft, at=_CHARACTER_AT)
        raise _charged_nothing(_browser_error(exc, "before the character was created")) from exc
    except GFlowError as exc:
        if not sent:
            _charged_nothing(exc)
        raise
    try:
        entity_id = await _prompt_created_id(page, project_id, got, sent, known)
    except PlaywrightError as exc:
        raise _unsafe_to_retry(
            _browser_error(exc, "after the portrait request"), after_request
        ) from exc
    except GFlowError as exc:
        # Skip an error already marked here with the entity id (it reads "maybe"); a
        # signed-out reread arrives not retryable but "no", though the request left (#2042).
        if sent and (exc.retryable is not False or exc.charged == "no"):
            _unsafe_to_retry(exc, after_request)
        raise
    if (refusal := _generation_refusal(got)) is not None:
        raise _unsafe_to_retry(refusal, _maybe_created_hint(entity_id, project_id))
    return entity_id, got.get(GENERATE_RPC), _observed_model(got)


async def _generate_body(
    page: Page,
    project_id: str,
    entity_id: str,
    prompt: str,
    *,
    format_prompt: bool = False,
) -> tuple[str, str, str | None]:
    """Generate the body into slot 1; the read-back, not the reply, proves it bound there."""
    await page.locator(BODY_CHIP).first.click()
    # The empty body slot shows its upload control once it is the active slot; typing
    # before then would land in the portrait's prompt.
    await page.locator(SLOT_UPLOAD).first.wait_for(state="visible", timeout=15_000)
    got = await _generate(
        page, BODY_PREAMBLE + prompt, (GENERATE_RPC,), format_prompt=format_prompt
    )
    if (refusal := _generation_refusal(got)) is not None:
        raise refusal
    refs = await _settled_refs(page, project_id, entity_id, want=2)
    if len(refs) < 2:
        raise _drift(None, "the body generation bound no second image", GENERATE_RPC)
    ids = generated_image(got.get(GENERATE_RPC))
    return refs[1], ids[1] if ids and ids[0] == refs[1] else "", _observed_model(got)


@dataclass(frozen=True)
class _PromptFill:
    name: str
    body_prompt: str | None
    personality: str | None
    voice: str | None


async def _fill_generated(
    page: Page,
    project_id: str,
    entity_id: str,
    reply: Any,
    fill: _PromptFill,
    *,
    format_prompt: bool = False,
    locale: str | None = None,
    portrait_model: str | None = None,
) -> CreatedCharacter:
    """Name the generated character, then generate its body and set its voice."""
    ids = generated_image(reply)
    await _follow_to_editor(page, entity_id)
    await _open_editor(page, project_id, entity_id, locale=locale)
    await patch_character(page, project_id, entity_id, name=fill.name, personality=fill.personality)
    if ids is None:
        refs = await _settled_refs(page, project_id, entity_id, want=1)
        if not refs:
            raise _drift(None, "the character holds no generated portrait", GENERATE_RPC)
        ids = (refs[0], "")
        await _open_editor(page, project_id, entity_id, locale=locale)
    workflows, media, models = [ids[0]], [ids[1]], [portrait_model]
    if fill.body_prompt is not None:
        wf, body_media, body_model = await _generate_body(
            page,
            project_id,
            entity_id,
            fill.body_prompt,
            format_prompt=format_prompt,
        )
        workflows.append(wf)
        media.append(body_media)
        models.append(body_model)
    if fill.voice is not None:
        await patch_character(page, project_id, entity_id, voice=fill.voice)
    observed = tuple(models) if any(m is not None for m in models) else ()
    return CreatedCharacter(entity_id, tuple(workflows), tuple(media), observed)


async def create_from_prompts(
    page: Page,
    project_id: str,
    *,
    name: str,
    face_prompt: str,
    body_prompt: str | None = None,
    personality: str | None = None,
    voice: str | None = None,
    format_prompt: bool = False,
    locale: str | None = None,
) -> CreatedCharacter:
    """Generate a character from prompts through the character editor (image quota, no
    credits). The portrait generation creates it; then the name, the body, the voice."""
    entity_id, reply, portrait_model = await _create_from_prompt(
        page,
        project_id,
        face_prompt,
        format_prompt=format_prompt,
        locale=locale,
    )
    log.info("migrated.character_created", entity_id=entity_id, project_id=project_id)
    fill = _PromptFill(name=name, body_prompt=body_prompt, personality=personality, voice=voice)
    return await finish_created(
        _fill_generated(
            page,
            project_id,
            entity_id,
            reply,
            fill,
            format_prompt=format_prompt,
            locale=locale,
            portrait_model=portrait_model,
        ),
        entity_id=entity_id,
        name=name,
        project_id=project_id,
        possibly_billed=True,
    )


__all__ = [
    "CREATE_RPC",
    "GENERATE_RPC",
    "PATCH_RPC",
    "PROJECT_READ_RPC",
    "UPLOAD_RPC",
    "CreatedCharacter",
    "ProjectRead",
    "bound_upload",
    "create_from_files",
    "create_from_prompts",
    "created_entity",
    "finish_created",
    "generated_image",
    "parse_project_read",
    "patch_character",
    "read_project",
    "verify_patch",
]
