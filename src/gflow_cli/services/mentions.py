from __future__ import annotations

import dataclasses
import hashlib
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, TypeVar, cast

import structlog

from gflow_cli.api._engine import retryable_engine_errors
from gflow_cli.config import get_settings
from gflow_cli.errors import (
    ConfigurationError,
    DataStoreError,
    GFlowError,
    MentionIndexUnavailableError,
    ReferenceNotFoundError,
)

if TYPE_CHECKING:
    # Avoid circular imports for type hints
    from gflow_cli.api.client import FlowApiClient

log = structlog.get_logger("mentions")


@dataclass
class MentionToken:
    start_idx: int
    end_idx: int
    candidate_text: str


@dataclass
class IndexEntry:
    id: str
    name: str
    kind: str  # "entity" or "media"
    # False only when we KNOW a character entity has no reference images (its
    # workflow_ids are empty). Such an entity cannot stage as a referenceEntity,
    # so tagging it would fail deep in the UI attach with a cryptic
    # WireFormatError. Defaults True so entries built from shapes that don't
    # carry the info (dict fixtures, media assets) are never falsely rejected —
    # the runtime integrity guard remains the last-resort safety net.
    has_reference_images: bool = True


class AssetIndex:
    def __init__(
        self,
        entities: list[Any] | None = None,
        media_assets: list[Any] | None = None,
        *,
        characters_unavailable: bool = False,
        migrated_catalog: bool = False,
    ) -> None:
        self.entries: list[IndexEntry] = []
        # True when the character catalog could not be read and the caller allowed
        # it (#723, image path only): an unmatched mention then becomes a character
        # named by its first word, attached through the composer's ``@`` picker.
        self.characters_unavailable = characters_unavailable
        self.migrated_catalog = migrated_catalog

        for e in entities or []:
            if hasattr(e, "entity_id") and hasattr(e, "display_name"):
                self.entries.append(
                    IndexEntry(
                        id=str(e.entity_id),
                        name=str(e.display_name),
                        kind="entity",
                        # Character.workflow_ids is empty for a bare, image-less
                        # entity — not taggable.
                        has_reference_images=bool(getattr(e, "workflow_ids", None)),
                    )
                )
            elif isinstance(e, dict):
                d = cast(dict[str, Any], e)
                entity_id = d.get("entityId")
                info = d.get("entityInfo")
                info_dict = cast(dict[str, Any], info) if isinstance(info, dict) else {}
                display_name = info_dict.get("displayName")
                if entity_id and display_name:
                    self.entries.append(
                        IndexEntry(id=str(entity_id), name=str(display_name), kind="entity")
                    )

        for m in media_assets or []:
            if isinstance(m, dict):
                dm = cast(dict[str, Any], m)
                media_id = dm.get("media_id") or dm.get("flow_media_id")
                display_name = dm.get("display_name")
                if media_id and display_name:
                    self.entries.append(
                        IndexEntry(id=str(media_id), name=str(display_name), kind="media")
                    )

    @classmethod
    async def build_for_project(
        cls, client: FlowApiClient, project_id: str, *, characters_optional: bool = False
    ) -> AssetIndex:
        """Build the mention index from the character and media catalog sources.

        Only called once a prompt has been found to contain an ``@mention``
        (see ``resolve_and_apply``) — a mention-free prompt never reaches here,
        so its sources are never queried. A source that loads fine with zero
        rows is a legitimate empty catalog, not an outage, and is returned as
        such. A source that raises a transport or store error is an outage:
        fail closed with ``MentionIndexUnavailableError`` (naming which source)
        instead of silently degrading to an empty index, which would make an
        outage indistinguishable from "no matching asset".

        On flow.google.com, this reads the same active catalog as the character commands.
        If the character listing is unavailable, ``characters_optional`` lets images
        use the composer's by-name picker, which verifies the selected chip's kind (#723).
        """
        entities: list[Any] = []
        characters_unavailable = False
        catalog_route = None
        try:
            # With flow_host=auto, the reply's route identifies the catalog we read.
            entities, catalog_route = await client._list_characters(  # noqa: SLF001  # pyright: ignore[reportPrivateUsage]
                project_id
            )
        except (GFlowError, *retryable_engine_errors()) as exc:
            if not characters_optional:
                raise MentionIndexUnavailableError(
                    detail="the character source is unavailable"
                ) from exc
            log.warning("mention_character_source_unavailable", error=type(exc).__name__)
            characters_unavailable = True

        settings = get_settings()
        db_path = settings.resolved_db_path()
        try:
            from gflow_cli.data.queries import list_project_media_assets

            media_assets = list_project_media_assets(db_path=db_path, project_id=project_id)
        except DataStoreError as exc:
            raise MentionIndexUnavailableError(detail="the media source is unavailable") from exc

        return cls(
            entities=entities,
            media_assets=media_assets,
            characters_unavailable=characters_unavailable,
            migrated_catalog=catalog_route == "batchexecute:Zzl0ze",
        )


