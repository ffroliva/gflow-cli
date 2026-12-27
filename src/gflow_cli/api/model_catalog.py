"""Model retirement and Flow's model catalog (#1375).

Flow marks the model families it is retiring: the model menu captions them as leaving
("Leaving 5 Dec" on 2026-11-19), and its model catalog — the ``HTrJv`` batchexecute reply sent
on every project load — carries the date. Each family there is ``[display_name, usages,
enabled, family_key, alias, _, [year, month, day]]`` (measured 2026-11-19; the date slot is
present on exactly the families the menu captions as leaving; on 2026-12-04 the catalog moved
the date to 2026-12-07, #1775). Usage entries carry more (cost per tier, duration, limits); of
those only the cost slot is read: its tier 1 and 2 credits per output equal Flow's pre-submit
quote for every setting measured on 2026-12-04; tier 3 is unmeasured (:data:`CREDIT_COSTS`,
#1555).

gflow carries the static fallback dates (:data:`RETIRES_ON`, :data:`IMAGE_RETIRES_ON`), parses
live ``HTrJv`` payloads
(:func:`parse_htrjv_families`), and represents parsed per-profile snapshots and resolution
provenance (:class:`CatalogSnapshot`, :class:`CatalogResolution`) with zero I/O here; the
read-and-fallback service lives in ``services/model_catalog.py``. Nothing here reads the
network. A model Flow has dropped (:data:`RETIRED`) is always refused. One that is still leaving
is warned about, and refused only from its retirement date, once the
profile's fresh catalog snapshot no longer lists it (:func:`check_retirement`, #2068).
Otherwise Flow's live menu decides whether it is still offered (the pre-submit "not offered"
refusal, exit 11).

:func:`classify_catalog` compares a catalog with gflow's mapping (#1550): the recorded fixture in
the test suite, Flow's live reply in ``gflow doctor`` (check ``models.catalog_drift``). Every
family is either mapped (:data:`FAMILY_KEY`, :data:`IMAGE_FAMILY`) or listed in
:data:`IGNORED_FAMILIES` with its reason. Video usage keys are not mapped one by one: gflow
selects a video model by family, so only the image keys gflow sends on the wire are checked.
A tracked key whose credit cost moved is reported as :attr:`Drift.PRICE`, never as a break.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, cast

import structlog

from gflow_cli.api.image import MODEL_LABELS
from gflow_cli.api.image import Model as ImageModel
from gflow_cli.api.video import VideoModel
from gflow_cli.errors import ConfigurationError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

log = structlog.get_logger(__name__)

SNAPSHOT_SCHEMA = 1
SNAPSHOT_TTL = timedelta(hours=24)
_FUTURE_SKEW = timedelta(minutes=5)

#: When Flow retires a video model family, as its catalog said on 2026-12-04 (#1775).
RETIRES_ON: Mapping[VideoModel, date] = MappingProxyType(
    {
        VideoModel.OMNI_FLASH: date(2026, 12, 7),
        VideoModel.VEO_3_1_FAST: date(2026, 12, 7),
        VideoModel.VEO_3_1_QUALITY: date(2026, 12, 7),
    }
)

#: The same for image models (catalog read 2026-12-13, #2048).
IMAGE_RETIRES_ON: Mapping[ImageModel, date] = MappingProxyType(
    {ImageModel.GEM_PIX_2: date(2026, 12, 22)}
)

#: Models Flow's catalog no longer holds (a complete reply read 2026-12-22, #2068). gflow stops
#: offering them and refuses a Flow request for one, but still parses the name: old commands get
#: the replacement, and catalogued clips keep their model.
RETIRED: frozenset[VideoModel | ImageModel] = frozenset(
    {
        VideoModel.OMNI_FLASH,
        VideoModel.VEO_3_1_FAST,
        VideoModel.VEO_3_1_QUALITY,
        ImageModel.GEM_PIX_2,
        ImageModel.IMAGEN_3_5,
    }
)

#: What to use instead once Flow has retired a model (README § models, KNOWN_ISSUES). gflow
#: never switches to it itself: price and output differ.
REPLACEMENT: Mapping[VideoModel | ImageModel, str] = MappingProxyType(
    {
        VideoModel.OMNI_FLASH: "omni-1.2-flash",
        VideoModel.VEO_3_1_FAST: "veo-lite or omni-1.2-flash",
        VideoModel.VEO_3_1_QUALITY: "veo-lite or omni-1.2-flash",
        ImageModel.GEM_PIX_2: "nano3 (nano2 for a character)",
        ImageModel.IMAGEN_3_5: "nano2",
    }
)

#: gflow's video model -> the family key Flow's catalog names it by (``HTrJv`` index 3).
#: The enum values are gflow's own names (``omni_flash``), not Flow's (``abra``).
FAMILY_KEY: Mapping[VideoModel, str] = MappingProxyType(
    {
        VideoModel.OMNI_FLASH: "abra",
        VideoModel.OMNI_1_2_FLASH: "macaron_cookie",
        VideoModel.VEO_3_1_LITE: "veo_3_1_lite",
        VideoModel.VEO_3_1_FAST: "veo_3_1_fast",
        VideoModel.VEO_3_1_QUALITY: "veo_3_1_quality",
        VideoModel.VEO_3_1_LITE_LOWER_PRIORITY: "veo_3_1_lite_low_priority",
    }
)

#: gflow's image model -> (the family key Flow's catalog lists it under, the usage key gflow
#: sends on the wire). "Nano Banana 2.1" replaced "Nano Banana 2" and sends BELUGA (#958).
IMAGE_FAMILY: Mapping[ImageModel, tuple[str, str]] = MappingProxyType(
    {
        ImageModel.NARWHAL: ("beluga_display", "BELUGA"),
        ImageModel.GEM_PIX_2: ("nano_banana_pro", "GEM_PIX_2"),
        ImageModel.HARBOR_SEAL: ("harbor_seal", "HARBOR_SEAL"),
        ImageModel.BELUGA_THINKING_MED: ("paper_volcano", "BELUGA_THINKING_MED"),
    }
)

#: gflow image models Flow's catalog does not list, and why gflow keeps them.
UNLISTED_MODELS: Mapping[ImageModel, str] = MappingProxyType(
    {
        ImageModel.IMAGEN_3_5: "Imagen 4: gone from Flow's menu since 2026-08-26; the name stays"
        " so existing commands and configs still parse",
    }
)

#: Catalog families gflow deliberately does not map, each with the reason.
IGNORED_FAMILIES: Mapping[str, str] = MappingProxyType(
    {
        "veo_3_1_upsampler_1080p": "video upscale: chosen in Flow's download menu, not by key",
        "veo_3_1_upsampler_4k": "video upscale: chosen in Flow's download menu, not by key",
        "upsampler_e": "video upscale: chosen in Flow's download menu, not by key",
        "omni_upsampler_360p": "video upscale: chosen in Flow's download menu, not by key",
        "upsample_2k": "image upscale: chosen in Flow's download menu, not by key",
        "upsample_4k": "image upscale: chosen in Flow's download menu, not by key",
        "gemini_tts": "Flow's speech model: gflow voice tts calls a TTS service directly",
    }
)

#: Credits per output by Flow's tier id for the tracked usage keys. Tiers 1 and 2 were measured
#: equal to Flow's pre-submit quote (23 settings x 2 accounts, 2026-12-04; #1555,
#: ``tests/fixtures/flow_credit_quotes.json``); tier 3 is copied from the
#: catalog, unmeasured. ``None``: the tier is not offered that key.
CREDIT_COSTS: Mapping[str, Mapping[int, int | None]] = MappingProxyType(
    {
        "macaron_cookie_t2v_3s_360p": {1: 3, 2: 3, 3: 3},
        "macaron_cookie_t2v_4s_360p": {1: 4, 2: 4, 3: 4},
        "macaron_cookie_t2v_6s_360p": {1: 6, 2: 6, 3: 6},
        "macaron_cookie_t2v_8s_360p": {1: 8, 2: 8, 3: 8},
        "macaron_cookie_t2v_10s_360p": {1: 10, 2: 10, 3: 10},
        "macaron_cookie_t2v_3s": {1: 9, 2: 9, 3: 9},
        "macaron_cookie_t2v_4s": {1: 12, 2: 12, 3: 12},
        "macaron_cookie_t2v_6s": {1: 18, 2: 18, 3: 18},
        "macaron_cookie_t2v_8s": {1: 24, 2: 24, 3: 24},
        "macaron_cookie_t2v_10s": {1: 30, 2: 30, 3: 30},
        "abra_t2v_4s_360p": {1: 4, 2: 4, 3: 4},
        "abra_t2v_6s_360p": {1: 5, 2: 5, 3: 5},
        "abra_t2v_8s_360p": {1: 6, 2: 6, 3: 6},
        "abra_t2v_10s_360p": {1: 7, 2: 7, 3: 7},
        "abra_t2v_4s": {1: 7, 2: 7, 3: 7},
        "abra_t2v_6s": {1: 10, 2: 10, 3: 10},
        "abra_t2v_8s": {1: 12, 2: 12, 3: 12},
        "abra_t2v_10s": {1: 15, 2: 15, 3: 15},
        "veo_3_1_t2v_lite": {1: 10, 2: 10, 3: 5},
        "veo_3_1_t2v_fast": {1: 20, 2: 20, 3: None},
        "veo_3_1_t2v": {1: 100, 2: 100, 3: 100},
    }
)

_DATE_SLOT = 6
_COST_SLOT = 4  # in a usage entry: [[tier, [[null, credits]]], ...]


def _family_key(model: VideoModel | ImageModel) -> str | None:
    if isinstance(model, VideoModel):
        return FAMILY_KEY.get(model)
    return IMAGE_FAMILY.get(model, (None, ""))[0]


def _catalog_keys(model: VideoModel | ImageModel) -> tuple[str, ...]:
    """The keys that show Flow still lists ``model``: its family's, and an image's wire key."""
    if isinstance(model, VideoModel):
        return (FAMILY_KEY[model],) if model in FAMILY_KEY else ()
    return IMAGE_FAMILY.get(model, ())


def _is_complete(families: Sequence[ModelFamily]) -> bool:
    """Whether the parsed rows hold every mapped family that Flow is not retiring."""
    rows = {family.key for family in families}
    models: tuple[VideoModel | ImageModel, ...] = (*VideoModel, *ImageModel)
    keys = (_family_key(model) for model in models if retires_on(model) is None)
    return all(key in rows for key in keys if key is not None)


def retires_on(model: VideoModel | ImageModel) -> date | None:
    """The day Flow retires ``model``, or ``None`` when it has not said it will.

    Flow's date only: another provider serving the same model retires it on its own schedule.
    """
    if isinstance(model, VideoModel):
        return RETIRES_ON.get(model)
    return IMAGE_RETIRES_ON.get(model)


@dataclass(frozen=True)
class ModelFamily:
    """One model family as Flow's catalog lists it."""

    key: str
    display_name: str
    enabled: bool
    retires_on: date | None
    usages: tuple[str, ...] = ()
    #: ``False`` when the date slot is missing or unparseable, so ``retires_on=None`` there
    #: means "unknown", not "Flow withdrew the date" (only a present, literally null slot does).
    date_readable: bool = True
    #: ``(usage_key, tier, credits)`` per readable cost slot; ``credits`` is ``None`` where the
    #: tier is not offered that key (#1555).
    costs: tuple[tuple[str, int, int | None], ...] = ()


