"""Tests for Flow's image ``--resolution`` (Nano Banana 3's ``1k``/``2k`` radio, #1985)."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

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
        with pytest.raises(ValueError, match="Nano Banana 3") as exc:
            GenerateImageRequest(prompt="x", model=model, resolution=ImageResolution.TWO_K)
        # says what was observed, not that other models "have no control"
        assert "nano-pro was not inspected" in str(exc.value)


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
    assert "no resolution control" not in str(exc.value.detail)
    assert aoc.unported_image(req) == "an explicit image resolution"


@pytest.mark.parametrize("bad", [2, True, ["2k"], {"v": "2k"}])
def test_worker_codec_rejects_a_non_string_resolution_as_a_schema_error(bad: Any) -> None:
    from gflow_cli.errors import QueueSchemaError
    from gflow_cli.worker.codec import decode_payload

    with pytest.raises(QueueSchemaError):
        decode_payload(
            "t2i", {"schema_version": 1, "prompt": "x", "model": "nano3", "resolution": bad}
        )


def test_a_malformed_resolution_row_is_failed_and_the_next_row_is_claimed(tmp_path: Path) -> None:
    from gflow_cli.data.store import DataStore
    from gflow_cli.worker.queue import QueueRepository

    with DataStore.open(tmp_path / "q.db") as store:
        store.conn.execute(
            "INSERT INTO profiles(name, profile_dir, first_seen_at) "
            "VALUES ('p', '/p', '2026-12-12T00:00:00Z')"
        )
        repo = QueueRepository(store)
        base = {"schema_version": 1, "prompt": "x", "model": "nano3"}
        repo.enqueue_task("bad", "p", "t2i", {**base, "resolution": 2})
        repo.enqueue_task("good", "p", "t2i", {**base, "resolution": "1k"})
        with repo.hold_next_pending("p", "w") as first:
            assert first is None
        failed = repo.get_task("bad")
        assert failed is not None
        assert failed.status == "failed"
        with repo.hold_next_pending("p", "w") as claimed:
            assert claimed is not None
            assert claimed.task_id == "good"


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
async def test_two_radios_matching_the_token_are_ambiguous_and_never_clicked(page: Page) -> None:
    await page.set_content(_pane_html(_group(["1k", "1K"], checked=1)))
    pane = page.locator(".cdk-overlay-pane").first
    with pytest.raises(UiSelectorDriftError, match="ambiguous"):
        await SettingsPaneMixin()._select_image_resolution(page, pane, ImageResolution.ONE_K)  # pyright: ignore[reportPrivateUsage]
    assert not await page.evaluate("() => window.__clicks || 0")


@pytest.mark.asyncio
async def test_a_blocked_radio_is_a_typed_pre_submit_error_not_a_raw_timeout(
    page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.api.transports import _mc_settings_pane as pane_mod

    monkeypatch.setattr(pane_mod, "RESOLUTION_CLICK_MS", 300)
    html = _pane_html(_group(["1k", "2k"], checked=1)).replace(
        "</body>",
        '<div style="position:fixed;inset:0;z-index:9"></div></body>',
    )
    await page.set_content(html)
    pane = page.locator(".cdk-overlay-pane").first
    with pytest.raises(UiSelectorDriftError, match="image resolution option"):
        await SettingsPaneMixin()._select_image_resolution(page, pane, ImageResolution.ONE_K)  # pyright: ignore[reportPrivateUsage]


@pytest.mark.asyncio
async def test_a_radio_that_detaches_after_the_click_fails_inside_the_deadline(
    page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.api.transports import _mc_settings_pane as pane_mod

    monkeypatch.setattr(pane_mod, "RESOLUTION_READBACK_S", 0.5)
    html = (
        _pane_html(_group(["1k", "2k"], checked=1))
        .replace(
            "</body>",
            "<script>document.querySelectorAll('mat-button-toggle-group').forEach(g =>"
            " g.querySelectorAll('button').forEach(b => b.addEventListener('click', () =>"
            " setTimeout(() => g.remove(), 0))));</script></body>",
        )
        .replace(
            '<mat-button-toggle-group role="radiogroup">',
            '<mat-button-toggle-group role="radiogroup" data-dead>',
        )
    )
    await page.set_content(html)
    pane = page.locator(".cdk-overlay-pane").first
    started = time.monotonic()
    with pytest.raises(UiSelectorDriftError, match="did not become aria-checked"):
        await SettingsPaneMixin()._select_image_resolution(page, pane, ImageResolution.ONE_K)  # pyright: ignore[reportPrivateUsage]
    assert time.monotonic() - started < 5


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
@pytest.mark.parametrize("wait", [True, False])
async def test_mcp_resolution_survives_the_queue_in_both_wait_modes(
    wait: bool, tmp_path: Path
) -> None:
    """The payload the explicit call really queued decodes to the request; omission is separate."""
    from gflow_cli.data.store import DataStore
    from gflow_cli.mcp import image_tools
    from gflow_cli.mcp import tools as mcp_tools
    from gflow_cli.worker import codec

    settings = SimpleNamespace(
        resolved_db_path=lambda: tmp_path / "q.db",
        profile_subdir=lambda name: tmp_path / name,
    )

    async def call(**kw: Any) -> dict[str, Any]:
        with (
            patch.object(mcp_tools._rate_limiter, "acquire", AsyncMock(return_value=True)),
            patch.object(mcp_tools, "_resolve_and_validate_profile", return_value="default"),
            patch.object(image_tools, "default_project", return_value=None),
            patch.object(mcp_tools, "get_settings", return_value=settings),
            patch.object(mcp_tools, "_execute_claimed", AsyncMock()),
            patch.object(mcp_tools, "task_payload", return_value={"status": "completed"}),
            patch.object(mcp_tools, "detach"),
            patch.object(mcp_tools, "_run_detached", MagicMock()),
        ):
            return await image_tools.gflow_generate_image(
                prompt="x", model="nano3", wait=wait, **kw
            )

    def queued() -> list[tuple[str, dict[str, Any]]]:
        with DataStore.open(tmp_path / "q.db") as store:
            rows = store.conn.execute(
                "SELECT task_type, payload_json FROM generation_queue ORDER BY created_at"
            ).fetchall()
        return [(r["task_type"], json.loads(r["payload_json"])) for r in rows]

    await call(resolution="2K")
    await call()
    explicit, omitted = queued()
    assert explicit[1]["resolution"] == "2k"
    assert codec.decode_payload(*explicit).request.resolution is ImageResolution.TWO_K  # type: ignore[union-attr]
    assert "resolution" not in omitted[1]
    assert codec.decode_payload(*omitted).request.resolution is None  # type: ignore[union-attr]


@pytest.mark.asyncio
async def test_mcp_generate_image_rejects_a_bad_resolution_before_queueing() -> None:
    from gflow_cli.mcp import image_tools
    from gflow_cli.mcp.server import server as mcp_server

    schema = mcp_server._tool_manager._tools["gflow_generate_image"].parameters  # noqa: SLF001
    assert "resolution" in schema["properties"]
    bad = await image_tools.gflow_generate_image(prompt="x", model="nano3", resolution="4k")
    assert bad["status"] == "error"
    assert bad["error"]["title"] == "Invalid resolution"
    wrong = await image_tools.gflow_generate_image(prompt="x", model="nano2", resolution="1k")
    assert wrong["status"] == "error"
    assert "Nano Banana 3" in json.dumps(wrong)


def test_mcp_option_validator_leaves_an_unknown_model_to_its_own_error() -> None:
    from gflow_cli.mcp.generation_params import validate_image_options

    opts, err = validate_image_options(None, None, "1K", "not-a-model")
    assert err is None
    assert opts == {"resolution": "1k"}
    assert validate_image_options(None, None, None, "nano2") == ({}, None)


_REORDER_JS = (
    "() => { const g = document.querySelector('mat-button-toggle-group');"
    " g.append(g.firstElementChild); }"
)


@pytest.mark.asyncio
async def test_radios_reordered_before_the_first_read_still_select_the_requested_token(
    page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The group is read as [1k, 2k]; the DOM then flips to [2k, 1k] before any click."""
    original = SettingsPaneMixin._find_resolution_group  # pyright: ignore[reportPrivateUsage]

    async def find_then_reorder(self: SettingsPaneMixin, pane: Any) -> Any:
        found = await original(self, pane)
        await pane.page.evaluate(_REORDER_JS)
        return found

    monkeypatch.setattr(SettingsPaneMixin, "_find_resolution_group", find_then_reorder)
    await page.set_content(_pane_html(_group(["1k", "2k"], checked=1)))
    pane = page.locator(".cdk-overlay-pane").first
    await SettingsPaneMixin()._select_image_resolution(page, pane, ImageResolution.ONE_K)  # pyright: ignore[reportPrivateUsage]
    checked = await page.evaluate(
        "() => [...document.querySelectorAll('button[role=radio]')]"
        ".filter(b => b.getAttribute('aria-checked') === 'true').map(b => b.textContent)"
    )
    assert checked == ["1k"]


