"""Domain types and pure helpers for Nano Banana 3 image layer decomposition and SVG output."""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from gflow_cli.api.image import CLASSIC_IMAGE_ASPECTS, Aspect
from gflow_cli.errors import ConfigurationError
from gflow_cli.paths import image_dimensions, jpeg_exif_orientation

if TYPE_CHECKING:
    from collections.abc import Sequence

#: Flow's public first-party "SVG Editor" template applet id and version (required by ``NY6MHc``).
SVG_EDITOR_APPLET_ID = "73537abf-077c-4a0f-a2bc-780034e741db"
SVG_EDITOR_APPLET_VERSION = "0028d773-d0a4-488d-a018-49255bda3c79"
#: Measured guard in Flow's ``GENERATE_SVG_LAYERS`` handler: ``(base ? 1 : 0) + refs.length <= 14``.
MAX_SVG_IMAGE_INPUTS = 14

_UNSAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_HREF_RE = re.compile(r"""(?P<attr>\b(?:xlink:)?href\s*=\s*)(?P<q>["'])(?P<val>[^"']+)(?P=q)""")
_ASPECT_RATIO_VALUES = {
    Aspect.SQUARE: 1.0,
    Aspect.PORTRAIT: 9.0 / 16.0,
    Aspect.LANDSCAPE: 16.0 / 9.0,
    Aspect.PORTRAIT_THREE_FOUR: 3.0 / 4.0,
    Aspect.LANDSCAPE_FOUR_THREE: 4.0 / 3.0,
}
# Keep SVG's original tie-break order while sourcing membership from the shared set.
_ASPECT_RATIOS: tuple[tuple[Aspect, float], ...] = tuple(
    (CLASSIC_IMAGE_ASPECTS[index], _ASPECT_RATIO_VALUES[CLASSIC_IMAGE_ASPECTS[index]])
    for index in (0, 1, 2, 4, 3)
)
#: Measured ``NY6MHc`` SVG aspect ratios (unmeasured ratios must not reach the wire).
SVG_MEASURED_ASPECTS: frozenset[Aspect] = frozenset(aspect for aspect, _ in _ASPECT_RATIOS)


@dataclass(frozen=True)
class DecomposedLayer:
    """One layer returned by ``b7qELb`` (background plate or transparent RGBA PNG)."""

    index: int
    media_id: str
    workflow_id: str
    mime_type: str
    dimensions: tuple[int, int] | None = None
    path: Path | None = None


@dataclass(frozen=True)
class DecomposeLayersResult:
    """Complete result of one ``b7qELb`` layer-decomposition call."""

    source_media_id: str
    project_id: str
    workflow_id: str | None
    collection_id: str | None
    layers: tuple[DecomposedLayer, ...]


@dataclass(frozen=True)
class SvgLayerAsset:
    """One raster asset referenced by a layered SVG returned by ``NY6MHc``."""

    filename: str
    mime_type: str
    image_url: str
    media_id: str
    path: Path | None = None


@dataclass(frozen=True)
class LayeredSvgResult:
    """Complete result of one ``NY6MHc`` layered-SVG generation call."""

    project_id: str
    media_id: str | None
    workflow_id: str | None
    collection_id: str | None
    svg_code: str
    svg_path: Path | None
    embedded: bool
    preview_url: str | None
    layers: tuple[SvgLayerAsset, ...]


def sanitize_layer_filename(name: str, fallback: str) -> str:
    """Return a safe single-segment filename with no directory separators or traversal."""
    leaf = name.replace("\\", "/").rsplit("/", 1)[-1].strip().strip(".")
    cleaned = _UNSAFE_NAME_RE.sub("_", leaf).strip("._")
    if not cleaned or cleaned in (".", ".."):
        return fallback
    return cleaned


def rewrite_svg_hrefs(svg_code: str, renames: dict[str, str]) -> str:
    """Rewrite ``href`` / ``xlink:href`` attributes matching keys in *renames*."""
    if not renames:
        return svg_code

    def _replace(match: re.Match[str]) -> str:
        replacement = renames.get(match.group("val"))
        if replacement is None:
            return match.group(0)
        q = match.group("q")
        return f"{match.group('attr')}{q}{replacement}{q}"

    return _HREF_RE.sub(_replace, svg_code)