class CatalogSource(StrEnum):
    """Where a model's retirement date came from (#1375 slice 2)."""

    LIVE = "live"
    STATIC = "static"


def format_utc(moment: datetime) -> str:
    """UTC ISO-8601 timestamp with ``Z`` suffix and whole-second precision."""
    return moment.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_utc(raw: object) -> datetime | None:
    if not isinstance(raw, str) or not raw:
        return None
    text = f"{raw[:-1]}+00:00" if raw.endswith("Z") else raw
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    try:
        return parsed.astimezone(UTC)
    except OverflowError:  # e.g. 0001-01-01T00:00:00+01:00 falls before year 1 in UTC
        return None


@dataclass(frozen=True)
class FamilySnapshot:
    """Parsed family-level fields stored in a local snapshot (never display names or usages)."""

    key: str
    retires_on: date | None

    def to_dict(self) -> dict[str, object]:
        return {
            "key": self.key,
            "retires_on": self.retires_on.isoformat() if self.retires_on else None,
        }

    @classmethod
    def from_dict(cls, data: object) -> FamilySnapshot | None:
        if not isinstance(data, dict):
            return None
        row = cast("dict[str, object]", data)
        key, raw_date = row.get("key"), row.get("retires_on")
        if not isinstance(key, str) or not key or "retires_on" not in row:
            return None  # an absent key is unknown, not a withdrawn date; null is explicit
        parsed_date: date | None = None
        if raw_date is not None:
            if not isinstance(raw_date, str):
                return None
            try:
                parsed_date = date.fromisoformat(raw_date)
            except ValueError:
                return None
        return cls(key=key, retires_on=parsed_date)


