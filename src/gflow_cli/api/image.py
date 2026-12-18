"""Pure value objects and body builders for image generation.

No I/O lives in this module — `FlowApiClient.generate_images()` (added in a
later task) calls `_build_batch_generate_images_body()` and POSTs the result.

Wire format discovered from the captured samples:
- `samples/captured/06_batchGenerateImages.json` (T2I baseline, 9:16, NARWHAL)
- `samples/captured/07_batchGenerateImages_seeded.json` (I2I, 4:3, NARWHAL)

Key wire-format observations:
- `clientContext` is duplicated at the top level AND inside `requests[0]`,
  with the SAME recaptcha token in both places.
- `useNewMedia: true` is set at the top level.
- `imageInputs` is always present in `requests[0]` — empty list for T2I,
  populated for I2I. Never missing, never null.
- Multi-image quantity is encoded by the caller as N parallel POSTs sharing
  one `batchId` but each with its own seed and reCAPTCHA token. This module
  only builds ONE request body at a time.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from gflow_cli.api.dto import GeneratedImage
    from gflow_cli.config import UiMode
    from gflow_cli.tools.invocation import AppliedTool

__all__ = [
    "Aspect",
    "GenerateImageRequest",
    "ImageRef",
    "AgentInstruction",
    "Model",
    "ImageResolution",
    "ProjectBrief",
    "ThinkingLevel",
    "build_agent_brief_cards",
    "IMAGES_MISSING_HINT",
    "images_missing_warning",
    "PARTIAL_RESULT_EXIT_CODE",
    "exit_if_partial",
    "partial_missing_ids",
    "partial_result_fields",
    "TINY_IMAGE_BYTES",
    "describe_result_warning",
    "saved_images_warnings",
    "_build_batch_generate_images_body",
]

# Alias for the ``cast(...)`` target used when reading untyped JSON arrays off
# the wire. Extracted so the quoted literal is not duplicated (SonarCloud S1192).
_WireList = list[object]

# Wire-format constants confirmed from samples 06 and 07.
_CLIENT_TOOL = "PINHOLE"
_RECAPTCHA_APP_TYPE = "RECAPTCHA_APPLICATION_TYPE_WEB"
_IMAGE_INPUT_TYPE_REFERENCE = "IMAGE_INPUT_TYPE_REFERENCE"


IMAGES_MISSING_HINT = (
    "Flow returned fewer images than requested. The returned images are kept; "
    "check the project in Flow before requesting the rest."
)


def images_missing_warning(requested: int, returned: int) -> list[dict[str, Any]]:
    """#1489: the ``warnings`` entry for a reply with fewer images than requested, else ``[]``."""
    if returned >= requested:
        return []
    return [{"type": "images_missing", "requested": requested, "returned": returned}]


#: #1477: the CLI exit code of a multi-image run that saved some of its images. Not an
#: error, so outside ``errors.EXIT_CODE_MAP`` (like doctor's 33) and the same in both
#: modes: 10-39 are taken, 40-63 are the stable core's cause range, 64-78 the BSD sysexits.
PARTIAL_RESULT_EXIT_CODE = 80


def partial_result_fields(
    requested: int, returned: int, missing_media_ids: Sequence[str]
) -> dict[str, Any]:
    """#1477: the members of a result whose downloads stopped part-way, else ``{}``.

    ``returned`` counts the saved files. ``charged`` is ``no`` (images spend daily
    quota, not credits); ``reconcile`` means fetch the missing ids, not regenerate.
    """
    from gflow_cli.errors import outcome_members  # lazy: keep the api layer import-light

    if not missing_media_ids:
        return {}
    return {
        "partial": True,
        "requested": requested,
        "returned": returned,
        "missing_media_ids": list(missing_media_ids),
        **outcome_members("no", "reconcile"),
    }


def partial_missing_ids(
    images: Sequence[GeneratedImage], saved_paths: Sequence[Path], exc: BaseException
) -> list[str] | None:
    """#1477: the unsaved media ids when a download raised after a file was saved.

    ``None`` keeps the failure path: no file saved, or an interrupt / cancel
    (not an ``Exception``), which must never read as a finished partial result.
    """
    if not saved_paths or not isinstance(exc, Exception):
        return None
    import structlog

    from gflow_cli.redaction import redact_sensitive_text

    missing = [image.media_name for image in images[len(saved_paths) :]]
    structlog.get_logger(__name__).warning(
        "image.partial_download",
        flow_media_ids=missing,
        saved=len(saved_paths),
        error_class=type(exc).__name__,
        error=redact_sensitive_text(str(exc)),
    )
    return missing


def exit_if_partial(images: Sequence[GeneratedImage], saved_paths: Sequence[Path]) -> None:
    """#1477: exit 80 once a partial result has been printed and recorded."""
    if len(saved_paths) < len(images):
        raise SystemExit(PARTIAL_RESULT_EXIT_CODE)


