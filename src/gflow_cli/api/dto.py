"""Typed DTOs for Flow API requests/responses.

All frozen dataclasses — once constructed, instances are immutable and
hashable. Parsers (`*.from_response`) defensively read JSON dicts and
raise `ValueError` on missing/malformed fields rather than letting
KeyErrors leak.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal, cast

if TYPE_CHECKING:
    from gflow_cli.errors import GFlowError


GenerationPhase = Literal["submit_attempted", "remote_started", "submit_refused"]


@dataclass(frozen=True)
class GenerationCheckpoint:
    """A phase observation emitted at the generation submit boundary (Task C1).

    Monotonic phases: ``submit_attempted`` is emitted immediately BEFORE the
    credit-spending UI gesture; ``remote_started`` is emitted when the
    authoritative Flow handle is first observed (video: the
    ``batchAsyncGenerateVideo*`` operation name; image: the generated media and
    workflow UUIDs).

    Records ONLY Flow handle identifiers + phase — never prompts, headers,
    cookies, or signed URLs. The seam only observes; later queue tasks (C3/C5)
    persist these checkpoints for handle-only reconciliation.
    """

    phase: GenerationPhase
    operation_id: str | None = None
    media_ids: tuple[str, ...] = ()
    workflow_ids: tuple[str, ...] = ()


# Sync observer invoked by FlowApiClient at each generation phase boundary.
# A ``None`` observer means zero behaviour change.
GenerationCheckpointObserver = Callable[[GenerationCheckpoint], None]


@dataclass(frozen=True)
class CreditsInfo:
    """Current Flow balance, read from flow.google.com's ``nzlxg`` reply (#795).

    The tier fields came from the retired labs ``GET /v1/credits`` route. ``nzlxg`` carries
    no tier or SKU that has been identified, so they stay ``None``; they are kept so the
    JSON shape of ``gflow credits`` and ``gflow_get_credits`` does not change.
    """

    credits: int
    subscription_credits: int | None = None
    user_paygate_tier: str | None = None
    service_tier: str | None = None
    sku: str | None = None

    @classmethod
    def from_nzlxg(cls, payload: object) -> CreditsInfo:
        """Parse ``nzlxg``'s reply without coercing a malformed balance to zero.

        ``[0]`` is the balance the account menu shows: it matched in 5/5 reads, one of
        them after a 10-credit spend (docs/superpowers/spikes/2026-10-22-credits-balance-
        on-nzlxg.md). ``[5]`` moved with it and is not read.

        At a zero balance JSPB omits both default-zero fields: ``[0]`` and ``[5]`` arrive as
        null (measured live, #1632). That reads as 0 only when the rest of the frame keeps its
        measured shape (integers at ``[2]`` and ``[3]``, a list ``[6]``), so a truncated reply
        still fails.
        """
        items = cast("list[object]", payload) if isinstance(payload, list) else []
        value = items[0] if items else None
        if value is None and _is_zero_balance_frame(items):
            value = 0
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            msg = "unexpected nzlxg reply shape: [0] must be a non-negative integer"
            raise ValueError(msg)
        return cls(credits=value)


def _is_zero_balance_frame(items: list[object]) -> bool:
    """``[None, int|None, int, int, _, None, [...]]``: the ``nzlxg`` reply at 0 credits.

    JSPB omits any field equal to 0, so ``[1]`` may be null too; ``[2]`` and ``[3]`` were
    integers on every measured frame (8 and 1 at 50 credits, 2 and 2 at 0).
    """
    if len(items) < 7 or items[0] is not None or items[5] is not None:
        return False
    return (
        (items[1] is None or _is_int(items[1]))
        and _is_int(items[2])
        and _is_int(items[3])
        and isinstance(items[6], list)
    )


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


@dataclass(frozen=True)
class ProjectInfo:
    """A Flow project — owns assets, jobs, library entries."""

    project_id: str
    title: str
    title_unconfirmed: bool = field(default=False, repr=False, compare=False)

    def title_warnings(self) -> list[dict[str, str]]:
        """#1784: the result warning for a project Flow saved under another title, else none."""
        if not self.title_unconfirmed:
            return []
        return [
            {
                "type": "project_title_unconfirmed",
                "project_id": self.project_id,
                "saved_title": self.title,
                "message": (
                    "Flow did not confirm the requested title; "
                    f"the project is saved as {self.title!r}."
                ),
            }
        ]

    @classmethod
    def from_create_response(cls, data: dict[str, Any]) -> ProjectInfo:
        """Parse `POST .../project.createProject` JSON.

        Wire shape:
          {result: {data: {json: {result: {projectId, projectInfo: {projectTitle}}}}}}
        """
        try:
            inner = data["result"]["data"]["json"]["result"]
            return cls(
                project_id=inner["projectId"],
                title=inner["projectInfo"]["projectTitle"],
            )
        except (KeyError, TypeError) as e:
            msg = f"unexpected createProject response shape: {e}"
            raise ValueError(msg) from e


@dataclass(frozen=True)
class AssetInfo:
    """A media asset (image or video) registered in a Flow project."""

    name: str  # asset UUID
    project_id: str
    workflow_id: str
    display_name: str
    width: int
    height: int

    @classmethod
    def from_upload_response(cls, data: dict[str, Any]) -> AssetInfo:
        """Parse `POST /v1/flow/uploadImage` JSON.

        Wire shape:
          {media: {name, projectId, workflowId, image: {dimensions: {width, height}}, ...},
           workflow: {metadata: {displayName}, ...}}
        """
        try:
            media = data["media"]
            dims = media.get("image", {}).get("dimensions", {})
            return cls(
                name=media["name"],
                project_id=media["projectId"],
                workflow_id=media["workflowId"],
                display_name=data.get("workflow", {}).get("metadata", {}).get("displayName", ""),
                width=int(dims.get("width", 0)),
                height=int(dims.get("height", 0)),
            )
        except (KeyError, TypeError) as e:
            msg = f"unexpected uploadImage response shape: {e}"
            raise ValueError(msg) from e


@dataclass(frozen=True)
class UploadedImage:
    """Result of `POST /v1/flow/uploadImage` — image-MVP shape.

    A trimmed companion to `AssetInfo` that exposes the fields image
    workflows actually need: the asset id, its workflow id, and the
    pixel dimensions packed as a `(width, height)` tuple.
    """

    media_name: str  # asset UUID — the same id used for imageInputs.name
    workflow_id: str
    dimensions: tuple[int, int]  # (width, height)

    @classmethod
    def from_upload_response(cls, data: dict[str, Any]) -> UploadedImage:
        """Parse `POST /v1/flow/uploadImage` JSON.

        Wire shape:
          {media: {name, workflowId, image: {dimensions: {width, height}}, ...}, ...}
        """
        try:
            media = data["media"]
            dims = media.get("image", {}).get("dimensions", {})
            return cls(
                media_name=media["name"],
                workflow_id=media["workflowId"],
                dimensions=(int(dims.get("width", 0)), int(dims.get("height", 0))),
            )
        except (KeyError, TypeError) as e:
            msg = f"unexpected uploadImage response shape: {e}"
            raise ValueError(msg) from e


@dataclass(frozen=True)
class GeneratedImage:
    """One image produced by `flowMedia:batchGenerateImages`.

    Captured wire shape (per media[] item):
      {name, workflowId,
       image: {generatedImage: {seed, prompt, modelNameType, workflowId,
                                fifeUrl, aspectRatio, ...},
               dimensions: {width, height}}}
    """

    media_name: str  # asset UUID — Flow's id for this generated image
    workflow_id: str
    seed: int
    prompt: str
    # e.g. "NARWHAL". None when the host's reply carries no model at all (#789):
    # labs' `batchGenerateImages` returns `modelNameType`, the migrated host's
    # `ogiZ0b` does not, and echoing the request back would assert an attribution
    # nobody observed — one `recorder.py` then persists as `AssetRecord.model`.
    model_name_type: str | None
    aspect_ratio: str  # e.g. "IMAGE_ASPECT_RATIO_PORTRAIT"
    fife_url: str  # CDN URL — usually expires after ~6 hours
    dimensions: tuple[int, int]  # (width, height)
    media_generation_id: str | None = None
    # Flow-assigned display name (from the response's `workflows[]` array). This
    # is the searchable label the media picker shows — recorded so a generated
    # image can be referenced by name later. Original find by @C1ph3r404 (#253).
    display_name: str | None = None
    # The transport that produced this image ("direct_http"); None = the default UI path.
    # Recorded into the asset's metadata_json and the weekly telemetry, never sent.
    transport: str | None = None
    # The browser's visibility ("headless" / "headed") and whether a submit Flow refused
    # was retried, as the generation surface observed them; recorded and in ``--json``.
    visibility: str | None = None
    retried: bool = False
    # Owning Flow project id when the producing reply named it (migrated iFxMud triple).
    # Lets the download reach Flow's own original-quality source; None when unknown.
    project_id: str | None = None

    @property
    def route(self) -> str:
        """``"direct"`` when the image came over direct HTTP, else ``"ui"``."""
        return "direct" if self.transport == "direct_http" else "ui"

    @property
    def is_signed_url(self) -> bool:
        """True when the fife URL carries a `Signature=` query parameter."""
        return "Signature=" in self.fife_url

    @classmethod
    def from_response_item(cls, item: dict[str, Any]) -> GeneratedImage:
        """Parse one element of the `media[]` array in a batchGenerateImages response."""
        try:
            image = item["image"]
            generated = image["generatedImage"]
            dims = image["dimensions"]
            return cls(
                media_name=item["name"],
                workflow_id=item["workflowId"],
                seed=int(generated["seed"]),
                prompt=generated["prompt"],
                model_name_type=generated["modelNameType"],
                aspect_ratio=generated["aspectRatio"],
                fife_url=generated["fifeUrl"],
                dimensions=(int(dims["width"]), int(dims["height"])),
                media_generation_id=generated.get("mediaGenerationId"),
            )
        except (KeyError, TypeError) as e:
            msg = f"unexpected batchGenerateImages media item shape: {e}"
            raise ValueError(msg) from e

    @classmethod
    def from_response_dict(cls, data: dict[str, Any]) -> list[GeneratedImage]:
        """Parse the full `flowMedia:batchGenerateImages` response into a list.

        Wire shape:
          {media: [<item>, ...], workflows: [...]}
        Always returns a list — even when the API returns a single entry.
        """
        try:
            media = data["media"]
        except (KeyError, TypeError) as e:
            msg = f"unexpected batchGenerateImages response shape: {e}"
            raise ValueError(msg) from e
        if not isinstance(media, list):
            msg = "unexpected batchGenerateImages response shape: media is not a list"
            raise ValueError(msg)
        # Flow returns display names in a sibling `workflows[]` array keyed by
        # workflow id (mirrors AssetInfo.from_upload_response). Build the lookup
        # once and inject the name onto each parsed image. (Find by @C1ph3r404.)
        workflow_names = cls._workflow_display_names(data.get("workflows"))
        items = cast("list[dict[str, Any]]", media)
        results: list[GeneratedImage] = []
        for item in items:
            img = cls.from_response_item(item)
            name = workflow_names.get(img.workflow_id)
            if name:
                img = replace(img, display_name=name)
            results.append(img)
        return results

    @staticmethod
    def _workflow_display_names(workflows: object) -> dict[str, str]:
        """Map workflow id → displayName from the response's ``workflows[]``."""
        names: dict[str, str] = {}
        if not isinstance(workflows, list):
            return names
        for w in cast("list[Any]", workflows):
            if not isinstance(w, dict):
                continue
            entry = cast("dict[str, Any]", w)
            w_id = entry.get("name")
            metadata = entry.get("metadata")
            if isinstance(w_id, str) and isinstance(metadata, dict):
                display_name = cast("dict[str, Any]", metadata).get("displayName")
                if isinstance(display_name, str) and display_name:
                    names[w_id] = display_name
        return names


@dataclass(frozen=True)
class BatchSubmissionResult:
    """Per-prompt outcome from `UiAutomationTransport.generate_images_batch`.

    `project_id` is identical across all results of a single batch (the
    shared Flow project the editor stayed mounted on). `prompt_idx` is the
    0-based submission position. `prompt_hash` is the SHA-256 prefix used
    consistently across image_batch's structlog events.
    """

    status: Literal["ok", "fail"]
    project_id: str
    prompt_idx: int
    prompt_hash: str
    images: tuple[GeneratedImage, ...] = ()
    error: GFlowError | None = None