@dataclass(frozen=True)
class CatalogSnapshot:
    """One parsed ``HTrJv`` observation for a profile (parsed family fields only)."""

    observed_at: datetime
    families: tuple[FamilySnapshot, ...]
    #: What Flow listed, readable or not (#2068, :func:`listed_keys`). ``None``: an incomplete
    #: reply, or a snapshot written before gflow kept it; neither can show a family is gone.
    listed: frozenset[str] | None = None

    def is_fresh(self, *, now: datetime, ttl: timedelta = SNAPSHOT_TTL) -> bool:
        age = now.astimezone(UTC) - self.observed_at.astimezone(UTC)
        return -_FUTURE_SKEW <= age <= ttl

    def to_dict(self) -> dict[str, object]:
        doc: dict[str, object] = {
            "schema": SNAPSHOT_SCHEMA,
            "observed_at": format_utc(self.observed_at),
            "families": [family.to_dict() for family in self.families],
        }
        if self.listed is not None:
            doc["listed"] = sorted(self.listed)
        return doc

    @classmethod
    def from_families(
        cls,
        families: Sequence[ModelFamily],
        *,
        observed_at: datetime,
        listed: frozenset[str],
    ) -> CatalogSnapshot:
        """Keep the mapped families whose date slot was readable; the rest fall back to static.

        ``listed`` is :func:`listed_keys` of the same reply, kept when its rows are complete.
        """
        mapped = _mapped_keys()
        return cls(
            observed_at=observed_at.astimezone(UTC).replace(microsecond=0),
            families=tuple(
                FamilySnapshot(key=f.key, retires_on=f.retires_on)
                for f in families
                if f.date_readable and f.key in mapped
            ),
            listed=listed if _is_complete(families) else None,
        )

    @classmethod
    def from_dict(cls, data: object) -> CatalogSnapshot | None:
        if not isinstance(data, dict):
            return None
        doc = cast("dict[str, object]", data)
        if doc.get("schema") != SNAPSHOT_SCHEMA:
            return None
        observed = _parse_utc(doc.get("observed_at"))
        raw_families = doc.get("families")
        if observed is None or not isinstance(raw_families, list):
            return None
        parsed: list[FamilySnapshot] = []
        for item in cast("list[object]", raw_families):
            family = FamilySnapshot.from_dict(item)
            if family is None:
                return None
            parsed.append(family)
        raw_listed = doc.get("listed")
        listed: frozenset[str] | None = None
        if isinstance(raw_listed, list):
            keys = cast("list[object]", raw_listed)
            if not all(isinstance(key, str) for key in keys):
                return None
            listed = frozenset(cast("list[str]", keys))
        if not parsed and not listed:
            return None
        return cls(observed_at=observed, families=tuple(parsed), listed=listed)