#: #1534: a saved image smaller than this is probably a placeholder or an error image.
TINY_IMAGE_BYTES = 8 * 1024
#: #1534: Flow's sizes are near, not exact, ratios (1376x768 for 16:9 is 0.8 % off); the
#: closest supported ratios (4:5 vs 3:4, 5:4 vs 4:3) are 6.25 % apart, so 5 % catches one.
_ASPECT_TOLERANCE_PCT = 5


def saved_images_warnings(
    req: GenerateImageRequest,
    images: Sequence[GeneratedImage],
    saved_paths: Sequence[Path],
    reference_files: Sequence[Path] = (),
) -> list[dict[str, Any]]:
    """#1534: check each saved image against its request; warnings only, the file is kept.

    ``aspect_mismatch`` (decoded size off the requested ratio by more than 5 %),
    ``echoed_reference`` (byte-identical to a local reference: ``reference_files``, the
    request's ``ref_paths``, or a ref's ``local_path``/``local_sha256``) and ``tiny_file``
    (under 8 KB). Zero cost: one read of a file just written, no network. Advisory: an
    unexpected error is logged and yields ``[]``, never failing a run Flow may have billed.
    """
    try:
        return _saved_images_warnings(req, images, saved_paths, reference_files)
    except Exception as exc:  # noqa: BLE001 - a report must never fail a finished run
        import structlog

        structlog.get_logger(__name__).warning(
            "image.result_check_failed", error_class=type(exc).__name__
        )
        return []


def _saved_images_warnings(
    req: GenerateImageRequest,
    images: Sequence[GeneratedImage],
    saved_paths: Sequence[Path],
    reference_files: Sequence[Path],
) -> list[dict[str, Any]]:
    import hashlib

    import structlog

    from gflow_cli.storage import is_cloud_path

    refs = {r.local_sha256 for r in req.refs if r.local_sha256}
    files = {
        *reference_files,
        *req.ref_paths,
        *(Path(r.local_path) for r in req.refs if r.local_path),
    }
    for file in files:
        try:
            refs.add(hashlib.sha256(file.read_bytes()).hexdigest())
        except OSError:
            continue  # a reference gone since the upload has nothing to compare with
    want = ASPECT_TO_CLI.get(req.aspect)
    warnings: list[dict[str, Any]] = []
    for image, path in zip(images, saved_paths, strict=False):  # saved_paths is a prefix
        if is_cloud_path(path):  # shortcut: no read-back of an upload; check if users ask
            continue
        try:
            data = path.read_bytes()
        except OSError:
            continue
        found = _image_warnings(data, want, refs)
        for warning in found:
            warning["media_name"] = image.media_name
            structlog.get_logger(__name__).warning("image.result_check", **warning)
        warnings.extend(found)
    return warnings


def _image_warnings(data: bytes, want: str | None, refs: set[str]) -> list[dict[str, Any]]:
    import hashlib

    from gflow_cli.paths import image_dimensions, jpeg_exif_orientation

    found: list[dict[str, Any]] = []
    if want is not None and (size := image_dimensions(data)) is not None:
        w, h = size if jpeg_exif_orientation(data) < 5 else size[::-1]  # displayed size
        a, b = (int(x) for x in want.split(":"))
        if abs(w * b - h * a) * 100 > h * a * _ASPECT_TOLERANCE_PCT:
            found.append({"type": "aspect_mismatch", "requested": want, "width": w, "height": h})
    if refs and hashlib.sha256(data).hexdigest() in refs:
        found.append({"type": "echoed_reference"})
    if len(data) < TINY_IMAGE_BYTES:
        found.append({"type": "tiny_file", "bytes": len(data), "min_bytes": TINY_IMAGE_BYTES})
    return found


def describe_result_warning(warning: Mapping[str, Any]) -> str:
    """#1534: the console line for one :func:`saved_images_warnings` entry."""
    media = warning.get("media_name", "")
    kind = warning.get("type")
    if kind == "aspect_mismatch":
        got = f"{warning['width']}x{warning['height']}"
        return f"Warning: {media} is {got}, not the requested {warning['requested']}."
    if kind == "echoed_reference":
        return f"Warning: {media} is byte-identical to a reference image."
    if kind in (
        "project_title_unconfirmed",
        "character_media_unread",
        "character_image_download_failed",
        "catalog_not_updated",
        "declared_suffix_kept_existing",
        "declared_suffix_unverified",
    ):
        return f"Warning: {warning['message']}"
    return f"Warning: {media} is only {warning.get('bytes')} bytes; it may be a placeholder."


