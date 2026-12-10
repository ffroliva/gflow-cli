"""CLI tests for `gflow image layers` and `gflow image svg`."""

from __future__ import annotations

import json
import struct
import zlib
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from gflow_cli.api.image_layers import (
    DecomposedLayer,
    DecomposeLayersResult,
    LayeredSvgResult,
    SvgLayerAsset,
)
from gflow_cli.cli import main


def _png_bytes(width: int = 8, height: int = 8) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + kind + data + struct.pack("!I", crc)

    ihdr = struct.pack("!IIBBBBB", width, height, 8, 6, 0, 0, 0)
    idat = zlib.compress((b"\x00" + b"\xff\x00\x00\xff" * width) * height)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def test_cli_layers_rejects_missing_source(tmp_path: Path) -> None:
    runner = CliRunner()
    missing = tmp_path / "missing.png"
    res = runner.invoke(main, ["image", "layers", str(missing)])
    assert res.exit_code == 2


def test_cli_svg_rejects_empty_prompt_bad_aspect_and_too_many_refs(tmp_path: Path) -> None:
    runner = CliRunner()
    res_empty = runner.invoke(main, ["image", "svg", "   "])
    assert res_empty.exit_code == 2

    res_aspect = runner.invoke(main, ["image", "svg", "poster", "--aspect", "21:9"])
    assert res_aspect.exit_code == 2

    img = tmp_path / "src.png"
    img.write_bytes(_png_bytes())
    args = ["image", "svg", "poster", "--image", str(img)]
    for _ in range(14):
        args.extend(["--ref", str(img)])
    res_refs = runner.invoke(main, args)
    assert res_refs.exit_code == 2
    assert "at most 14" in res_refs.output


def test_cli_layers_and_svg_json_happy_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    (home / "profile_default").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
    src = tmp_path / "eye.png"
    src.write_bytes(_png_bytes(16, 12))
    out_layers = tmp_path / "out_layers"
    out_svg = tmp_path / "out_svg"

    layer_file = out_layers / "layer_00_background.jpg"
    svg_file = out_svg / "svg-mid_layered.svg"

    class _FakeClient:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *_args: Any) -> None:
            return None

        async def decompose_image_layers(
            self,
            source: Path | str,
            *,
            project_id: str,
            prompt: str | None = None,
            out_dir: Path,
        ) -> DecomposeLayersResult:
            out_dir.mkdir(parents=True, exist_ok=True)
            layer_file.write_bytes(b"bg")
            return DecomposeLayersResult(
                source_media_id="src-uuid",
                project_id=project_id,
                workflow_id="wf-l",
                collection_id="col-l",
                layers=(
                    DecomposedLayer(
                        index=0,
                        media_id="l0-uuid",
                        workflow_id="w0",
                        mime_type="image/jpeg",
                        dimensions=(16, 12),
                        path=layer_file,
                    ),
                ),
            )

        async def generate_svg_layers(
            self,
            prompt: str,
            *,
            project_id: str,
            aspect: Any = None,
            base_image: Path | str | None = None,
            references: tuple[Path | str, ...] = (),
            out_dir: Path,
            embed: bool = False,
        ) -> LayeredSvgResult:
            out_dir.mkdir(parents=True, exist_ok=True)
            svg_file.write_text("<svg/>", encoding="utf-8")
            return LayeredSvgResult(
                project_id=project_id,
                media_id="svg-mid",
                workflow_id="wf-s",
                collection_id="col-s",
                svg_code="<svg/>",
                svg_path=svg_file,
                embedded=embed,
                preview_url=None,
                layers=(
                    SvgLayerAsset(
                        filename="layer_0.png",
                        mime_type="image/png",
                        image_url="https://flow-content.google/layer_0.png",
                        media_id="asset-0",
                        path=None,
                    ),
                ),
            )

    monkeypatch.setattr("gflow_cli.cli_image_layers.FlowApiClient", _FakeClient)
    runner = CliRunner()
    proj_id = "11111111-1111-1111-1111-111111111111"

    res1 = runner.invoke(
        main,
        ["image", "layers", str(src), "--project", proj_id, "--out-dir", str(out_layers), "--json"],
    )
    assert res1.exit_code == 0, res1.output
    data1 = json.loads(res1.output)
    assert data1["status"] == "ok"
    assert data1["project_id"] == proj_id
    assert data1["layers"][0]["media_id"] == "l0-uuid"

    res2 = runner.invoke(
        main,
        [
            "image",
            "svg",
            "Split eye",
            "--image",
            str(src),
            "--embed",
            "--project",
            proj_id,
            "--out-dir",
            str(out_svg),
            "--json",
        ],
    )
    assert res2.exit_code == 0, res2.output
    data2 = json.loads(res2.output)
    assert data2["status"] == "ok"
    assert data2["embedded"] is True
    assert data2["svg_path"] == str(svg_file)

    # Plain output: a layer table and an SVG summary line instead of JSON.
    res3 = runner.invoke(
        main, ["image", "layers", "22222222-3333-4444-5555-666666666666", "--project", proj_id]
    )
    assert res3.exit_code == 0, res3.output
    assert "Decomposed Image Layers" in res3.output
    assert "l0-uuid" in res3.output
    res4 = runner.invoke(main, ["image", "svg", "Split eye", "--project", proj_id])
    assert res4.exit_code == 0, res4.output
    assert "Layered SVG" in res4.output


def test_cli_layers_rejects_a_file_that_is_not_an_image(tmp_path: Path) -> None:
    not_image = tmp_path / "notes.png"
    not_image.write_bytes(b"plain text, not an image")
    res = CliRunner().invoke(main, ["image", "layers", str(not_image)])
    assert res.exit_code == 2