@dataclass
class ResolvedMention:
    name: str
    kind: str
    id: str
    shadowed: str | None = None


@dataclass
class ResolvedMentions:
    mentions: list[ResolvedMention]
    de_tagged_prompt: str
    existing_entity_names: dict[str, str]


# A mention is an ``@`` that is NOT escaped (``@@`` → literal ``@``) and NOT
# preceded by a word char (so ``user@example`` is not a mention). Its candidate
# span runs until the next ``.!?,;:`` / newline / ``@``. finditer scans left to
# right and consumes ``@@`` escapes as whole units, so the second ``@`` of a pair
# never starts a mention. Group 1 is present only on the mention branch.
_MENTION_RE = re.compile(r"@@|(?<!\w)@([^.!?,;:\n@]*)")


def parse_mentions(text: str) -> list[MentionToken]:
    tokens: list[MentionToken] = []
    for m in _MENTION_RE.finditer(text):
        candidate = m.group(1)
        if candidate is None:  # matched an "@@" escape, not a mention
            continue
        tokens.append(MentionToken(start_idx=m.start(), end_idx=m.end(), candidate_text=candidate))
    return tokens


def _unknown_mention(candidate: str, index: AssetIndex) -> GFlowError:
    match = re.match(r"^(\w[\w-]*)", candidate, re.UNICODE)
    name = match.group(1) if match else candidate
    log.info("mention_unresolved", name=name)
    if index.migrated_catalog:
        return ReferenceNotFoundError(
            detail=f"Character mention '@{name}' was not found in this project's catalog.",
            remediation_hint=(
                "Run `gflow character list --project <id>` to check this project's character names."
            ),
        )

    available = sorted({re.sub(r"\x1b\[[0-9;]*m", "", entry.name) for entry in index.entries})
    return ConfigurationError(
        detail=f"Unknown mention '@{name}'. Available assets: {', '.join(available) or '<none>'}"
    )


def _reference_cap_for(path: str, model: str) -> int:
    if path == "image":
        from gflow_cli.api.image import Model as ImageModel
        from gflow_cli.api.image import reference_cap_for

        try:
            return reference_cap_for(ImageModel.from_cli(model))
        except Exception:
            return 4
    from gflow_cli.api.video import VideoModel, reference_cap_for

    try:
        model_enum = VideoModel.from_cli(model)
        return reference_cap_for(model_enum) if model_enum is not None else 4
    except Exception:
        return 4


def _is_me_mention(cand: str) -> bool:
    return cand.lower().startswith("me") and (
        len(cand) == 2 or not re.match(r"\w", cand[2], re.UNICODE)
    )


def _matched_prefix_len(cand: str, target_lower: str) -> int | None:
    """Return the matched span length in *cand* when its lowercased prefix equals *target_lower*."""
    if not target_lower:
        return 0
    limit = min(len(cand), len(target_lower))
    for i in range(limit):
        prefix_lower = cand[: i + 1].lower()
        if prefix_lower == target_lower:
            return i + 1
        if len(prefix_lower) > len(target_lower):
            return None
    return None


