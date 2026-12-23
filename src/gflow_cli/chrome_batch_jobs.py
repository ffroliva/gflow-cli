"""Scene manifests and durable submission records for Chrome batches."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Annotated, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StringConstraints

Nonempty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
CreditCap = Annotated[StrictInt, Field(ge=0)]
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}


class _Job(BaseModel):
    model_config = ConfigDict(extra="forbid")
    output: Path
    prompt: Nonempty
    max_credits: CreditCap


class ImageJob(_Job):
    type: Literal["image"]
    refs: tuple[Path, ...] = ()


class VideoJob(_Job):
    type: Literal["video"]
    frame: Path
    model: Nonempty
    aspect: Nonempty


Job = ImageJob | VideoJob


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    jobs: Annotated[list[Annotated[Job, Field(discriminator="type")]], Field(min_length=1)]


def marker(output: Path) -> Path:
    return output.with_name(f".{output.name}.gflow-submitted")


def load_jobs(path: Path) -> list[Job]:
    jobs = Manifest.model_validate_json(path.read_bytes()).jobs
    parent = path.resolve().parent
    outputs: set[Path] = set()
    for job in jobs:
        # Keep the leaf entry unresolved to reject/skip an existing symlink.
        output = parent / job.output
        job.output = output.parent.resolve() / output.name
        suffixes = _IMAGE_SUFFIXES if isinstance(job, ImageJob) else {".mp4"}
        if not job.output.parent.is_dir() or job.output.suffix.lower() not in suffixes:
            raise ValueError(
                f"{job.output}: output must have a supported format and existing folder."
            )
        if job.output in outputs:
            raise ValueError(f"{job.output}: multiple scenes use this output.")
        outputs.add(job.output)
        if os.path.lexists(job.output) or os.path.lexists(marker(job.output)):
            continue
        if isinstance(job, ImageJob):
            job.refs = tuple((parent / ref).resolve() for ref in job.refs)
            inputs = job.refs
        else:
            job.frame = (parent / job.frame).resolve()
            inputs = (job.frame,)
        for ref in inputs:
            if not ref.is_file() or ref.suffix.lower() not in _IMAGE_SUFFIXES:
                raise ValueError(f"{ref}: expected a local PNG, JPEG or WebP input.")
    return jobs


def recorded_quote(output: Path) -> int | None:
    path = marker(output)
    if not os.path.lexists(path):
        return None
    data: object = json.loads(path.read_text(encoding="utf-8"))
    amount = cast("dict[str, object]", data).get("credits") if isinstance(data, dict) else None
    if type(amount) is not int or amount < 0:
        raise ValueError(f"{path}: unreadable submission record.")
    return amount


def record_submit(output: Path, credits: int, project: str) -> None:
    """Publish a durable, exclusive record before asking Flow to generate."""
    if os.path.lexists(output):
        raise FileExistsError(f"Output already exists: {output}")
    with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as staged:
        temp = Path(staged.name)
        try:
            staged.write(json.dumps({"credits": credits, "project": project}).encode("utf-8"))
            staged.flush()
            os.fsync(staged.fileno())
            os.link(temp, marker(output))
            directory = os.open(output.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            temp.unlink(missing_ok=True)