@dataclass(frozen=True)
class CatalogResolution:
    """Resolved retirement dates plus their provenance (live/snapshot vs static)."""

    source: CatalogSource
    observed_at: datetime | None
    snapshot: CatalogSnapshot | None = None

    @classmethod
    def static(cls) -> CatalogResolution:
        return cls(source=CatalogSource.STATIC, observed_at=None, snapshot=None)

    def _family_for(self, model: VideoModel | ImageModel) -> FamilySnapshot | None:
        if self.snapshot is None:
            return None
        family_key = _family_key(model)
        if family_key is None:
            return None
        for family in self.snapshot.families:
            if family.key == family_key:
                return family
        return None

    def retires_on(self, model: VideoModel | ImageModel) -> date | None:
        family = self._family_for(model)
        if family is not None:
            return family.retires_on
        return retires_on(model)

    def no_longer_lists(self, model: VideoModel | ImageModel) -> bool:
        """Whether this profile's fresh snapshot proves Flow's catalog dropped ``model``.

        Neither its family key nor its image wire key is there. A partial reply proves nothing,
        and its snapshot has no ``listed``.
        """
        listed = self.snapshot.listed if self.snapshot is not None else None
        keys = _catalog_keys(model)
        return listed is not None and bool(keys) and not listed.intersection(keys)

    def model_provenance(self, model: VideoModel | ImageModel) -> tuple[CatalogSource, str | None]:
        if self._family_for(model) is not None and self.observed_at is not None:
            return (self.source, format_utc(self.observed_at))
        return (CatalogSource.STATIC, None)

    def provenance_dict(self) -> dict[str, str | None]:
        return {
            "source": self.source.value,
            "observed_at": format_utc(self.observed_at) if self.observed_at else None,
        }