def _match_longest_entry(cand: str, index: AssetIndex) -> tuple[IndexEntry | None, int, str | None]:
    matches: list[tuple[IndexEntry, int]] = []
    for entry in index.entries:
        span = _matched_prefix_len(cand, entry.name.lower())
        if span is not None and (span == len(cand) or not re.match(r"\w", cand[span], re.UNICODE)):
            matches.append((entry, span))
    if not matches:
        return None, 0, None
    matches.sort(key=lambda pair: len(pair[0].name), reverse=True)
    max_len = len(matches[0][0].name)
    best = [pair for pair in matches if len(pair[0].name) == max_len]
    entities = [(e, s) for e, s in best if e.kind == "entity"]
    media = [(e, s) for e, s in best if e.kind == "media"]
    if entities:
        if len(entities) > 1:
            log.info("mention_unresolved", name=entities[0][0].name)
            ids_str = ", ".join(ent.id for ent, _ in entities)
            raise ConfigurationError(
                detail=(
                    f"Ambiguous mention of '{entities[0][0].name}': "
                    f"multiple entity assets found with ids: {ids_str}"
                )
            )
        return entities[0][0], entities[0][1], (media[0][0].id if media else None)
    if len(media) > 1:
        log.info("mention_unresolved", name=media[0][0].name)
        ids_str = ", ".join(ent.id for ent, _ in media)
        raise ConfigurationError(
            detail=(
                f"Ambiguous mention of '{media[0][0].name}': "
                f"multiple media assets found with ids: {ids_str}"
            )
        )
    return media[0][0], media[0][1], None


def _resolve_by_name_fallback(
    tok: MentionToken,
    seen_mention_ids: set[str],
    existing_name_set: set[str],
    resolved_list: list[ResolvedMention],
    replacements: list[tuple[int, int, str]],
) -> bool:
    # #723: no catalog to find the name's end in, so the name is the first
    # whitespace-delimited word. A multi-word character name needs the catalog.
    words = tok.candidate_text.split(maxsplit=1)
    if not words:
        return False
    name = words[0]
    log.info("mention_resolved_by_name", kind="entity", name_chars=len(name))
    key = name.casefold()
    if key not in seen_mention_ids and key not in existing_name_set:
        seen_mention_ids.add(key)
        # No id: the picker commits the character and the browser verifies
        # the chip's kind. The real name is kept even when prompts are
        # redacted, because it is what gets typed into the picker.
        resolved_list.append(ResolvedMention(name=name, kind="entity", id=""))
    replacements.append((tok.start_idx, tok.start_idx + 1 + len(name), name))
    return True


def _validate_matched_entry(entry: IndexEntry, path: str) -> None:
    if entry.kind == "media" and path == "video":
        log.info("mention_unresolved", name=entry.name)
        raise ConfigurationError(
            detail=f"media mentions on the video path are Phase 3 (found '@{entry.name}')"
        )
    if not re.match(r"^[a-zA-Z0-9_-]+$", entry.id):
        log.info("mention_unresolved", name=entry.name)
        raise ConfigurationError(
            detail=f"Invalid asset ID format resolved for mention '@{entry.name}': {entry.id}"
        )
    # A character with no reference images can never stage as a
    # referenceEntity — fail early and clearly here instead of letting the
    # tag drift all the way to the UI attach and abort with a cryptic
    # WireFormatError ("never rode the wire", exit 7).
    if entry.kind == "entity" and not entry.has_reference_images:
        log.info("mention_unresolved", name=entry.name)
        raise ConfigurationError(
            detail=(
                f"@{entry.name} has no reference images — a character "
                "needs at least one reference image before it can be tagged."
            ),
            remediation_hint=(
                "Generate the character's reference image first, e.g. "
                "`gflow character create --name <name> --face-prompt ...`, "
                "then re-run."
            ),
        )


