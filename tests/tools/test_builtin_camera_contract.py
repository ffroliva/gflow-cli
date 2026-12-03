"""Pin the per-shot camera contract in the built-in creative-director and storyboard tools.

The tools are LLM instructions, so the contract is the template text. No model is called.
"""

from __future__ import annotations

import pytest

from gflow_cli.tools.registry import get_tool, reset_registry
from gflow_cli.tools.runtime import build_instruction


def setup_function() -> None:
    reset_registry()


def _template(name: str) -> str:
    return get_tool(name).config.system_template


@pytest.mark.parametrize(
    "phrase",
    [
        "Camera (REQUIRED for video prompts)",
        "camera position",
        "angle",
        "framing",
        "lens",
        "camera movement",
        "speed and direction",
        "locked\noff",
        "focus",
        "NEVER leave the camera position or the\ncamera movement unstated",
    ],
)
def test_creative_director_requires_camera_fields(phrase: str) -> None:
    assert phrase in _template("creative-director")


def test_creative_director_keeps_composition_and_five_components() -> None:
    template = _template("creative-director")
    for heading in ("Component 1", "Component 2", "Component 3", "Component 4 —", "Component 5"):
        assert heading in template
    assert "Keep Composition for the arrangement inside the frame" in template


def test_creative_director_camera_reaches_the_video_instruction() -> None:
    instruction = build_instruction(get_tool("creative-director").config, "cinematic", "video")
    assert "camera movement" in instruction
    assert "Apply this cinematic style vocabulary" in instruction


@pytest.mark.parametrize(
    "phrase",
    [
        "Camera contract (required in EVERY panel)",
        "Framing:",
        "Camera position and angle:",
        "Lens:",
        "Camera movement:",
        '"locked off"',
        "NEVER leave the movement unstated",
        "Duration:",
        "in seconds",
        "Emphasis:",
        "extreme wide, wide, medium, medium close-up, close-up, extreme close-up",
        "CONSECUTIVE panels MUST contrast clearly in shot scale or camera angle",
        "screen direction",
    ],
)
def test_storyboard_requires_camera_contract_per_panel(phrase: str) -> None:
    assert phrase in _template("storyboard")


def test_storyboard_keeps_promised_output_format() -> None:
    template = _template("storyboard")
    assert "Produce exactly the number of panels requested (default is 4" in template
    assert "separated by a blank line" in template
    assert "Output ONLY the raw prompt paragraphs." in template
    assert 'no labels like "Panel 1:"' in template


def test_storyboard_lets_the_camera_vary_between_panels() -> None:
    # The continuity rule must not freeze lens, position or movement across panels.
    template = _template("storyboard")
    assert "identical camera characteristics" not in template
    assert "Only the lens, camera position, and camera movement change" in template
