"""Direct, credit-free read-only MCP tool for finding seams between overlapping clips."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated, Any

from pydantic import Field

from gflow_cli.mcp import tools as common
from gflow_cli.mcp.out_file import checked_input
from gflow_cli.mcp.server import server
from gflow_cli.services.video_seam import (
    DEFAULT_MAX_SCORE,
    DEFAULT_SAMPLE_FPS,
    MAX_OVERLAP_S,
    MAX_SAMPLE_FPS,
    MAX_SAMPLE_INTERVALS,
    MIN_SAMPLE_FPS,
    find_video_seam,
    seam_result_payload,
)


@server.tool(
    name="gflow_video_seam",
    description=(
        "Find the best cut between two self-contained local video clips. "
        f"The product of overlap and sample_fps must be at most {MAX_SAMPLE_INTERVALS}. "
        "Returns cut_a, cut_b, drift, score, and nominal_score. Read-only and credit-free; "
        "input paths are confined to the configured output directory and GFLOW_CLI_MCP_INPUT_DIRS "
        "over HTTP, or over stdio when GFLOW_CLI_MCP_INPUT_DIRS is set. Needs the chain extra "
        "(PyAV)."
    ),
)
@common._guarded  # pyright: ignore[reportPrivateUsage]
async def gflow_video_seam(
    clip_a: str,
    clip_b: str,
    overlap: Annotated[float, Field(gt=0.0, le=MAX_OVERLAP_S, strict=True)],
    max_score: Annotated[float, Field(gt=0.0, le=1.0, strict=True)] = DEFAULT_MAX_SCORE,
    sample_fps: Annotated[float, Field(ge=MIN_SAMPLE_FPS, le=MAX_SAMPLE_FPS, strict=True)] = (
        DEFAULT_SAMPLE_FPS
    ),
) -> dict[str, Any]:
    """Find the best seam between CLIP_A's tail and CLIP_B's head without modifying files."""
    resolved_a, refusal = checked_input(clip_a)
    if refusal:
        return common._bad_param("Invalid Input", f"Input {refusal}")  # pyright: ignore[reportPrivateUsage]
    resolved_b, refusal = checked_input(clip_b)
    if refusal:
        return common._bad_param("Invalid Input", f"Input {refusal}")  # pyright: ignore[reportPrivateUsage]
    result = await asyncio.to_thread(
        find_video_seam,
        Path(resolved_a),
        Path(resolved_b),
        overlap=overlap,
        max_score=max_score,
        sample_fps=sample_fps,
    )
    return seam_result_payload(result)