class Aspect(StrEnum):
    """Image aspect ratio — wire format `IMAGE_ASPECT_RATIO_*`.

    The five classic ratios (9:16, 16:9, 1:1, 4:3, 3:4) have measured direct-HTTP
    wire codes. The nine additional ratios (#1967) are selected through Flow's
    `flow.google.com` aspect dropdown.
    """

    PORTRAIT = "IMAGE_ASPECT_RATIO_PORTRAIT"
    # inferred by naming pattern; verify on first capture
    LANDSCAPE = "IMAGE_ASPECT_RATIO_LANDSCAPE"
    SQUARE = "IMAGE_ASPECT_RATIO_SQUARE"
    LANDSCAPE_FOUR_THREE = "IMAGE_ASPECT_RATIO_LANDSCAPE_FOUR_THREE"
    # inferred by naming pattern; verify on first capture
    PORTRAIT_THREE_FOUR = "IMAGE_ASPECT_RATIO_PORTRAIT_THREE_FOUR"
    # Additional Flow aspect-dropdown ratios (#1967; UI-routed, direct wire unmeasured)
    LANDSCAPE_EIGHT_ONE = "IMAGE_ASPECT_RATIO_LANDSCAPE_EIGHT_ONE"
    LANDSCAPE_FOUR_ONE = "IMAGE_ASPECT_RATIO_LANDSCAPE_FOUR_ONE"
    LANDSCAPE_TWENTY_ONE_NINE = "IMAGE_ASPECT_RATIO_LANDSCAPE_TWENTY_ONE_NINE"
    LANDSCAPE_THREE_TWO = "IMAGE_ASPECT_RATIO_LANDSCAPE_THREE_TWO"
    LANDSCAPE_FIVE_FOUR = "IMAGE_ASPECT_RATIO_LANDSCAPE_FIVE_FOUR"
    PORTRAIT_ONE_EIGHT = "IMAGE_ASPECT_RATIO_PORTRAIT_ONE_EIGHT"
    PORTRAIT_ONE_FOUR = "IMAGE_ASPECT_RATIO_PORTRAIT_ONE_FOUR"
    PORTRAIT_TWO_THREE = "IMAGE_ASPECT_RATIO_PORTRAIT_TWO_THREE"
    PORTRAIT_FOUR_FIVE = "IMAGE_ASPECT_RATIO_PORTRAIT_FOUR_FIVE"

    @classmethod
    def from_cli(cls, cli: str | None) -> Aspect:
        """Map a friendly CLI string (e.g. `"9:16"`) to the enum.

        Defaults to PORTRAIT when ``cli`` is ``None`` to mirror the captured
        sample's default. Raises ``ValueError`` for any unknown ratio.
        """
        if cli is None:
            return cls.PORTRAIT
        if cli not in _ASPECT_FROM_CLI:
            msg = f"Unsupported image aspect ratio {cli!r}; choose from {sorted(_ASPECT_FROM_CLI)}"
            raise ValueError(
                msg,
            )
        return _ASPECT_FROM_CLI[cli]


class Model(StrEnum):
    """Image model — wire string sent as `imageModelName`.

    Confirmed values from sample 06/07: ``NARWHAL`` (a.k.a. Nano Banana 2).
    Other values are inferred from Flow's UI labels and will be verified on
    first capture.
    """

    NARWHAL = "NARWHAL"
    GEM_PIX_2 = "GEM_PIX_2"
    IMAGEN_3_5 = "IMAGEN_3_5"
    HARBOR_SEAL = "HARBOR_SEAL"
    BELUGA_THINKING_MED = "BELUGA_THINKING_MED"

    @classmethod
    def from_cli(cls, cli: str | None) -> Model:
        """Map a friendly CLI alias to the wire enum.

        Defaults to NARWHAL when ``cli`` is ``None``. Aliases are matched
        case-insensitively after stripping whitespace.
        """
        if cli is None:
            return cls.NARWHAL
        key = cli.strip().lower()
        if key not in _MODEL_FROM_CLI:
            msg = (
                f"Unknown image model {cli!r}; choose from "
                f"{sorted({m.value for m in cls})} or aliases "
                f"{sorted(_MODEL_FROM_CLI)}"
            )
            raise ValueError(
                msg,
            )
        return _MODEL_FROM_CLI[key]


