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
from typing import TYPE_CHECKING

import pytest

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


def _run_cli(args: list[str], env: RedactedEnv) -> dict[str, object]:
    proc = subprocess.run(
        [sys.executable, "-m", "gflow_cli", *args],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
    )
    if proc.returncode in (22, 36):
        pytest.skip(f"Account/host does not expose paid flow.google.com layer tools: {proc.stdout}")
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
