"""#1375 scenario 2: when Flow's menu no longer offers a model it listed as leaving, the
pre-submit refusal stays exit 11 (charged: no) and names the retirement date and the models
Flow does offer."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from gflow_cli.api.transports import _mc_settings_pane
from gflow_cli.api.transports.migrated_composer import MigratedComposer
from gflow_cli.api.video import VideoModel
from gflow_cli.errors import ConfigurationError, legacy_exit_code_for

_OFFERED = ["Veo 3.1 - Lite", "Omni 1.2 Flash"]


def _page_with_menu(offered: list[str]) -> Any:
    items = MagicMock()
    items.first.wait_for = AsyncMock()
    items.all_text_contents = AsyncMock(return_value=offered)
    page = MagicMock()
    page.locator.return_value = items
    page.keyboard.press = AsyncMock()
    return page


async def _refusal(
    monkeypatch: pytest.MonkeyPatch,
    model: VideoModel,
    offered: list[str],
    profile_dir: Any = None,
) -> ConfigurationError:
    button = MagicMock()
    button.text_content = AsyncMock(return_value="arrow_drop_downVeo 3.1 - Lite")
    button.click = AsyncMock()
    monkeypatch.setattr(_mc_settings_pane, "_visible_model_picker", AsyncMock(return_value=button))
    with pytest.raises(ConfigurationError) as ei:
        await MigratedComposer(profile_dir)._select_model(  # noqa: SLF001
            _page_with_menu(offered), MagicMock(), model
        )
    return ei.value


@pytest.mark.asyncio
async def test_a_retired_model_missing_from_the_menu_names_the_date_and_the_offer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    err = await _refusal(monkeypatch, VideoModel.VEO_3_1_FAST, _OFFERED)

    assert legacy_exit_code_for(err) == 11
    assert err.charged == "no"
    assert "2026-12-07" in err.detail
    for name in _OFFERED:
        assert name in err.detail


@pytest.mark.asyncio
async def test_a_model_flow_is_not_retiring_keeps_the_plain_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    err = await _refusal(monkeypatch, VideoModel.OMNI_1_2_FLASH, ["Veo 3.1 - Lite"])

    assert legacy_exit_code_for(err) == 11
    assert "leaving" not in err.detail
    assert "Veo 3.1 - Lite" in err.detail


@pytest.mark.asyncio
async def test_the_refusal_reads_the_date_from_the_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import date

    from gflow_cli.api.model_catalog import FamilySnapshot

    pdir = _profile_snapshot("denon", FamilySnapshot("veo_3_1_fast", date(2026, 12, 19)))

    err = await _refusal(monkeypatch, VideoModel.VEO_3_1_FAST, _OFFERED, pdir)

    assert "2026-12-19" in err.detail
    assert "2026-12-07" not in err.detail


@pytest.mark.asyncio
async def test_the_refusal_names_no_date_when_the_snapshot_says_withdrawn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gflow_cli.api.model_catalog import FamilySnapshot

    pdir = _profile_snapshot("denon", FamilySnapshot("veo_3_1_quality", None))

    err = await _refusal(monkeypatch, VideoModel.VEO_3_1_QUALITY, _OFFERED, pdir)

    assert "leaving" not in err.detail
    assert "2026-12-07" not in err.detail


# #1767: the date comes from the profile the run uses, not the default profile.


def _profile_snapshot(name: str, *families: Any) -> Any:
    from datetime import UTC, datetime

    from gflow_cli.api.model_catalog import CatalogSnapshot
    from gflow_cli.config import get_settings
    from gflow_cli.services import model_catalog as svc

    pdir = get_settings().profile_subdir(name)
    pdir.mkdir(parents=True, exist_ok=True)
    if families:
        snapshot = CatalogSnapshot(
            observed_at=datetime.now(UTC).replace(microsecond=0), families=families
        )
        assert svc.save_snapshot(pdir, snapshot)
    return pdir


def _two_profiles(monkeypatch: pytest.MonkeyPatch, *running: Any) -> Any:
    """Default profile ``denon`` lists Fast as leaving 2026-12-19; returns ``other``'s dir."""
    from datetime import date

    from gflow_cli.api.model_catalog import FamilySnapshot

    _profile_snapshot("denon", FamilySnapshot("veo_3_1_fast", date(2026, 12, 19)))
    monkeypatch.setenv("GFLOW_CLI_PROFILE", "denon")
    return _profile_snapshot("other", *running)


