"""Pin the per-shot camera contract in the built-in creative-director and storyboard tools.

The tools are LLM instructions, so the contract is the template text. No model is called.
"""

from __future__ import annotations

import pytest

from gflow_cli.tools.registry import get_tool, reset_registry
from gflow_cli.tools.runtime import build_instruction
from gflow_cli.tools.spec import ToolConfig


def setup_function() -> None:
    reset_registry()


def _template(name: str) -> str:
    return get_tool(name).config.system_template


@pytest.mark.parametrize(
    "phrase",
    [
        "Camera (REQUIRED for video prompts)",
        "camera position",
        "lens",
        "camera movement",
        "speed and direction",
        "locked\noff",
        "Target medium line says video",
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


@pytest.mark.parametrize("tool", ["creative-director", "storyboard"])
def test_instruction_names_the_target_medium(tool: str) -> None:
    config = get_tool(tool).config
    video = build_instruction(config, None, "video")
    image = build_instruction(config, None, "image")
    assert video != image
    assert "Target medium: video" in video
    assert "Target medium: image" in image


@pytest.mark.parametrize("tool", ["creative-director", "storyboard"])
def test_no_category_keeps_the_untargeted_instruction(tool: str) -> None:
    # `gflow tools run` passes no category: no target line, so today's behaviour holds.
    instruction = build_instruction(get_tool(tool).config, None, None)
    assert "Target medium:" not in instruction


def test_target_line_precedes_the_style_vocabulary() -> None:
    instruction = build_instruction(get_tool("creative-director").config, "cinematic", "video")
    assert instruction.index("Target medium: video") < instruction.index("Apply this cinematic")
    assert instruction.endswith("User prompt: ")


@pytest.mark.parametrize(
    "phrase",
    [
        "Camera contract (required in EVERY panel)",
        "Framing:",
        "Camera position and angle:",
        "Lens:",
        "Camera movement (video target only):",
        '"locked off"',
        "NEVER leave the movement unstated",
        "Duration (video target only):",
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
    assert "Only the lens, framing, camera angle, camera position, and camera movement" in template
    assert "Only the lens, camera position, and camera movement change" not in template


def test_storyboard_movement_and_duration_are_video_only() -> None:
    template = _template("storyboard")
    assert "Camera movement (video target only)" in template
    assert "Duration (video target only)" in template
    assert "image target" in template


@pytest.mark.parametrize("category", ["image", "video"])
def test_a_tool_without_camera_rules_gets_only_the_bare_target_label(category: str) -> None:
    config = ToolConfig(system_template="Translate the prompt; change nothing else.")
    instruction = build_instruction(config, None, category)  # type: ignore[arg-type]
    assert instruction == (
        f"Translate the prompt; change nothing else.\n\nTarget medium: {category}.\n\nUser prompt: "
    )