@pytest.mark.asyncio
async def test_radios_reordered_after_each_label_match_keep_the_token_through_click_and_readback(
    page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every lookup reads [1k, 2k] and the DOM flips right after it, before the locator acts.

    An index taken from the label read would then point at the other token's radio for the
    click and for the ``aria-checked`` read-back.
    """
    original = SettingsPaneMixin._resolution_radio  # pyright: ignore[reportPrivateUsage]

    async def lookup_then_reorder(group: Any, token: str) -> Any:
        radio = await original(group, token)
        await group.page.evaluate(_REORDER_JS)
        return radio

    monkeypatch.setattr(SettingsPaneMixin, "_resolution_radio", staticmethod(lookup_then_reorder))
    await page.set_content(_pane_html(_group(["1k", "2k"], checked=1)))
    pane = page.locator(".cdk-overlay-pane").first
    await SettingsPaneMixin()._select_image_resolution(page, pane, ImageResolution.ONE_K)  # pyright: ignore[reportPrivateUsage]
    checked = await page.evaluate(
        "() => [...document.querySelectorAll('button[role=radio]')]"
        ".filter(b => b.getAttribute('aria-checked') === 'true').map(b => b.textContent)"
    )
    assert checked == ["1k"]
    assert await page.evaluate("() => window.__clicks") == 1


@pytest.mark.asyncio
async def test_radios_reordered_by_the_click_do_not_read_as_drift(page: Page) -> None:
    html = _pane_html(_group(["1k", "2k"], checked=1)).replace(
        "</body>",
        "<script>document.querySelectorAll('button[role=radio]').forEach(b =>"
        " b.addEventListener('click', () => { const g = b.closest('mat-button-toggle-group');"
        " g.append(g.firstElementChild); }));</script></body>",
    )
    await page.set_content(html)
    pane = page.locator(".cdk-overlay-pane").first
    await SettingsPaneMixin()._select_image_resolution(page, pane, ImageResolution.ONE_K)  # pyright: ignore[reportPrivateUsage]
    assert await page.evaluate("() => window.__clicks") == 1


class _PatchrightError(Exception):
    """Stands in for ``patchright.async_api.Error``."""


# Stands in for ``patchright.async_api.TimeoutError``: a class of its own, named
# ``TimeoutError`` and derived from the engine's ``Error`` as Patchright's is, because
# ``engine_timeout_errors()`` picks the timeout classes out by name (#1928).
_PatchrightTimeoutError = type("TimeoutError", (_PatchrightError,), {})


@pytest.fixture
def fake_patchright(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys
    import types

    mod = types.ModuleType("patchright.async_api")
    mod.TimeoutError = _PatchrightTimeoutError  # type: ignore[attr-defined]
    mod.Error = _PatchrightError  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "patchright", types.ModuleType("patchright"))
    monkeypatch.setitem(sys.modules, "patchright.async_api", mod)


@pytest.mark.asyncio
async def test_a_patchright_click_timeout_is_a_typed_pre_submit_error(
    fake_patchright: None,
) -> None:
    locator = MagicMock()
    locator.click = AsyncMock(side_effect=_PatchrightTimeoutError("Timeout 300ms exceeded"))
    locator.evaluate = AsyncMock(side_effect=_PatchrightError("detached"))
    with pytest.raises(UiSelectorDriftError, match="image resolution option"):
        await SettingsPaneMixin()._click(  # pyright: ignore[reportPrivateUsage]
            MagicMock(), locator, named="image resolution option", timeout=300
        )


@pytest.mark.asyncio
async def test_a_patchright_closed_page_error_still_propagates_from_the_click(
    fake_patchright: None,
) -> None:
    locator = MagicMock()
    locator.click = AsyncMock(side_effect=_PatchrightError("Target page has been closed"))
    with pytest.raises(_PatchrightError):
        await SettingsPaneMixin()._click(  # pyright: ignore[reportPrivateUsage]
            MagicMock(), locator, named="image resolution option", timeout=300
        )


@pytest.mark.asyncio
async def test_a_patchright_readback_timeout_reads_as_not_checked(fake_patchright: None) -> None:
    radio = MagicMock()
    radio.get_attribute = AsyncMock(side_effect=_PatchrightTimeoutError("Timeout 500ms exceeded"))
    radio.count = AsyncMock(return_value=1)
    radios = MagicMock()
    radios.filter = MagicMock(return_value=radio)
    group = MagicMock()
    group.locator = MagicMock(return_value=radios)
    assert await SettingsPaneMixin()._resolution_checked(group, "1k") is False  # pyright: ignore[reportPrivateUsage]

    radio.get_attribute = AsyncMock(side_effect=_PatchrightError("Target page has been closed"))
    with pytest.raises(_PatchrightError):
        await SettingsPaneMixin()._resolution_checked(group, "1k")  # pyright: ignore[reportPrivateUsage]


def _experimental_client(name: str) -> MagicMock:
    client = MagicMock()
    client.transport = SimpleNamespace(
        name=name,
        generate_images=AsyncMock(
            return_value=[SimpleNamespace(media_name="m0", workflow_id="w0")]
        ),
    )
    client._mint_recaptcha_token = AsyncMock(return_value="tok")  # noqa: SLF001
    return client


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["evaluate_fetch", "bearer", "sapisidhash"])
async def test_experimental_transports_refuse_a_resolution_before_submit(name: str) -> None:
    """They send a body with no resolution slot and select nothing in the UI (#1985)."""
    from gflow_cli.api._flow_generation import GenerationSurface

    client = _experimental_client(name)
    req = GenerateImageRequest(
        prompt="a lantern", model=Model.BELUGA_THINKING_MED, resolution=ImageResolution.ONE_K
    )
    with pytest.raises(ConfigurationError, match="--resolution") as exc:
        await GenerationSurface._drive_images_generation(  # pyright: ignore[reportPrivateUsage]
            client, project_id="p", req=req, recaptcha_action="IMAGE_GENERATION"
        )
    assert exc.value.charged == "no"
    assert name in str(exc.value.detail)
    client._mint_recaptcha_token.assert_not_awaited()  # noqa: SLF001
    client.transport.generate_images.assert_not_awaited()


@pytest.mark.asyncio
async def test_evaluate_fetch_without_a_resolution_still_submits() -> None:
    from gflow_cli.api._flow_generation import GenerationSurface

    client = _experimental_client("evaluate_fetch")
    req = GenerateImageRequest(prompt="a lantern", model=Model.BELUGA_THINKING_MED)
    await GenerationSurface._drive_images_generation(  # pyright: ignore[reportPrivateUsage]
        client, project_id="p", req=req, recaptcha_action="IMAGE_GENERATION"
    )
    client.transport.generate_images.assert_awaited_once()


def _pane_offering(labels: list[str]) -> MagicMock:
    """A settings pane with one icon-free radiogroup whose radios read ``labels``."""
    from gflow_cli.api.transports._mc_common import RADIO, RADIOGROUP

    radios = MagicMock()
    radios.count = AsyncMock(return_value=len(labels))
    radios.all_text_contents = AsyncMock(return_value=labels)
    icons = MagicMock()
    icons.count = AsyncMock(return_value=0)
    group = MagicMock()
    group.locator = MagicMock(side_effect=lambda sel: radios if sel == RADIO else icons)
    groups = MagicMock()
    groups.count = AsyncMock(return_value=1)
    groups.nth = MagicMock(return_value=group)
    pane = MagicMock()
    pane.locator = MagicMock(side_effect=lambda sel: groups if sel == RADIOGROUP else MagicMock())
    return pane


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("labels", "requested", "hint_has", "hint_lacks"),
    [
        (["2k", "4k"], ImageResolution.ONE_K, "--resolution 2k", "4k"),
        (["4k", "8k"], ImageResolution.ONE_K, "Drop --resolution", "4k"),
    ],
)
async def test_not_offered_recommends_only_values_gflow_accepts(
    labels: list[str], requested: ImageResolution, hint_has: str, hint_lacks: str
) -> None:
    with pytest.raises(ConfigurationError) as exc:
        await SettingsPaneMixin()._select_image_resolution(  # pyright: ignore[reportPrivateUsage]
            MagicMock(), _pane_offering(labels), requested
        )
    assert ", ".join(labels) in str(exc.value.detail)
    hint = exc.value.remediation_hint or ""
    assert hint_has in hint
    assert hint_lacks not in hint
    assert exc.value.charged == "no"


def test_a_resolution_sends_an_out_of_project_reference_to_the_ui_picker_not_direct() -> None:
    """The same request goes direct-only without a resolution; with one it takes the UI, whose
    project-scoped picker refuses the reference (exit 36), as the docs state."""
    from gflow_cli.api.image import ImageRef
    from gflow_cli.api.transports.direct_http._route import direct_only

    ref = ImageRef("other-project-uuid", display_name="x", in_project=False)
    model = Model.BELUGA_THINKING_MED
    plain = GenerateImageRequest(prompt="p", model=model, refs=[ref])
    assert direct_can_serve(plain) is True
    assert direct_only(plain) is True
    sized = GenerateImageRequest(
        prompt="p", model=model, refs=[ref], resolution=ImageResolution.ONE_K
    )
    assert direct_can_serve(sized) is False
    assert direct_only(sized) is False