async def _composer_refusal(monkeypatch: pytest.MonkeyPatch, composer: Any) -> None:
    button = MagicMock()
    button.text_content = AsyncMock(return_value="arrow_drop_downVeo 3.1 - Lite")
    button.click = AsyncMock()
    monkeypatch.setattr(_mc_settings_pane, "_visible_model_picker", AsyncMock(return_value=button))
    await composer._select_model(  # noqa: SLF001
        _page_with_menu(_OFFERED), MagicMock(), VideoModel.VEO_3_1_FAST
    )


async def _via_run_video(monkeypatch: pytest.MonkeyPatch, profile_dir: Any) -> ConfigurationError:
    from gflow_cli.api.transports import migrated_composer
    from gflow_cli.api.video import Aspect, GenerateVideoRequest, Mode

    async def _prepare(_page: Any, _req: Any, _pid: Any, _unported: Any, composer: Any) -> Any:
        await _composer_refusal(monkeypatch, composer)

    monkeypatch.setattr(migrated_composer, "_prepare_video_composer", _prepare)
    request = GenerateVideoRequest(prompt="a crane", mode=Mode.T2V, aspect=Aspect.LANDSCAPE)
    with pytest.raises(ConfigurationError) as ei:
        await migrated_composer.run_video(
            MagicMock(),
            request,
            project_id="p1",
            save=AsyncMock(),
            poll_timeout_s=1.0,
            download=False,
            on_started=None,
            profile_dir=profile_dir,
        )
    return ei.value


async def _via_run_video_edit(
    monkeypatch: pytest.MonkeyPatch, profile_dir: Any
) -> ConfigurationError:
    from contextlib import asynccontextmanager

    from gflow_cli.api.transports import migrated_video_edit
    from gflow_cli.api.video import EditVideoRequest

    @asynccontextmanager
    async def _held(*_: Any, **__: Any) -> Any:
        yield

    class _Watch:
        def __init__(self, *_: Any, **__: Any) -> None:
            pass

        def seen(self) -> bool:
            return False

        seen_submit_or_agent_request = seen

        def __enter__(self) -> Any:
            return self

        def __exit__(self, *_: Any) -> None:
            return None

    async def _prepare(composer: Any, *_: Any, **__: Any) -> Any:
        await _composer_refusal(monkeypatch, composer)

    monkeypatch.setattr(migrated_video_edit, "validate_edit_inputs", AsyncMock())
    monkeypatch.setattr(migrated_video_edit, "holding_early_submits", _held)
    monkeypatch.setattr(migrated_video_edit, "SubmitWatch", _Watch)
    monkeypatch.setattr(migrated_video_edit, "_prepare_clip_editor_edit", _prepare)
    request = EditVideoRequest(
        prompt="make it dusk", source_media_id="0b3f5a8e-1c2d-4e6f-9a7b-8c9d0e1f2a3b"
    )
    with pytest.raises(ConfigurationError) as ei:
        await migrated_video_edit.run_video_edit(
            MagicMock(),
            request,
            project_id="p1",
            save=AsyncMock(),
            poll_timeout_s=1.0,
            download=False,
            on_started=None,
            profile_dir=profile_dir,
        )
    return ei.value


_ENTRIES = pytest.mark.parametrize("enter", [_via_run_video, _via_run_video_edit])


@_ENTRIES
@pytest.mark.asyncio
async def test_the_refusal_names_the_running_profiles_date(
    monkeypatch: pytest.MonkeyPatch, enter: Any
) -> None:
    from datetime import date

    from gflow_cli.api.model_catalog import FamilySnapshot

    other = _two_profiles(monkeypatch, FamilySnapshot("veo_3_1_fast", date(2027, 1, 9)))

    err = await enter(monkeypatch, other)

    assert legacy_exit_code_for(err) == 11
    assert err.charged == "no"
    assert "2027-01-09" in err.detail
    assert "2026-12-19" not in err.detail


@_ENTRIES
@pytest.mark.asyncio
async def test_a_running_profile_without_a_snapshot_names_the_static_date(
    monkeypatch: pytest.MonkeyPatch, enter: Any
) -> None:
    other = _two_profiles(monkeypatch)

    err = await enter(monkeypatch, other)

    assert "2026-12-07" in err.detail
    assert "2026-12-19" not in err.detail


@_ENTRIES
@pytest.mark.asyncio
async def test_a_running_profile_whose_snapshot_withdrew_the_date_names_none(
    monkeypatch: pytest.MonkeyPatch, enter: Any
) -> None:
    from gflow_cli.api.model_catalog import FamilySnapshot

    other = _two_profiles(monkeypatch, FamilySnapshot("veo_3_1_fast", None))

    err = await enter(monkeypatch, other)

    assert "leaving" not in err.detail
    assert "2026-12-19" not in err.detail