def _apply_replacements(prompt: str, replacements: list[tuple[int, int, str]]) -> str:
    current = prompt
    for start, end, name in sorted(replacements, key=lambda r: r[0], reverse=True):
        current = current[:start] + name + current[end:]
    return current.replace("@@", "@")


def _record_matched_entry(  # noqa: PLR0913
    tok: MentionToken,
    entry: IndexEntry,
    matched_len: int,
    shadowed_id: str | None,
    seen_mention_ids: set[str],
    resolved_list: list[ResolvedMention],
    replacements: list[tuple[int, int, str]],
) -> None:
    is_redacted = get_settings().history_prompts == "redacted"
    log_name = hashlib.sha256(entry.name.encode("utf-8")).hexdigest() if is_redacted else entry.name
    log.info(
        "mention_resolved",
        name=log_name,
        kind=entry.kind,
        id=entry.id,
        shadowed=shadowed_id,
    )
    if entry.id not in seen_mention_ids:
        seen_mention_ids.add(entry.id)
        resolved_list.append(
            ResolvedMention(
                # Flow's picker needs the character's exact display name.
                name=entry.name if entry.kind == "entity" else log_name,
                kind=entry.kind,
                id=entry.id,
                shadowed=shadowed_id,
            )
        )
    replacements.append((tok.start_idx, tok.start_idx + 1 + matched_len, entry.name))


def resolve_mentions(
    tokens: list[MentionToken],
    index: AssetIndex,
    *,
    path: str,
    model: str,
    prompt: str = "",
    existing_refs: list[str] | None = None,
    existing_names: list[str] | None = None,
) -> ResolvedMentions:
    resolved_list: list[ResolvedMention] = []
    replacements: list[tuple[int, int, str]] = []
    existing_set: set[str] = set(existing_refs or [])
    # Character NAMES the caller already passed (--reference-entity-name). `existing_refs`
    # holds ids only, so a by-name mention is de-duplicated against these instead.
    existing_name_set = {n.casefold() for n in existing_names or []}
    seen_mention_ids: set[str] = set()
    cap = _reference_cap_for(path, model)

    for tok in tokens:
        if _is_me_mention(tok.candidate_text):
            log.info("mention_unresolved", name="me")
            raise ConfigurationError(
                detail="avatar likeness is region-gated / not supported yet",
                remediation_hint="likeness:checkEligibility returned REGION for our accounts.",
            )
        matched_entry, matched_len, shadowed_id = _match_longest_entry(tok.candidate_text, index)
        if (
            matched_entry is None
            and index.characters_unavailable
            and path == "image"
            and _resolve_by_name_fallback(
                tok, seen_mention_ids, existing_name_set, resolved_list, replacements
            )
        ):
            continue
        if matched_entry is None:
            raise _unknown_mention(tok.candidate_text, index)
        _validate_matched_entry(matched_entry, path)
        _record_matched_entry(
            tok,
            matched_entry,
            matched_len,
            shadowed_id,
            seen_mention_ids,
            resolved_list,
            replacements,
        )

    total_refs = len(existing_set | seen_mention_ids)
    if total_refs > cap:
        raise ConfigurationError(
            detail=f"reference cap of {cap} exceeded for model '{model}' (requested {total_refs})"
        )
    return ResolvedMentions(
        mentions=[m for m in resolved_list if not m.id or m.id not in existing_set],
        de_tagged_prompt=_apply_replacements(prompt, replacements),
        existing_entity_names={
            m.id: m.name for m in resolved_list if m.kind == "entity" and m.id in existing_set
        },
    )


