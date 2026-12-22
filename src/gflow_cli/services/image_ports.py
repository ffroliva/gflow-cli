"""The image provider port, and names shared by the image providers."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

# Catalog profile of Gemini API generations. The dot keeps rename and auto-naming from
# producing it; `gflow auth login` and `ProfileLease` refuse it.
GEMINI_PROFILE = "gemini.api"
#: What a caller does after a Gemini run whose outcome is unknown.
GEMINI_RECONCILE = "Check the output directory and the usage of this API key in Google AI Studio."


def is_reserved_profile_dir(profile_dir: Path) -> bool:
    """True when *profile_dir* is, or is under, the Gemini catalog profile's directory."""
    reserved = f"profile_{GEMINI_PROFILE}"
    # Windows drops trailing dots and spaces on create; resolve() keeps them on a missing path.
    parts = profile_dir.expanduser().resolve().parts
    return any(part.rstrip(". ").casefold() == reserved for part in parts)


@dataclass(frozen=True)
class ReferenceImage:
    data: bytes = field(repr=False)
    mime_type: str


@dataclass(frozen=True)
class ImageCall:
    """One request for one image, in gflow's own terms."""

    prompt: str
    #: One of nano2, nano3, nano-pro, nano2-lite; any other value raises exit 11 before a
    #: request.
    model: str
    aspect: str  # ratio, e.g. "16:9"
    references: tuple[ReferenceImage, ...] = ()
    previous_interaction_id: str | None = None


@dataclass(frozen=True)
class ImageResult:
    data: bytes = field(repr=False)
    mime_type: str
    interaction_id: str | None
    usage: Mapping[str, int]


class ImageProvider(Protocol):
    async def generate(self, call: ImageCall) -> ImageResult:
        """Make one image. Every error raised states ``charged`` and ``next_action``.

        A gone ``previous_interaction_id`` raises ConfigurationError with ``status == 404``.
        """
        ...
