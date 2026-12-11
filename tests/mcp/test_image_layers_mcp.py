"""MCP tests for `gflow_decompose_image_layers` and `gflow_generate_svg_layers`."""

from __future__ import annotations

import struct
import zlib
from pathlib import Path
from typing import Any

import pytest

from gflow_cli import config
from gflow_cli.api.image_layers import (
    DecomposedLayer,
    DecomposeLayersResult,
    LayeredSvgResult,
    SvgLayerAsset,
)
from gflow_cli.mcp import server as mcp_server_module
from gflow_cli.mcp.image_layer_tools import (
    gflow_decompose_image_layers,
    gflow_generate_svg_layers,
)


def _png_bytes(width: int = 8, height: int = 8) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + kind + data + struct.pack("!I", crc)

    ihdr = struct.pack("!IIBBBBB", width, height, 8, 6, 0, 0, 0)
    idat = zlib.compress((b"\x00" + b"\xff\x00\x00\xff" * width) * height)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def _create_profile(home: Path, name: str = "default") -> None:
    profile = home / f"profile_{name}"
    profile.mkdir(parents=True, exist_ok=True)


@pytest.mark.asyncio
async def test_mcp_layer_tools_reject_out_dir_escape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    out_dir = tmp_path / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    _create_profile(home)
    monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(out_dir))
    config.reset_settings()

    img = out_dir / "src.png"
    img.write_bytes(_png_bytes())

    bad_layers = await gflow_decompose_image_layers(source=str(img), out_dir="../../outside")
    assert bad_layers["status"] == "error"
    assert bad_layers["error"]["title"] == "Invalid out_dir"

    bad_svg = await gflow_generate_svg_layers(prompt="Poster", out_dir="/tmp/outside")
    assert bad_svg["status"] == "error"
    assert bad_svg["error"]["title"] == "Invalid out_dir"

    too_many = await gflow_generate_svg_layers(
        prompt="Poster",
        image=str(img),
        reference_images=[str(img)] * 14,
    )
    assert too_many["status"] == "error"
    assert too_many["error"]["title"] == "Too Many Input Images"