def _merge_entity_mentions(
    entity_ids: tuple[str, ...], entity_names: tuple[str, ...], resolved: ResolvedMentions
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    ids = list(entity_ids)
    # Names past the ID slots belong to characters selected by name alone (#723).
    padded_names = list(entity_names[: len(ids)])
    padded_names.extend([""] * (len(ids) - len(padded_names)))
    names = [
        name or resolved.existing_entity_names.get(entity_id, "")
        for entity_id, name in zip(ids, padded_names, strict=True)
    ]
    by_name = list(entity_names[len(ids) :])
    for mention in resolved.mentions:
        if mention.kind != "entity":
            continue
        if mention.id:
            ids.append(mention.id)
            names.append(mention.name)
            # The same character passed by name alone is now bound to its id: attach it once.
            # lower(), as the catalog match itself compares names.
            key = mention.name.lower()
            by_name = [name for name in by_name if name.lower() != key]
        else:
            by_name.append(mention.name)

    # Preserve an omitted trailing name. An internal gap must stay at its own ID.
    if not by_name:
        while len(names) > len(entity_names) and not names[-1]:
            names.pop()
    return tuple(ids), tuple(names + by_name)


_ReqT = TypeVar("_ReqT")


def _model_str(model: object) -> str:
    """Best-effort model identifier for the reference-cap lookup.

    Enums expose ``.value``; ``None`` (a video request with no model yet) maps
    to the empty string, matching the historical inline expressions.
    """
    if model is None:
        return ""
    value = cast("Any", model)
    return str(value.value) if hasattr(model, "value") else str(model)


async def resolve_and_apply(
    client: FlowApiClient,
    req: _ReqT,
    *,
    path: Literal["image", "video"],
    project_id: str | None,
    tool_specs: tuple[str, ...],
    quiet: bool = False,
    warning_sink: list[dict[str, str]] | None = None,
) -> _ReqT:
    """Resolve ``@``-mentions in ``req.prompt`` and expand ``--tool`` specs.

    Shared by the t2i / i2i / video CLI paths and the worker daemon (both image
    and video), which each previously inlined this block. Mentions parse →
    require an explicit project → resolve against the project's ``AssetIndex`` →
    fill or append character references (both paths) and append media refs
    (image path only) → de-tag the prompt. ``tool_specs``, when present, rewrite the
    prompt afterwards. Returns an updated request of the same type (or ``req``
    unchanged when there is nothing to do).
    """
    r: Any = req

    tokens = parse_mentions(r.prompt)
    if tokens:
        if not project_id:
            raise ConfigurationError(
                detail="Mentions require an explicit --project <id>.",
                remediation_hint="Pass --project <id> to specify the project scope.",
            )

        is_image = path == "image"
        # Only images can fall back to the picker without a catalog match.
        index = await AssetIndex.build_for_project(client, project_id, characters_optional=is_image)

        existing_refs = list(r.reference_entities)
        current_refs: list[Any] = list(r.refs) if is_image else []
        if is_image:
            existing_refs += [ref.name for ref in current_refs]

        resolved = resolve_mentions(
            tokens,
            index,
            path=path,
            model=_model_str(r.model),
            prompt=r.prompt,
            existing_refs=existing_refs,
            existing_names=list(r.reference_entity_names),
        )

        new_entities, new_entity_names = _merge_entity_mentions(
            r.reference_entities, r.reference_entity_names, resolved
        )
        for m in resolved.mentions:
            if m.kind == "media" and is_image:
                from gflow_cli.api.image import ImageRef

                current_refs.append(ImageRef(name=m.id, display_name=m.name))

        changes: dict[str, Any] = {
            "prompt": resolved.de_tagged_prompt,
            "reference_entities": new_entities,
            "reference_entity_names": new_entity_names,
        }
        if is_image:
            changes["refs"] = tuple(current_refs)
        r = dataclasses.replace(r, **changes)

    if tool_specs:
        from gflow_cli._cli_helpers import apply_tool_option

        prompt_to_send, original_prompt, applied_tool = apply_tool_option(
            r.prompt,
            tool_specs,
            category=path,
            quiet=quiet,
            warning_sink=warning_sink,
        )
        r = dataclasses.replace(
            r,
            prompt=prompt_to_send,
            original_prompt=original_prompt,
            tool=applied_tool,
        )

    return cast("_ReqT", r)