@dataclass(frozen=True)
class RetirementNotice:
    """A selected model Flow has said it will retire. ``past``: the day has come."""

    model: VideoModel | ImageModel
    retires_on: date
    past: bool


def warn_if_retiring(
    model: VideoModel | ImageModel,
    *,
    today: date,
    resolution: CatalogResolution | None = None,
) -> RetirementNotice | None:
    """Log ``model.retiring`` for a retiring model and return the notice. Never raises.

    The date only warns. It carries no time zone and Flow may move it, so whether the model
    still runs is left to Flow's menu, read before submit.
    """
    when = resolution.retires_on(model) if resolution is not None else retires_on(model)
    if when is None:
        return None
    notice = RetirementNotice(model=model, retires_on=when, past=today >= when)
    # An image model's value is Flow's wire name, so also give the name a person knows.
    label = {} if isinstance(model, VideoModel) else {"label": MODEL_LABELS[model]}
    log.warning(
        "model.retiring",
        model=model.value,
        retires_on=when.isoformat(),
        past=notice.past,
        **label,
    )
    return notice


def check_retirement(
    model: VideoModel | ImageModel,
    *,
    today: date,
    resolution: CatalogResolution,
    warn: bool = True,
) -> None:
    """Warn as :func:`warn_if_retiring` does, and refuse a model Flow has retired (#2068).

    A :data:`RETIRED` model is always refused (exit 11, ``charged: no``). Any other is refused
    only from Flow's date on AND when the profile's fresh catalog snapshot no longer lists the
    family: the date alone may move, absence alone may be
    a catalog that changed shape. With no such snapshot the date only warns, as before. Flow's
    date only: another provider never comes through here. ``warn=False`` only refuses, for a
    check ahead of one that warns.
    """
    due = retires_on(model)  # the static date: an absent family has no live one
    if model in RETIRED:
        raise _retired(model, f"on {due.isoformat()}" if due else "")
    if warn:
        warn_if_retiring(model, today=today, resolution=resolution)
    snapshot = resolution.snapshot
    if due is None or today < due or snapshot is None or not resolution.no_longer_lists(model):
        return
    raise _retired(
        model,
        f"on {due.isoformat()}: this profile's model catalog, read "
        f"{format_utc(snapshot.observed_at)}, no longer lists it",
    )


def _retired(model: VideoModel | ImageModel, when: str) -> ConfigurationError:
    return ConfigurationError(
        detail=f"model '{model.value}' was retired by Flow {when}".rstrip(),
        remediation=(
            f"Use {REPLACEMENT.get(model, 'a model `gflow models` lists')} instead (`--model` "
            "on the CLI, `model` over MCP). gflow does not switch models for you: price and "
            "output differ."
        ),
    )


def _as_list(node: object) -> list[object] | None:
    return cast("list[object]", node) if isinstance(node, list) else None


def _is_family(node: list[object]) -> bool:
    if len(node) < 4 or not isinstance(node[0], str) or not isinstance(node[3], str):
        return False
    usages = _as_list(node[1])
    first = _as_list(usages[0]) if usages else None
    return bool(first) and isinstance(first[0], str) if first else False


def _family_date(node: list[object]) -> tuple[date | None, bool]:
    """The family's retirement date and whether its slot was readable.

    A present, literally null slot is readable (no date). A missing or malformed slot is
    not: the date is unknown, which must not read as a withdrawn one.
    """
    if len(node) <= _DATE_SLOT:
        return None, False
    if node[_DATE_SLOT] is None:
        return None, True
    slot = _as_list(node[_DATE_SLOT])
    if slot is None or len(slot) != 3:
        return None, False
    parts = [part for part in slot if type(part) is int]  # bool is an int subclass: excluded
    if len(parts) != 3:
        return None, False
    try:
        return date(*parts), True
    except ValueError:
        return None, False