@pytest.mark.asyncio
async def test_mcp_layer_tools_happy_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    out_dir = tmp_path / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    _create_profile(home)
    monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(out_dir))
    config.reset_settings()

    img = out_dir / "src.png"
    img.write_bytes(_png_bytes())
    proj_id = "11111111-1111-1111-1111-111111111111"

    recorded_inputs: dict[str, Any] = {}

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
            recorded_inputs["layers_source"] = source
            out_dir.mkdir(parents=True, exist_ok=True)
            dest = out_dir / "layer_00_background.jpg"
            dest.write_bytes(b"bg")
            return DecomposeLayersResult(
                source_media_id="src-uuid",
                project_id=project_id,
                workflow_id="wf-l",
                collection_id="col-l",
                layers=(
                    DecomposedLayer(
                        index=0,
                        media_id="l0",
                        workflow_id="w0",
                        mime_type="image/jpeg",
                        dimensions=(8, 8),
                        path=dest,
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
            recorded_inputs["svg_base_image"] = base_image
            recorded_inputs["svg_references"] = references
            out_dir.mkdir(parents=True, exist_ok=True)
            svg_path = out_dir / "svg_layered.svg"
            svg_path.write_text("<svg/>", encoding="utf-8")
            return LayeredSvgResult(
                project_id=project_id,
                media_id="svg-1",
                workflow_id="wf-s",
                collection_id="col-s",
                svg_code="<svg/>",
                svg_path=svg_path,
                embedded=embed,
                preview_url=None,
                layers=(
                    SvgLayerAsset(
                        filename="layer_0.png",
                        mime_type="image/png",
                        image_url="https://flow-content.google/layer_0.png",
                        media_id="m0",
                        path=None,
                    ),
                ),
            )

    monkeypatch.setattr("gflow_cli.mcp.image_layer_tools.FlowApiClient", _FakeClient)

    res1 = await gflow_decompose_image_layers(source=str(img), project=proj_id, out_dir="my_layers")
    assert res1["status"] == "ok"
    assert res1["layers"][0]["media_id"] == "l0"
    assert isinstance(recorded_inputs["layers_source"], Path)

    res2 = await gflow_generate_svg_layers(
        prompt="Layered SVG",
        image=str(img),
        reference_images=["22222222-2222-2222-2222-222222222222"],
        embed=True,
        project=proj_id,
        out_dir="my_svg",
    )
    assert res2["status"] == "ok"
    assert res2["embedded"] is True
    assert res2["svg_path"].endswith("svg_layered.svg")
    assert isinstance(recorded_inputs["svg_base_image"], Path)
    assert recorded_inputs["svg_references"] == ("22222222-2222-2222-2222-222222222222",)


@pytest.mark.asyncio
async def test_mcp_layer_tools_reject_wrong_profile_pinned_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import click

    home = tmp_path / "home"
    out_dir = tmp_path / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    _create_profile(home)
    monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(out_dir))
    config.reset_settings()

    img = out_dir / "src.png"
    img.write_bytes(_png_bytes())

    def _raise_usage(*_a: Any, **_kw: Any) -> str:
        raise click.UsageError("GFLOW_CLI_PROJECT belongs to another profile")

    monkeypatch.setattr("gflow_cli._cli_helpers.default_project", _raise_usage)

    err1 = await gflow_decompose_image_layers(source=str(img), out_dir="ok1")
    assert err1["status"] == "error"
    assert err1["error"]["title"] == "Default Project Belongs To Another Profile"
    assert err1["error"]["charged"] == "no"

    err2 = await gflow_generate_svg_layers(prompt="Poster", out_dir="ok2")
    assert err2["status"] == "error"
    assert err2["error"]["title"] == "Default Project Belongs To Another Profile"
    assert err2["error"]["charged"] == "no"


def test_no_spend_removes_layer_and_svg_tools() -> None:
    assert "gflow_decompose_image_layers" in mcp_server_module._SPEND_TOOLS
    assert "gflow_generate_svg_layers" in mcp_server_module._SPEND_TOOLS


@pytest.mark.asyncio
async def test_mcp_layer_tools_rate_limit_and_project_title_warnings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.api.dto import ProjectInfo
    from gflow_cli.mcp import tools as mcp_tools

    home = tmp_path / "home"
    out_dir = tmp_path / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    _create_profile(home)
    monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(out_dir))
    config.reset_settings()

    img = out_dir / "src.png"
    img.write_bytes(_png_bytes())

    class _CreatedProjectClient:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _CreatedProjectClient:
            return self

        async def __aexit__(self, *_args: Any) -> None:
            return None

        async def create_project(self, *, title: str) -> ProjectInfo:
            del title
            return ProjectInfo(
                project_id="11111111-1111-1111-1111-111111111111",
                title="Different Name",
                title_unconfirmed=True,
            )

        async def decompose_image_layers(
            self, source: Path | str, *, project_id: str, prompt: str | None, out_dir: Path
        ) -> DecomposeLayersResult:
            out_dir.mkdir(parents=True, exist_ok=True)
            p = out_dir / "l0.jpg"
            p.write_bytes(b"bg")
            return DecomposeLayersResult(
                source_media_id="src-1",
                project_id=project_id,
                workflow_id="wf-1",
                collection_id=None,
                layers=(
                    DecomposedLayer(
                        index=0,
                        media_id="l0",
                        workflow_id="w0",
                        mime_type="image/jpeg",
                        dimensions=(8, 8),
                        path=p,
                    ),
                ),
            )

    monkeypatch.setattr("gflow_cli.mcp.image_layer_tools.FlowApiClient", _CreatedProjectClient)
    warn_res = await gflow_decompose_image_layers(source=str(img), out_dir="warn_layers")
    assert warn_res["status"] == "ok"
    assert warn_res["warnings"]
    assert warn_res["warnings"][0]["type"] == "project_title_unconfirmed"

    async def _blocked() -> bool:
        return False

    monkeypatch.setattr(mcp_tools._rate_limiter, "acquire", _blocked)  # pyright: ignore[reportPrivateUsage]
    limited = await gflow_generate_svg_layers(prompt="Poster", out_dir="rate_limited")
    assert limited["status"] == "rate_limited"


@pytest.mark.asyncio
async def test_mcp_layer_tools_refuse_bad_input_before_any_flow_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    out_dir = tmp_path / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    _create_profile(home)
    monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(out_dir))
    config.reset_settings()
    missing = str(out_dir / "missing.png")

    cases: list[tuple[dict[str, Any], str]] = [
        (await gflow_decompose_image_layers(source=missing), "Invalid Source Image"),
        (await gflow_generate_svg_layers(prompt="  "), "Invalid Prompt"),
        (await gflow_generate_svg_layers(prompt="p", image=missing), "Invalid Base Image"),
        (
            await gflow_generate_svg_layers(prompt="p", reference_images=[missing]),
            "Invalid Reference Image",
        ),
        (
            await gflow_generate_svg_layers(prompt="p", aspect="21:9"),  # type: ignore[arg-type]
            "Invalid Aspect Ratio",
        ),
    ]
    for envelope, title in cases:
        assert envelope["status"] == "error", envelope
        assert envelope["error"]["title"] == title, envelope

    for envelope in (
        await gflow_decompose_image_layers(source=missing, browser_visibility="sideways"),  # type: ignore[arg-type]
        await gflow_generate_svg_layers(prompt="p", browser_visibility="sideways"),  # type: ignore[arg-type]
        await gflow_decompose_image_layers(source=missing, project="not a project id!"),
        await gflow_generate_svg_layers(prompt="p", project="not a project id!"),
    ):
        assert envelope["status"] == "error", envelope