class ThinkingLevel(StrEnum):
    """Image thinking-level tier in Flow's settings pane (Low / Medium / High)."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"

    @classmethod
    def from_cli(cls, cli: str | None) -> ThinkingLevel | None:
        if cli is None:
            return None
        key = cli.strip().lower()
        if key not in _THINKING_LEVEL_FROM_CLI:
            msg = f"Unknown thinking level {cli!r}; choose from {sorted({t.value for t in cls})}"
            raise ValueError(msg)
        return _THINKING_LEVEL_FROM_CLI[key]

    def radio_index(self, option_count: int) -> int:
        """Map this level to its locale-invariant left-to-right radio index."""
        if option_count == 3:
            return {
                ThinkingLevel.LOW: 0,
                ThinkingLevel.MEDIUM: 1,
                ThinkingLevel.HIGH: 2,
            }[self]
        if option_count == 2:
            if self is ThinkingLevel.MEDIUM:
                msg = "Flow's 2-option thinking-level toggle offers only low and high (not medium)"
                raise ValueError(msg)
            return 0 if self is ThinkingLevel.LOW else 1
        msg = f"Unexpected thinking-level toggle option count: {option_count}"
        raise ValueError(msg)


class ImageResolution(StrEnum):
    """Native image resolution radio in Flow's settings pane (``1k`` / ``2k``, #1985).

    Measured on Nano Banana 3 only; the wire carries 1 or 2 in the ``Z9cAtf`` entry's slot 17.
    """

    ONE_K = "1k"
    TWO_K = "2k"

    @classmethod
    def from_cli(cls, cli: object) -> ImageResolution | None:
        if cli is None:
            return None
        if not isinstance(cli, str):
            # A queued payload is JSON: `2` or `["2k"]` must be a schema error, not an
            # AttributeError that rolls the claim back and blocks the queue.
            msg = f"image resolution must be a string, got {type(cli).__name__}"
            raise TypeError(msg)
        key = cli.strip().lower()
        try:
            return cls(key)
        except ValueError:
            msg = f"Unknown image resolution {cli!r}; choose from {[r.value for r in cls]}"
            raise ValueError(msg) from None


#: The only image model gflow supports the resolution flag for: Nano Banana 3's pane renders the
#: radio (measured 2026-12-12); nano2 and nano2-lite panes showed none; nano-pro was not inspected.
RESOLUTION_MODELS = frozenset({Model.BELUGA_THINKING_MED})
RESOLUTION_MODEL_REFUSAL = (
    "--resolution (1k or 2k) is supported with Nano Banana 3 only (--model nano3): its "
    "settings pane showed the control, and the nano2 and nano2-lite panes did not (nano-pro "
    "was not inspected)"
)


_THINKING_LEVEL_FROM_CLI: Mapping[str, ThinkingLevel] = MappingProxyType(
    {
        "low": ThinkingLevel.LOW,
        "minimal": ThinkingLevel.LOW,
        "medium": ThinkingLevel.MEDIUM,
        "high": ThinkingLevel.HIGH,
    },
)


# Module-level immutable alias maps — built once, not per-call.
_ASPECT_FROM_CLI: Mapping[str, Aspect] = MappingProxyType(
    {
        "9:16": Aspect.PORTRAIT,
        "16:9": Aspect.LANDSCAPE,
        "1:1": Aspect.SQUARE,
        "4:3": Aspect.LANDSCAPE_FOUR_THREE,
        "3:4": Aspect.PORTRAIT_THREE_FOUR,
        "8:1": Aspect.LANDSCAPE_EIGHT_ONE,
        "4:1": Aspect.LANDSCAPE_FOUR_ONE,
        "21:9": Aspect.LANDSCAPE_TWENTY_ONE_NINE,
        "3:2": Aspect.LANDSCAPE_THREE_TWO,
        "5:4": Aspect.LANDSCAPE_FIVE_FOUR,
        "1:8": Aspect.PORTRAIT_ONE_EIGHT,
        "1:4": Aspect.PORTRAIT_ONE_FOUR,
        "2:3": Aspect.PORTRAIT_TWO_THREE,
        "4:5": Aspect.PORTRAIT_FOUR_FIVE,
    },
)
ASPECT_TO_CLI: Mapping[Aspect, str] = MappingProxyType({v: k for k, v in _ASPECT_FROM_CLI.items()})

_MODEL_FROM_CLI: Mapping[str, Model] = MappingProxyType(
    {
        # NARWHAL — Nano Banana 2.1 on flow.google.com (wire BELUGA); a labs request
        # carries NARWHAL (last seen there as Nano Banana 2)
        "narwhal": Model.NARWHAL,
        "nano2": Model.NARWHAL,
        "nano21": Model.NARWHAL,
        "nano2.1": Model.NARWHAL,
        "nano-2.1": Model.NARWHAL,
        "nano-banana-2": Model.NARWHAL,
        "nano_banana_2": Model.NARWHAL,
        "nanobanana2": Model.NARWHAL,
        # GEM_PIX_2 — Nano Banana Pro
        "gem_pix_2": Model.GEM_PIX_2,
        "gem-pix-2": Model.GEM_PIX_2,
        "nano-pro": Model.GEM_PIX_2,
        "nano_pro": Model.GEM_PIX_2,
        "nanopro": Model.GEM_PIX_2,
        # HARBOR_SEAL — Nano Banana 2 Lite
        "harbor_seal": Model.HARBOR_SEAL,
        "harbor-seal": Model.HARBOR_SEAL,
        "nano2-lite": Model.HARBOR_SEAL,
        "nano2_lite": Model.HARBOR_SEAL,
        "nano-banana-2-lite": Model.HARBOR_SEAL,
        "nano_banana_2_lite": Model.HARBOR_SEAL,
        "nanobanana2lite": Model.HARBOR_SEAL,
        "nano-lite": Model.HARBOR_SEAL,
        "nano_lite": Model.HARBOR_SEAL,
        # BELUGA_THINKING_MED — Nano Banana 3 (catalog family: paper_volcano)
        "beluga_thinking_med": Model.BELUGA_THINKING_MED,
        "beluga-thinking-med": Model.BELUGA_THINKING_MED,
        "nano3": Model.BELUGA_THINKING_MED,
        "nano-3": Model.BELUGA_THINKING_MED,
        "nano-banana-3": Model.BELUGA_THINKING_MED,
        "nano_banana_3": Model.BELUGA_THINKING_MED,
        "nanobanana3": Model.BELUGA_THINKING_MED,
        # IMAGEN_3_5 — Imagen 4 (no longer in Flow's menu since 2026-08-26)
        "imagen_3_5": Model.IMAGEN_3_5,
        "imagen-3-5": Model.IMAGEN_3_5,
        "image4": Model.IMAGEN_3_5,
        "imagen4": Model.IMAGEN_3_5,
    },
)

# The name Flow's model menu shows for each tier (en, read 2026-10-08), for
# display only: never match the menu with it (locale-invariance rule).
MODEL_LABELS: Mapping[Model, str] = MappingProxyType(
    {
        Model.NARWHAL: "Nano Banana 2.1 (labs last showed Nano Banana 2)",
        Model.GEM_PIX_2: "Nano Banana Pro",
        Model.HARBOR_SEAL: "Nano Banana 2 Lite",
        Model.BELUGA_THINKING_MED: "Nano Banana 3",
        Model.IMAGEN_3_5: "Imagen 4 (not in Flow's menu)",
    },
)

# Per-model I2I reference-image cap (live-observed). Flow silently keeps only
# the first N references when more are attached, so the request is rejected up
# front rather than letting the caller believe every ref was used.
# BELUGA_THINKING_MED (Nano Banana 3) accepts 14; NARWHAL (Nano Banana 2.1) and
# GEM_PIX_2 (Nano Pro) accept 10; IMAGEN_3_5 (Imagen 4) accepts 3.
# MAX_IMAGE_REFERENCES is the ceiling for any (incl. future) model.
MAX_IMAGE_REFERENCES = 14
_DEFAULT_IMAGE_REFERENCE_CAP = 10
_IMAGE_REFERENCE_CAP: Mapping[Model, int] = MappingProxyType(
    {
        Model.NARWHAL: 10,
        Model.GEM_PIX_2: 10,
        # ponytail: NOT observed. Lite's cap has never been measured (#787 checked t2i
        # only), so it starts at the lowest cap any Flow image model is known to have.
        # A too-low cap refuses up front; a too-high one silently drops billed refs.
        # Raise it to what a live i2i with 4+ references actually keeps.
        Model.HARBOR_SEAL: 3,
        # Live-measured on flow.google.com (#1922, matching HTrJv slot 14): 14 refs
        # complete end-to-end; attaching 15 chips still serializes only 14 on ogiZ0b.
        Model.BELUGA_THINKING_MED: 14,
        Model.IMAGEN_3_5: 3,
    },
)


def reference_cap_for(model: Model) -> int:
    """Maximum number of I2I reference images *model* accepts.

    Unknown/future models fall back to :data:`_DEFAULT_IMAGE_REFERENCE_CAP` (10)
    rather than raising, avoiding silently allowing uncapped truncation while
    keeping :data:`MAX_IMAGE_REFERENCES` as the highest cap across mapped models.
    """
    return _IMAGE_REFERENCE_CAP.get(model, _DEFAULT_IMAGE_REFERENCE_CAP)


def model_aliases(model: Model) -> list[str]:
    """Sorted CLI aliases that resolve to *model* (for `gflow models`)."""
    return sorted(alias for alias, m in _MODEL_FROM_CLI.items() if m is model)


def aspect_choices() -> dict[str, str]:
    """Map each accepted CLI aspect ratio to its wire value."""
    return {ratio: aspect.value for ratio, aspect in _ASPECT_FROM_CLI.items()}


def recorded_in_project(recorded_project_id: object, target_project_id: str | None) -> bool:
    """True when the catalog records an image in the very project a generation targets (#995).

    Such a ref is already in the project, so on flow.google.com it is referenced in
    place instead of refused as a foreign media UUID. This is a routing hint only: the
    migrated composer still proves the tile is in the page's project grid before it
    selects it (``await_existing_references``) and fails loud when it is not.
    """
    return (
        isinstance(recorded_project_id, str)
        and bool(target_project_id)
        and recorded_project_id == target_project_id
    )


@dataclass(frozen=True)
class ImageRef:
    """A reference image for I2I, identified by the upload's media UUID.

    The wire shape is the dict returned by :meth:`to_wire`. The UUID comes
    from a prior ``/v1/flow/uploadImage`` call OR a generated image's media id
    (see ``samples/captured/01_upload_image.json``).

    ``display_name``, ``local_path``, and ``local_sha256`` are UI-only hints (ignored by
    :meth:`to_wire`): they let the transport attach the ref by **selecting the
    already-existing Flow asset in the picker** — located by ``name`` (the media
    UUID) in the tile's image URL, surfaced by ``display_name`` when a search is
    needed — and preferred over re-uploading a duplicate. ``local_path`` is the
    fallback file to upload only when the asset can't be located in place; its
    digest is rechecked immediately before upload.
    """

    name: str
    display_name: str = ""
    local_path: str = ""
    local_sha256: str = ""
    #: True only for an image already in the project being driven: one this run
    #: generated (``"ref": "batch:N"``) or uploaded (a local-file ref), #913. On
    #: flow.google.com only such a ref is referenced in place by the composer. A catalogued
    #: image recorded in the target project counts too (#995, :func:`recorded_in_project`).
    #: Any other UUID ref goes by id over direct HTTP where its shape is measured (#933),
    #: and is otherwise unported (exit 36).
    in_project: bool = False

    def __post_init__(self) -> None:
        # Reject empty, whitespace-only, AND whitespace-padded UUIDs.
        # Padded values would emit garbage on the wire; we don't auto-strip
        # because frozen dataclasses can't mutate, and explicit reject is
        # clearer than silently accepting malformed input.
        if not self.name or self.name != self.name.strip():
            msg = (
                "ImageRef.name must be a non-empty UUID string with no "
                "leading or trailing whitespace"
            )
            raise ValueError(
                msg,
            )
        if bool(self.local_path) != bool(self.local_sha256):
            raise ValueError("ImageRef local_path and local_sha256 must be supplied together")

    def to_wire(self) -> dict[str, str]:
        return {"imageInputType": _IMAGE_INPUT_TYPE_REFERENCE, "name": self.name}


@dataclass(frozen=True)
class AgentInstruction:
    """A custom instruction card for Google Flow's Agent Mode.

    ``title`` is the card's human-readable label. Flow's ``agentInfo`` PATCH
    **persists distinct per-card titles** (confirmed by live capture 2026-07-08),
    and Task 7's ``gflow instructions`` CRUD matches cards by title — so every
    card must carry its own title, never a shared constant. When ``title`` is
    left blank (e.g. an ephemeral ``-i "text"`` card) :meth:`resolved_title`
    derives a distinct label from the text so cards stay distinguishable in the
    project brief.
    """

    text: str
    enabled: bool = True
    image_media_ids: tuple[str, ...] = ()
    character_ids: tuple[str, ...] = ()
    title: str = ""
    # Server-assigned card id (from projectInitialData). Empty for a not-yet-
    # persisted card; ``build_agent_brief_cards`` mints one on PATCH. Preserved
    # across read-modify-write so ``--id`` selection stays valid and
    # enable/disable/rm edit the same card instead of replacing it.
    id: str = ""

    def __post_init__(self) -> None:
        # A card must carry SOMETHING the agent can act on: guideline text or at
        # least one reference (an image-only card is valid — the reference is the
        # instruction). This also lets `from_wire` parse server cards that have a
        # reference but no description.
        if not self.text.strip() and not self.image_media_ids and not self.character_ids:
            msg = "AgentInstruction needs non-empty text or at least one reference"
            raise ValueError(msg)

    @classmethod
    def from_wire(cls, card: Mapping[str, Any]) -> AgentInstruction:
        """Parse one server card (``agentInfo.projectBrief.cards[*]``).

        Character references arrive as project-scoped resource names
        (``projects/{pid}/entities/{id}``); only the trailing id is kept.
        """
        char_names = cast(_WireList, card.get("characterReferenceEntityNames") or [])
        image_ids = cast(_WireList, card.get("imageReferenceMediaIds") or [])
        return cls(
            text=str(card.get("description") or ""),
            enabled=bool(card.get("enabled")),
            image_media_ids=tuple(str(m) for m in image_ids),
            character_ids=tuple(str(n).split("/")[-1] for n in char_names),
            title=str(card.get("title") or ""),
            id=str(card.get("id") or ""),
        )

    def resolved_title(self) -> str:
        """Return the card's title, deriving one from ``text`` when blank.

        The derivation takes the first line of ``text`` and caps it so a bare
        ``-i "…"`` card still gets a distinct, human-readable label instead of
        the old hardcoded ``"Instruction title"`` that collapsed every card to
        one name (breaking title-based lookup). A reference-only card (no title
        AND no text — valid per ``__post_init__``, and produced by ``from_wire``
        from a Flow-UI reference card) derives its label from its first reference
        so this never indexes an empty ``splitlines()`` (crash guard).
        """
        title = self.title.strip()
        if title:
            return title
        text = self.text.strip()
        if text:
            first_line = text.splitlines()[0].strip()
            return f"{first_line[:57]}…" if len(first_line) > 58 else first_line  # noqa: PLR2004
        ref = self.image_media_ids or self.character_ids
        return f"Reference {ref[0][:8]}" if ref else "Instruction"

    def as_card(self) -> dict[str, Any]:
        """The card's stable JSON shape, shared by `gflow instructions --json` and MCP."""
        return {
            "id": self.id,
            "title": self.resolved_title(),
            "enabled": self.enabled,
            "text": self.text,
            "image_media_ids": list(self.image_media_ids),
            "character_ids": list(self.character_ids),
        }


def build_agent_brief_cards(
    instructions: tuple[AgentInstruction, ...], *, project_id: str
) -> list[dict[str, Any]]:
    """Serialize instruction cards for the ``agentInfo`` ``projectBrief.cards`` PATCH.

    Single source of truth shared by ``FlowApiClient.patch_agent_info`` and the
    agentic driver's reconcile path so the wire shape — and the per-card
    ``title`` (see :meth:`AgentInstruction.resolved_title`) — can never drift
    between the two. Character ids are expanded to the project-scoped entity
    resource names Flow expects.
    """
    cards: list[dict[str, Any]] = []
    for inst in instructions:
        card: dict[str, Any] = {
            # Preserve the server id across read-modify-write; mint one only for a
            # brand-new card (empty id) so `--id` selection stays stable.
            "id": inst.id or str(uuid.uuid4()),
            "title": inst.resolved_title(),
            "description": inst.text,
            "enabled": inst.enabled,
        }
        if inst.image_media_ids:
            card["imageReferenceMediaIds"] = list(inst.image_media_ids)
        if inst.character_ids:
            card["characterReferenceEntityNames"] = [
                f"projects/{project_id}/entities/{cid}" for cid in inst.character_ids
            ]
        cards.append(card)
    return cards


@dataclass(frozen=True)
class ProjectBrief:
    """A project's Agent brief as read from ``flow.projectInitialData``.

    Source of truth for ``gflow instructions`` reads — there is no
    ``GET /agentInfo`` (404); the brief rides inside ``projectInitialData``'s
    ``agentInfo`` block. ``enabled`` is the brief-level master switch;
    ``agent_toggle_state`` is the project-level Agent Mode toggle
    (``AGENT_TOGGLE_STATE_ENABLED`` / ``..._DISABLED``).
    """

    enabled: bool = False
    cards: tuple[AgentInstruction, ...] = ()
    agent_toggle_state: str | None = None

    @classmethod
    def from_agent_info(cls, agent_info: Mapping[str, Any] | None) -> ProjectBrief:
        """Build from the ``agentInfo`` object of a projectInitialData response."""
        info = agent_info or {}
        brief = cast("Mapping[str, Any]", info.get("projectBrief") or {})
        raw_cards = cast(_WireList, brief.get("cards") or [])
        cards = tuple(
            AgentInstruction.from_wire(cast("Mapping[str, Any]", c))
            for c in raw_cards
            if isinstance(c, dict)
        )
        toggle = info.get("agentToggleState")
        return cls(
            enabled=bool(brief.get("enabled")),
            cards=cards,
            agent_toggle_state=str(toggle) if isinstance(toggle, str) else None,
        )

    def find(self, *, title: str | None = None, card_id: str | None = None) -> AgentInstruction:
        """Select one card by ``card_id`` (exact) or ``title`` (case-insensitive).

        Raises ``ValueError`` when nothing matches or a title is ambiguous —
        title matching fails fast so a typo never silently edits the wrong card.
        """
        if (card_id is None) == (title is None):
            msg = "find() takes exactly one of title= or card_id="
            raise ValueError(msg)
        if card_id is not None:
            match = [c for c in self.cards if c.id == card_id]
            lookup = f"id {card_id!r}"
        else:
            assert title is not None
            key = title.strip().casefold()
            match = [c for c in self.cards if c.resolved_title().casefold() == key]
            lookup = f"title {title!r}"
        if not match:
            msg = f"no instruction card matches {lookup}"
            raise ValueError(msg)
        if len(match) > 1:
            ids = ", ".join(c.id for c in match)
            msg = f"{lookup} is ambiguous — matches cards: {ids}. Use --id to disambiguate."
            raise ValueError(msg)
        return match[0]


@dataclass(frozen=True)
class GenerateImageRequest:
    """Inputs for ONE image generation.

    T2I when ``refs`` is empty, I2I otherwise. Quantity > 1 is the caller's
    responsibility — fan out into N parallel calls sharing a batch_id.

    ``recaptcha_token`` is populated by the caller right before send via
    ``dataclasses.replace(req, recaptcha_token=minted_token)``. The empty
    string default means "unminted" — the caller is responsible for minting
    a fresh token and attaching it; the expiry contract is visible at the
    call site rather than buried inside the body builder.
    """

    prompt: str
    aspect: Aspect = Aspect.PORTRAIT
    model: Model = Model.NARWHAL
    refs: tuple[ImageRef, ...] = ()
    # Local reference-image files for I2I — attached through the editor's media
    # dialog by the ui_automation transport (the REST uploadImage path 401s).
    # The common i2i case; `refs` (pre-uploaded UUIDs) would need library-select.
    ref_paths: tuple[Path, ...] = ()
    # Flow CHARACTER entity ids to reference (project-scoped, attached via the
    # Add-Media → Personagens picker by the ui_automation transport). Entities
    # keep generated subjects consistent with a locked character. They count
    # toward the same per-model reference cap as image refs.
    reference_entities: tuple[str, ...] = ()
    # Optional display names paired with reference_entities (used by the UI
    # picker when an id-keyed tile can't be located by id alone).
    reference_entity_names: tuple[str, ...] = ()
    recaptcha_token: str = ""  # populated by caller right before send; "" means unminted
    # number of images to generate (1–4); UI transport uses this to set Flow's count tab
    count: int = 1
    # Custom instructions for Flow's Agent Mode (only applicable when agentic UI cohort is active)
    instructions: tuple[AgentInstruction, ...] | None = None
    # Tool provenance (recorded, never sent on the wire). ``original_prompt`` is
    # the user's pre-tool text when a ``--tool`` rewrote ``prompt``; ``tool`` is
    # the applied-tool snapshot for ``operations.metadata_json.tool``. Both are
    # ignored by the body builders. (PR2 §8)
    original_prompt: str | None = None
    tool: AppliedTool | None = None
    # Requested Flow UI arm (#299) from --ui-mode; None → resolve from
    # GFLOW_CLI_UI_MODE / default at the transport. Not sent on the wire.
    ui_mode: UiMode | None = None
    # Requested Flow image thinking level (None → leave Flow's toggle untouched).
    thinking_level: ThinkingLevel | None = None
    # Requested native resolution radio (None -> leave Flow's pane as it is). Nano Banana 3
    # only; never sent over direct HTTP (unmeasured there), so it forces the UI route.
    resolution: ImageResolution | None = None

    def __post_init__(self) -> None:
        if not self.prompt or not self.prompt.strip():
            msg = "GenerateImageRequest.prompt must be non-empty"
            raise ValueError(msg)
        if self.resolution is not None and self.model not in RESOLUTION_MODELS:
            raise ValueError(RESOLUTION_MODEL_REFUSAL)
        if not 1 <= self.count <= 4:
            msg = f"GenerateImageRequest.count must be 1–4, got {self.count}"
            raise ValueError(msg)
        n_refs = len(self.refs) + len(self.ref_paths) + len(self.reference_entities)
        cap = reference_cap_for(self.model)
        if n_refs > cap:
            msg = f"{self.model.value} allows at most {cap} reference(s); got {n_refs}"
            raise ValueError(
                msg,
            )


def _client_context(*, project_id: str, recaptcha_token: str, session_id: str) -> dict[str, Any]:
    """Build the `clientContext` block — used both at root and per-request."""
    return {
        "recaptchaContext": {
            "token": recaptcha_token,
            "applicationType": _RECAPTCHA_APP_TYPE,
        },
        "projectId": project_id,
        "tool": _CLIENT_TOOL,
        "sessionId": session_id,
    }


def _build_batch_generate_images_body(
    req: GenerateImageRequest,
    *,
    project_id: str,
    batch_id: str,
    seed: int,
    session_id: str,
) -> dict[str, Any]:
    """Build the JSON body for `POST /v1/projects/{id}/flowMedia:batchGenerateImages`.

    Shape mirrors ``samples/captured/06_batchGenerateImages.json`` and
    ``07_batchGenerateImages_seeded.json``. Every field present in those
    samples is required; nothing extra is added.

    The reCAPTCHA token is read from ``req.recaptcha_token``. Callers MUST
    attach a freshly minted token via ``dataclasses.replace(req,
    recaptcha_token=token)`` before calling this function.
    """
    cc = _client_context(
        project_id=project_id,
        recaptcha_token=req.recaptcha_token,
        session_id=session_id,
    )
    request: dict[str, Any] = {
        # `clientContext` is duplicated inside the request — same shape, same token.
        "clientContext": _client_context(
            project_id=project_id,
            recaptcha_token=req.recaptcha_token,
            session_id=session_id,
        ),
        "imageModelName": req.model.value,
        "imageAspectRatio": req.aspect.value,
        "structuredPrompt": {"parts": [{"text": req.prompt}]},
        "seed": seed,
        # Always present — empty list for T2I, populated for I2I.
        "imageInputs": [r.to_wire() for r in req.refs],
    }
    # Character entity references. Shape confirmed by live capture (2026-06-08):
    # the image submit carries `referenceEntities: [{"entityId": <id>}]`. Added
    # only when present so plain t2i/i2i bodies stay byte-identical to the
    # captured samples. The ui_automation transport attaches entities via the
    # Personagens picker and lets Flow's JS build this; non-UI transports rely
    # on this serialization.
    if req.reference_entities:
        request["referenceEntities"] = [{"entityId": e} for e in req.reference_entities]
    return {
        "clientContext": cc,
        "mediaGenerationContext": {"batchId": batch_id},
        "useNewMedia": True,
        "requests": [request],
    }