def _usage_keys(node: list[object]) -> tuple[str, ...]:
    entries = [_as_list(usage) for usage in _as_list(node[1]) or []]
    return tuple(str(usage[0]) for usage in entries if usage and isinstance(usage[0], str))


def _tier_cost(slot: object) -> tuple[int, int | None] | None:
    """One ``[tier, [[null, credits]]]`` slot; ``[tier, [null, []]]`` is a tier not offered."""
    pair = _as_list(slot)
    if pair is None or len(pair) != 2 or type(pair[0]) is not int:
        return None
    body = _as_list(pair[1]) or []
    first = _as_list(body[0]) if body else None
    if len(body) == 1 and first is not None and len(first) == 2 and first[0] is None:
        if type(first[1]) is int:
            return pair[0], first[1]
    if body == [None, []]:
        return pair[0], None
    return None


def _usage_costs(node: list[object]) -> tuple[tuple[str, int, int | None], ...]:
    costs: list[tuple[str, int, int | None]] = []
    for usage in (_as_list(u) for u in _as_list(node[1]) or []):
        if not usage or not isinstance(usage[0], str) or len(usage) <= _COST_SLOT:
            continue
        for slot in _as_list(usage[_COST_SLOT]) or []:
            if (cost := _tier_cost(slot)) is not None:
                costs.append((usage[0], *cost))
    return tuple(costs)


def parse_htrjv_families(payload: object) -> list[ModelFamily]:
    """Every model family in an ``HTrJv`` payload (or a list of family entries), in order.

    Tolerant by design: an entry whose shape changed contributes no date rather than an
    error, so a catalog that drifted shows up as a failing comparison, not a crash.
    """
    found: list[ModelFamily] = []

    def walk(value: object) -> None:
        node = _as_list(value)
        if node is None:
            return
        if _is_family(node):
            when, readable = _family_date(node)
            found.append(
                ModelFamily(
                    key=str(node[3]),
                    display_name=str(node[0]),
                    enabled=node[2] is True,
                    retires_on=when,
                    usages=_usage_keys(node),
                    date_readable=readable,
                    costs=_usage_costs(node),
                )
            )
            return
        for child in node:
            walk(child)

    walk(payload)
    return found


def listed_keys(payload: object) -> frozenset[str]:
    """Every family or image wire key gflow knows that an ``HTrJv`` payload holds anywhere (#2068).

    Wider than :func:`parse_htrjv_families`, which skips a row that changed shape: such a row
    still shows Flow lists the model. Not counted: the reply's label table, ``[key, [label]]``,
    which keeps the models Flow has retired.
    """
    known = _mapped_keys().keys() | {wire for _, wire in IMAGE_FAMILY.values()}
    found: set[str] = set()

    def walk(node: object) -> None:
        if isinstance(node, str):
            if node in known:
                found.add(node)
        elif isinstance(node, dict):
            for item in cast("dict[object, object]", node).items():
                walk(list(item))
        elif not _is_label(row := _as_list(node) or []):
            for child in row:
                walk(child)

    walk(payload)
    return frozenset(found)


def _is_label(node: list[object]) -> bool:
    label = _as_list(node[1]) if len(node) == 2 and isinstance(node[0], str) else None
    return label is not None and len(label) == 1 and isinstance(label[0], str)


def _mapped_keys() -> dict[str, str]:
    mapped = {key: model.value for model, key in FAMILY_KEY.items()}
    return mapped | {key: model.value for model, (key, _) in IMAGE_FAMILY.items()}


_GRACE = timedelta(days=1)


def retirement_due(model: VideoModel | ImageModel, *, today: date) -> bool:
    """Whether ``model``'s retirement is due: from one day before :func:`retires_on`.

    The day of grace is because Flow's date has no zone and ``today`` is local or UTC.
    """
    due = retires_on(model)
    return due is not None and today >= due - _GRACE


class Drift(StrEnum):
    """What one catalog difference means for ``gflow doctor``. Only ``BREAK`` warns (exit 33)."""

    ADDED = "added"  # news with no mapping: a new family or key, a date new/later/withdrawn
    RETIRED = "retired"  # a mapped family gone from one day before its retirement date
    IGNORED = "ignored"  # a family gflow deliberately does not use changed
    PRICE = "price"  # a tracked key's credit cost changed (#1555): Flow's own quote still caps
    BREAK = "break"  # a mapped family, key or date changed before it was due to


