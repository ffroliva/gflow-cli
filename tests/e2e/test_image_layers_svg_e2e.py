"""Live E2E verification for Nano Banana 3 ``gflow image layers`` and ``gflow image svg``.

Opt-in: ``-m e2e`` / ``-m e2e_image`` with ``GFLOW_CLI_E2E_PROFILE`` set to a logged-in
paid-plan profile on ``flow.google.com``. Spends 0 Veo credits.
"""

from __future__ import annotations

import json
import os
import struct
import subprocess
import sys
import zlib
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from gflow_cli.config import get_settings
from tests.e2e.conftest import skip_if_model_access_denied, skip_if_run_refused_model

if TYPE_CHECKING:
    from tests.e2e.conftest import RedactedEnv

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_image]


def _make_subject_png(path: Path) -> None:
    width, height = 640, 480
    rows = bytearray()
    for y in range(height):
        rows.append(0)
        for x in range(width):
            # Layered synthetic poster: sky gradient, sun disc, green hill, red building + roof.
            if (x - 500) ** 2 + (y - 100) ** 2 <= 45**2:
                rows.extend((255, 210, 40, 255))
            elif 120 <= x <= 280 and 240 <= y <= 380:
                rows.extend((210, 55, 45, 255))
            elif y >= 340:
                rows.extend((45, 130, 60, 255))
            else:
                blue = max(140, 245 - y // 3)
                rows.extend((90, 160, blue, 255))

    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + kind + data + struct.pack("!I", crc)

    ihdr = struct.pack("!IIBBBBB", width, height, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(rows))
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")
    )


# Measured on an account without a paid Google AI plan: Flow refuses b7qELb with gRPC 7.
_LAYER_TOOLS = "the layer tools (no paid plan, or daily allowance spent)"


def _run_cli(args: list[str], env: RedactedEnv) -> dict[str, object]:
    proc = subprocess.run(
        [sys.executable, "-m", "gflow_cli", *args],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
    )
    skip_if_run_refused_model(proc, _LAYER_TOOLS)
    assert proc.returncode == 0, (
        f"exit={proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}"
    )
    return json.loads(proc.stdout)


def test_e2e_image_layers_and_svg_spend_zero_veo_credits(
    e2e_env: RedactedEnv, tmp_path: Path
) -> None:
    src = tmp_path / "subject.png"
    _make_subject_png(src)

    project_args: list[str] = []
    if proj := os.environ.get("GFLOW_CLI_E2E_PROJECT", "").strip():
        project_args = ["--project", proj]

    layers_dir = tmp_path / "layers_out"
    layers_payload = _run_cli(
        [
            "image",
            "layers",
            str(src),
            *project_args,
            "--out-dir",
            str(layers_dir),
            "--json",
        ],
        e2e_env,
    )
    assert layers_payload["status"] == "ok"
    layers = layers_payload["layers"]
    assert isinstance(layers, list) and len(layers) >= 2
    for layer in layers:
        assert Path(layer["path"]).is_file()

    svg_dir = tmp_path / "svg_out"
    svg_payload = _run_cli(
        [
            "image",
            "svg",
            "Separate the red central rectangle from the background",
            "--image",
            str(src),
            "--embed",
            *project_args,
            "--out-dir",
            str(svg_dir),
            "--json",
        ],
        e2e_env,
    )
    assert svg_payload["status"] == "ok"
    svg_path = Path(str(svg_payload["svg_path"]))
    assert svg_path.is_file()
    svg_text = svg_path.read_text(encoding="utf-8")
    assert "<svg" in svg_text.lower()
    assert "data:image/" in svg_text


async def test_e2e_mcp_layer_tools_spend_zero_veo_credits(
    e2e_profile_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The MCP twins run the same layer and SVG calls end to end."""
    from gflow_cli.mcp import image_layer_tools

    profile = os.environ.get("GFLOW_CLI_E2E_PROFILE", "").strip()
    if not profile:
        pytest.skip("GFLOW_CLI_E2E_PROFILE must name a logged-in profile")
    out_root = tmp_path / "out"
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(out_root))  # never the user's real folder
    get_settings.cache_clear()
    src = tmp_path / "subject.png"
    _make_subject_png(src)
    project = os.environ.get("GFLOW_CLI_E2E_PROJECT", "").strip() or None

    layers: dict[str, Any] = await image_layer_tools.gflow_decompose_image_layers(
        source=str(src), project=project, profile=profile
    )
    if layers.get("status") != "ok":
        skip_if_model_access_denied(str(layers), _LAYER_TOOLS)
    assert layers.get("status") == "ok", layers
    assert len(layers["layers"]) >= 2, layers
    assert all(Path(layer["path"]).is_file() for layer in layers["layers"])

    svg: dict[str, Any] = await image_layer_tools.gflow_generate_svg_layers(
        prompt="Separate the red central rectangle from the background",
        image=str(src),
        embed=True,
        project=project,
        profile=profile,
    )
    if svg.get("status") != "ok":
        skip_if_model_access_denied(str(svg), _LAYER_TOOLS)
    assert svg.get("status") == "ok", svg
    svg_path = Path(str(svg["svg_path"]))
    assert svg_path.is_file() and svg_path.is_relative_to(out_root.resolve())
    assert "data:image/" in svg_path.read_text(encoding="utf-8")
