"""Tests for Flow's image ``--resolution`` (Nano Banana 3's ``1k``/``2k`` radio, #1985)."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from click.testing import CliRunner
from playwright.async_api import Page

from gflow_cli.api.image import (
    Aspect,
    GenerateImageRequest,
    ImageResolution,
    Model,
)
from gflow_cli.api.transports import agent_only_composer as aoc
from gflow_cli.api.transports._mc_settings_pane import SettingsPaneMixin
from gflow_cli.api.transports._ui_image import _resolve_labs_ui_mode
from gflow_cli.api.transports.direct_http import direct_can_serve
from gflow_cli.errors import ConfigurationError, UiSelectorDriftError
from gflow_cli.worker.codec import build_image_request


def _group(labels: list[str], checked: int = 0, icon: bool = False) -> str:
    glyph = "<mat-icon>image</mat-icon>" if icon else ""
    items = "".join(
        f'<mat-button-toggle><button role="radio" aria-checked="{str(i == checked).lower()}">'
        f'{glyph}<span class="toggle-text">{label}</span></button></mat-button-toggle>'
        for i, label in enumerate(labels)
    )
    return f'<mat-button-toggle-group role="radiogroup">{items}</mat-button-toggle-group>'


def _pane_html(*groups: str) -> str:
    return (
        '<!doctype html><html><body><div class="cdk-overlay-pane"><flow-prompt-box-settings>'
        + "".join(groups)
        + "</flow-prompt-box-settings></div><script>"
        "document.querySelectorAll('mat-button-toggle-group').forEach(g => {"
        " const b = [...g.querySelectorAll('button[role=radio]')];"
        " b.forEach(x => x.addEventListener('click', () => {"
        "  window.__clicks = (window.__clicks || 0) + 1;"
        "  if (!g.hasAttribute('data-dead')) b.forEach(o => o.setAttribute("
        "'aria-checked', String(o === x)));"
        " }));});</script></body></html>"
    )


_THINKING = _group(["Düşük", "Orta", "Yüksek"], checked=1)
_COUNT = _group(["x1", "x2", "x3", "x4"])


async def _bind(page: Page, html: str, resolution: ImageResolution) -> Any:
    await page.set_content(html)
    pane = page.locator(".cdk-overlay-pane").first
    await SettingsPaneMixin()._select_image_resolution(page, pane, resolution)  # pyright: ignore[reportPrivateUsage]
    return pane


def test_resolution_enum_parses_case_insensitively() -> None:
    assert ImageResolution.from_cli(None) is None
    assert ImageResolution.from_cli(" 2K ") is ImageResolution.TWO_K
    assert ImageResolution.from_cli("1k") is ImageResolution.ONE_K
    with pytest.raises(ValueError, match="Unknown image resolution"):
        ImageResolution.from_cli("4k")


def test_request_refuses_resolution_for_models_without_the_control() -> None:
    ok = GenerateImageRequest(
        prompt="a lantern", model=Model.BELUGA_THINKING_MED, resolution=ImageResolution.ONE_K
    )
    assert ok.resolution is ImageResolution.ONE_K
    for model in (Model.NARWHAL, Model.HARBOR_SEAL, Model.GEM_PIX_2):
        with pytest.raises(ValueError, match="Nano Banana 3"):
            GenerateImageRequest(prompt="x", model=model, resolution=ImageResolution.TWO_K)


def test_direct_http_declines_an_explicit_resolution() -> None:
    base = GenerateImageRequest(
        prompt="a lantern", aspect=Aspect.PORTRAIT, model=Model.BELUGA_THINKING_MED
    )
    assert direct_can_serve(base) is True
    explicit = GenerateImageRequest(
        prompt="a lantern",
        aspect=Aspect.PORTRAIT,
        model=Model.BELUGA_THINKING_MED,
        resolution=ImageResolution.TWO_K,
    )
    assert direct_can_serve(explicit) is False


def test_labs_arm_and_agent_only_composer_refuse_a_resolution() -> None:
    req = GenerateImageRequest(
        prompt="a lantern", model=Model.BELUGA_THINKING_MED, resolution=ImageResolution.ONE_K
    )
    with pytest.raises(ConfigurationError, match="--resolution") as exc:
        _resolve_labs_ui_mode(req)
    assert exc.value.charged == "no"
    assert aoc.unported_image(req) == "an explicit image resolution"


def test_worker_codec_decodes_resolution() -> None:
    req = build_image_request(
        {"prompt": "a lantern", "model": "nano3", "aspect": "16:9", "resolution": "1K"}
    )
    assert req.resolution is ImageResolution.ONE_K
    assert build_image_request({"prompt": "a lantern", "model": "nano3"}).resolution is None


@pytest.mark.asyncio
async def test_selects_1k_and_2k_and_reads_the_state_back(page: Page) -> None:
    html = _pane_html(_group(["1k", "2k"], checked=1), _THINKING, _COUNT)
    pane = await _bind(page, html, ImageResolution.ONE_K)
    radios = pane.locator('[role="radiogroup"]').nth(0).locator('[role="radio"]')
    assert await radios.nth(0).get_attribute("aria-checked") == "true"
    assert await page.evaluate("() => window.__clicks") == 1
    await SettingsPaneMixin()._select_image_resolution(page, pane, ImageResolution.TWO_K)  # pyright: ignore[reportPrivateUsage]
    assert await radios.nth(1).get_attribute("aria-checked") == "true"


@pytest.mark.asyncio
async def test_already_checked_resolution_is_not_clicked(page: Page) -> None:
    await _bind(page, _pane_html(_group(["1K", "2K"], checked=1)), ImageResolution.TWO_K)
    assert not await page.evaluate("() => window.__clicks || 0")


@pytest.mark.asyncio
async def test_thinking_and_count_groups_are_never_taken_for_the_resolution(page: Page) -> None:
    html = _pane_html(_THINKING, _COUNT, _group(["1k", "2k"], checked=1))
    pane = await _bind(page, html, ImageResolution.ONE_K)
    groups = pane.locator('[role="radiogroup"]')
    assert await groups.nth(2).locator('[role="radio"]').nth(0).get_attribute("aria-checked") == (
        "true"
    )
    assert await groups.nth(0).locator('[role="radio"]').nth(1).get_attribute("aria-checked") == (
        "true"
    )
    assert await groups.nth(1).locator('[role="radio"]').nth(0).get_attribute("aria-checked") == (
        "true"
    )


@pytest.mark.asyncio
async def test_pane_without_the_group_fails_before_any_click(page: Page) -> None:
    await page.set_content(_pane_html(_THINKING, _COUNT))
    pane = page.locator(".cdk-overlay-pane").first
    with pytest.raises(ConfigurationError, match="no image resolution control") as exc:
        await SettingsPaneMixin()._select_image_resolution(page, pane, ImageResolution.ONE_K)  # pyright: ignore[reportPrivateUsage]
    assert exc.value.charged == "no"
    assert not await page.evaluate("() => window.__clicks || 0")


@pytest.mark.asyncio
async def test_group_with_other_tokens_names_what_the_pane_offers(page: Page) -> None:
    await page.set_content(_pane_html(_group(["2k", "4k"])))
    pane = page.locator(".cdk-overlay-pane").first
    with pytest.raises(ConfigurationError, match="2k, 4k") as exc:
        await SettingsPaneMixin()._select_image_resolution(page, pane, ImageResolution.ONE_K)  # pyright: ignore[reportPrivateUsage]
    assert exc.value.charged == "no"
    assert not await page.evaluate("() => window.__clicks || 0")


@pytest.mark.asyncio
async def test_icon_groups_and_duplicates_are_not_a_unique_anchor(page: Page) -> None:
    await page.set_content(_pane_html(_group(["1k", "2k"], icon=True)))
    pane = page.locator(".cdk-overlay-pane").first
    with pytest.raises(ConfigurationError, match="no image resolution control"):
        await SettingsPaneMixin()._select_image_resolution(page, pane, ImageResolution.ONE_K)  # pyright: ignore[reportPrivateUsage]
    await page.set_content(_pane_html(_group(["1k", "2k"]), _group(["1k", "2k"])))
    pane = page.locator(".cdk-overlay-pane").first
    with pytest.raises(UiSelectorDriftError, match="ambiguous"):
        await SettingsPaneMixin()._select_image_resolution(page, pane, ImageResolution.ONE_K)  # pyright: ignore[reportPrivateUsage]


@pytest.mark.asyncio
async def test_a_click_that_does_not_register_is_exit_23(
    page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.api.transports import _mc_settings_pane as pane_mod

    monkeypatch.setattr(pane_mod, "RESOLUTION_READBACK_S", 0.3)
    html = _pane_html(_group(["1k", "2k"], checked=1)).replace(
        '<mat-button-toggle-group role="radiogroup">',
        '<mat-button-toggle-group role="radiogroup" data-dead>',
    )
    with pytest.raises(UiSelectorDriftError, match="did not become aria-checked"):
        await _bind(page, html, ImageResolution.ONE_K)


@pytest.mark.asyncio
async def test_apply_image_settings_binds_resolution_after_the_model() -> None:
    order: list[str] = []
    mixin = SettingsPaneMixin()
    req = GenerateImageRequest(
        prompt="x", model=Model.BELUGA_THINKING_MED, resolution=ImageResolution.ONE_K
    )

    def recorder(name: str) -> AsyncMock:
        async def rec(*_a: Any, **_k: Any) -> None:
            order.append(name)

        return AsyncMock(side_effect=rec)

    with (
        patch.object(mixin, "_open_pane", AsyncMock(return_value=object())),
        patch.object(mixin, "_close_pane", AsyncMock()),
        patch.object(mixin, "_select", recorder("select")),
        patch.object(mixin, "_select_image_model", recorder("model")),
        patch.object(mixin, "_select_image_resolution", recorder("resolution")),
        patch.object(mixin, "_select_image_aspect", recorder("aspect")),
    ):
        await mixin.apply_image_settings(object(), req)  # type: ignore[arg-type]
    assert order.index("model") < order.index("resolution") < order.index("aspect")


def test_cli_help_lists_resolution_and_rejects_bad_use() -> None:
    from gflow_cli.cli import main

    runner = CliRunner()
    for cmd in ("t2i", "i2i", "generate"):
        assert "--resolution" in runner.invoke(main, ["image", cmd, "--help"]).output
    bad = runner.invoke(main, ["image", "t2i", "a", "--resolution", "4k"])
    assert bad.exit_code == 2
    wrong_model = runner.invoke(
        main, ["image", "t2i", "a", "--model", "nano2", "--resolution", "1k"]
    )
    assert wrong_model.exit_code == 2
    assert "Nano Banana 3" in wrong_model.output
    multi = runner.invoke(
        main, ["image", "t2i", "a", "b", "--model", "nano3", "--resolution", "2K"]
    )
    assert multi.exit_code == 2
    assert "--resolution is single-prompt only" in multi.output


def test_cli_i2i_refuses_a_resolution_with_another_model(tmp_path: Any) -> None:
    from gflow_cli.cli import main

    ref = tmp_path / "r.png"
    ref.write_bytes(b"\x89PNG\r\n\x1a\n")
    res = CliRunner().invoke(
        main, ["image", "i2i", "a", "--ref", str(ref), "--model", "nano2", "--resolution", "2k"]
    )
    assert res.exit_code == 2
    assert "Nano Banana 3" in res.output


@pytest.mark.asyncio
async def test_mcp_generate_image_validates_and_queues_resolution() -> None:
    from gflow_cli.mcp import tools as mcp_tools
    from gflow_cli.mcp.server import server as mcp_server

    schema = mcp_server._tool_manager._tools["gflow_generate_image"].parameters  # noqa: SLF001
    assert "resolution" in schema["properties"]

    bad = await mcp_tools.gflow_generate_image(prompt="x", model="nano3", resolution="4k")
    assert bad["status"] == "error"
    assert bad["error"]["title"] == "Invalid resolution"
    wrong = await mcp_tools.gflow_generate_image(prompt="x", model="nano2", resolution="1k")
    assert wrong["status"] == "error"
    assert "Nano Banana 3" in json.dumps(wrong)

    captured: dict[str, object] = {}

    async def fake_run(
        *, profile: str, task_type: str, payload: dict[str, object], wait: bool
    ) -> dict[str, object]:
        captured["payload"] = dict(payload)
        return {"status": "completed", "files": []}

    with (
        patch.object(mcp_tools._rate_limiter, "acquire", AsyncMock(return_value=True)),
        patch.object(mcp_tools, "_resolve_and_validate_profile", return_value="default"),
        patch.object(mcp_tools, "default_project", return_value=None),
        patch.object(mcp_tools, "_run_generation_task", side_effect=fake_run),
    ):
        ok = await mcp_tools.gflow_generate_image(prompt="x", model="nano3", resolution="2K")
        await mcp_tools.gflow_generate_image(prompt="x", model="nano3")
    assert ok["status"] == "completed"
    assert captured["payload"] == {  # the omitted call carries no key at all
        k: v
        for k, v in captured["payload"].items()
        if k != "resolution"  # type: ignore[union-attr]
    }
    assert (
        build_image_request(
            {"prompt": "x", "model": "nano3", "aspect": "1:1", "resolution": "2k"}
        ).resolution
        is ImageResolution.TWO_K
    )


def test_mcp_option_validator_leaves_an_unknown_model_to_its_own_error() -> None:
    from gflow_cli.mcp.generation_params import validate_image_options

    opts, err = validate_image_options(None, None, "1K", "not-a-model")
    assert err is None
    assert opts == {"resolution": "1k"}
    assert validate_image_options(None, None, None, "nano2") == ({}, None)