@dataclass(frozen=True)
class Difference:
    """One way Flow's catalog differs from gflow's mapping."""

    kind: Drift
    line: str


def _date_change(key: str, was: date | None, now: date | None) -> str:
    if was is None:
        return f"{key}: new retirement date {now}"
    if now is None:
        return f"{key}: retirement date {was} withdrawn"
    return f"{key}: retirement date moved {was} -> {now}"


def classify_catalog(families: Sequence[ModelFamily], *, today: date) -> list[Difference]:
    """Every way ``families`` differ from gflow's mapping, each sorted into a :class:`Drift`.

    Empty when they agree. ``BREAK``: no families at all, a mapped family or image wire key
    gone (a family only before one day short of its :func:`retires_on` date: Flow's date has
    no zone and ``today`` is local), or a mapped family's retirement date moved earlier.
    Everything else is information: an added family or key, a date that is new, later or
    withdrawn, a scheduled retirement, a change to an :data:`IGNORED_FAMILIES` entry, a
    changed or unreadable credit price line (``PRICE``).
    """
    if not families:
        line = "Flow's catalog reply held no model families (its format changed)"
        return [Difference(Drift.BREAK, line)]
    by_key = {family.key: family for family in families}
    mapped = _mapped_keys()
    models: dict[str, VideoModel | ImageModel] = {
        key: model for model, (key, _) in IMAGE_FAMILY.items()
    }
    models |= {key: model for model, key in FAMILY_KEY.items()}
    diffs = [
        Difference(
            Drift.ADDED, f"added family {family.key} ({family.display_name}): not mapped in gflow"
        )
        for family in families
        if family.key not in mapped and family.key not in IGNORED_FAMILIES
    ]
    diffs += [
        Difference(Drift.ADDED, f"family {key} lists {usage}: gflow has no mapping for it")
        for _, (key, wire) in IMAGE_FAMILY.items()
        if key in by_key
        for usage in by_key[key].usages
        if usage != wire
    ]
    for key, model in mapped.items():
        if key not in by_key:
            due = key in models and retirement_due(models[key], today=today)
            kind = Drift.RETIRED if due else Drift.BREAK
            diffs.append(Difference(kind, f"removed family {key}: gflow maps {model}"))
    diffs += [
        Difference(Drift.IGNORED, f"removed family {key}: listed as ignored in gflow")
        for key in IGNORED_FAMILIES
        if key not in by_key
    ]
    diffs += [
        Difference(
            Drift.BREAK, f"family {key} no longer lists {wire}: gflow sends it for {model.value}"
        )
        for model, (key, wire) in IMAGE_FAMILY.items()
        if key in by_key and wire not in by_key[key].usages
    ]
    for family in families:
        was = retires_on(models[family.key]) if family.key in models else None
        unreadable = family.retires_on is None and not family.date_readable  # not a withdrawal
        if was == family.retires_on or unreadable:
            continue
        if family.key in models:
            earlier = was is not None and family.retires_on is not None and family.retires_on < was
            kind = Drift.BREAK if earlier else Drift.ADDED
        else:
            kind = Drift.IGNORED if family.key in IGNORED_FAMILIES else Drift.ADDED
        diffs.append(Difference(kind, _date_change(family.key, was, family.retires_on)))
    return diffs + _price_changes(families)


def _credits(value: int | None) -> str:
    return "not offered" if value is None else str(value)


def _price_changes(families: Sequence[ModelFamily]) -> list[Difference]:
    """Each tracked key's cost per tier against :data:`CREDIT_COSTS`.

    A key absent from the catalog is skipped. A listed key with no parsed cost for a tier is
    unreadable, whatever shape hid it: a parsed ``None`` (not offered) is a reading, a missing
    pair is not.
    """
    listed = {key for f in families for key in f.usages}
    live = {(key, tier): credits for f in families for key, tier, credits in f.costs}
    diffs: list[Difference] = []
    for key, tiers in CREDIT_COSTS.items():
        for tier, was in tiers.items() if key in listed else ():
            if (key, tier) not in live:
                diffs.append(
                    Difference(Drift.PRICE, f"credit cost of {key} (tier {tier}) unreadable")
                )
            elif (now := live[key, tier]) != was:
                change = f"changed {_credits(was)} -> {_credits(now)}"
                diffs.append(
                    Difference(Drift.PRICE, f"credit cost of {key} (tier {tier}) {change}")
                )
    return diffs