def embed_svg_layers(svg_code: str, assets: dict[str, tuple[str, bytes]]) -> str:
    """Inline referenced layer rasters in ``svg_code`` as base64 ``data:`` URIs."""

    def _replace(match: re.Match[str]) -> str:
        val = match.group("val")
        entry = assets.get(val)
        if entry is None:
            return match.group(0)
        mime, raw = entry
        safe_mime = mime if mime.startswith("image/") else "image/png"
        b64 = base64.b64encode(raw).decode("ascii")
        q = match.group("q")
        return f"{match.group('attr')}{q}data:{safe_mime};base64,{b64}{q}"

    return _HREF_RE.sub(_replace, svg_code)


def validate_svg_image_count(base_image: object | None, references: Sequence[object]) -> None:
    """Enforce Flow's 14-image combined ceiling (base image + reference images)."""
    total = (1 if base_image is not None else 0) + len(references)
    if total > MAX_SVG_IMAGE_INPUTS:
        raise ConfigurationError(
            detail=(
                f"image svg accepts at most {MAX_SVG_IMAGE_INPUTS} combined input images "
                f"(base --image plus --ref), got {total}."
            ),
            remediation_hint=(
                f"Pass at most {MAX_SVG_IMAGE_INPUTS} images across --image and --ref; "
                "nothing was sent."
            ),
        )


def infer_aspect_for_image(path: Path) -> Aspect:
    """Pick the closest supported Flow :class:`Aspect` for a local image file."""
    try:
        data = path.read_bytes()
    except OSError:
        return Aspect.LANDSCAPE
    dims = image_dimensions(data)
    if dims is None or dims[0] <= 0 or dims[1] <= 0:
        return Aspect.LANDSCAPE
    width, height = dims
    if jpeg_exif_orientation(data) in (5, 6, 7, 8):
        width, height = height, width
    ratio = width / height
    return min(_ASPECT_RATIOS, key=lambda item: abs(item[1] - ratio))[0]


def input_stem(item: Path | str | None, fallback: str) -> str:
    """A short label for a run folder: a file's stem, or a media id's first 8 characters."""
    if isinstance(item, Path):
        return item.stem
    return item[:8] if item else fallback


def default_run_dir(output_dir: Path, kind: str, label: str) -> Path:
    """``<output_dir>/<kind>/<UTC stamp>_<label>``, the folder a run writes to by default."""
    stamp = datetime.now(tz=UTC).strftime("%Y%m%d-%H%M%S")
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in label)[:32].strip("_") or kind
    return output_dir / kind / f"{stamp}_{safe}"


def layers_payload(
    result: DecomposeLayersResult, out_dir: Path, warnings: list[dict[str, str]]
) -> dict[str, Any]:
    """The JSON result of ``image layers`` and ``gflow_decompose_image_layers``."""
    payload: dict[str, Any] = {
        "status": "ok",
        "project_id": result.project_id,
        "source_media_id": result.source_media_id,
        "workflow_id": result.workflow_id,
        "collection_id": result.collection_id,
        "out_dir": str(out_dir),
        "layers": [
            {
                "index": layer.index,
                "media_id": layer.media_id,
                "workflow_id": layer.workflow_id,
                "mime_type": layer.mime_type,
                "dimensions": list(layer.dimensions) if layer.dimensions else None,
                "path": str(layer.path) if layer.path else None,
            }
            for layer in result.layers
        ],
    }
    if warnings:
        payload["warnings"] = warnings
    return payload


def svg_payload(
    result: LayeredSvgResult, out_dir: Path, warnings: list[dict[str, str]]
) -> dict[str, Any]:
    """The JSON result of ``image svg`` and ``gflow_generate_svg_layers``."""
    payload: dict[str, Any] = {
        "status": "ok",
        "project_id": result.project_id,
        "media_id": result.media_id,
        "workflow_id": result.workflow_id,
        "collection_id": result.collection_id,
        "svg_path": str(result.svg_path) if result.svg_path else None,
        "embedded": result.embedded,
        "out_dir": str(out_dir),
        "layers": [
            {
                "filename": asset.filename,
                "media_id": asset.media_id,
                "mime_type": asset.mime_type,
                "path": str(asset.path) if asset.path else None,
            }
            for asset in result.layers
        ],
    }
    if warnings:
        payload["warnings"] = warnings
    return payload
