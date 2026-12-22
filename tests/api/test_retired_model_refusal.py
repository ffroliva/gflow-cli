"""#2068: a model whose retirement day has passed and that Flow's catalog no longer lists.

Refused before any submit (exit 11, ``charged: no``), naming what to use instead: gflow never
switches models itself, since price and output differ. The proof of absence is this profile's
fresh catalog snapshot (``listed``); with no such snapshot, or with the model still listed, the
date only warns, as before.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from structlog.testing import capture_logs

from gflow_cli.api import _flow_generation
from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.image import GenerateImageRequest
from gflow_cli.api.image import Model as ImageModel
from gflow_cli.api.model_catalog import (
    CatalogResolution,
    CatalogSnapshot,
    CatalogSource,
    FamilySnapshot,
    ModelFamily,
    check_retirement,
)
from gflow_cli.api.video import GenerateVideoRequest, Mode, VideoModel
from gflow_cli.config import get_settings
from gflow_cli.errors import EXIT_CODE_MAP, ConfigurationError
from gflow_cli.services import model_catalog as svc

_OBSERVED = datetime(2026, 12, 22, 15, 50, tzinfo=UTC)
_AFTER = date(2026, 12, 23)
#: What Flow listed on 2026-12-22: Nano Banana Pro still dated, the three video families gone.
_LISTED_NOW = ("nano_banana_pro", "macaron_cookie", "veo_3_1_lite", "beluga_display")


def _resolution(*listed: str, listing: bool = True) -> CatalogResolution:
    snapshot = CatalogSnapshot(
        observed_at=_OBSERVED,
        families=tuple(FamilySnapshot(key, None) for key in listed if key != "nano_banana_pro")
        + ((FamilySnapshot("nano_banana_pro", date(2026, 12, 22)),) if listed else ()),
        listed=frozenset(listed) if listing else None,
    )
    return CatalogResolution(CatalogSource.LIVE, _OBSERVED, snapshot)


def _exit_code(err: Exception) -> int:
    return next((code for cls, code in EXIT_CODE_MAP.items() if isinstance(err, cls)), 1)


@pytest.mark.parametrize(
    ("model", "replacement"),
    [
        (VideoModel.OMNI_FLASH, "omni-1.2-flash"),
        (VideoModel.VEO_3_1_FAST, "veo-lite"),
        (VideoModel.VEO_3_1_QUALITY, "veo-lite"),
        (ImageModel.GEM_PIX_2, "nano3"),
    ],
)
def test_past_its_day_and_absent_from_a_fresh_catalog_is_refused(
    model: VideoModel | ImageModel, replacement: str
) -> None:
    with pytest.raises(ConfigurationError) as caught:
        check_retirement(model, today=_AFTER, resolution=_resolution("veo_3_1_lite"))
    err = caught.value
    assert (_exit_code(err), err.charged) == (11, "no")
    assert model.value in err.detail
    assert "no longer lists" in err.detail
    assert replacement in err.remediation


def test_past_its_day_but_still_listed_warns_and_proceeds() -> None:
    with capture_logs() as logs:
        check_retirement(ImageModel.GEM_PIX_2, today=_AFTER, resolution=_resolution(*_LISTED_NOW))
    events = [e for e in logs if e["event"] == "model.retiring"]
    assert [(e["model"], e["past"]) for e in events] == [("GEM_PIX_2", True)]


def test_absent_but_before_its_day_is_unchanged() -> None:
    check_retirement(
        ImageModel.GEM_PIX_2, today=date(2026, 12, 21), resolution=_resolution("veo_3_1_lite")
    )


@pytest.mark.parametrize(
    "resolution",
    [CatalogResolution.static(), _resolution("veo_3_1_lite", listing=False)],
    ids=["no-snapshot", "snapshot-written-before-the-listing-was-kept"],
)
def test_without_a_listing_the_date_only_warns(resolution: CatalogResolution) -> None:
    with capture_logs() as logs:
        check_retirement(VideoModel.VEO_3_1_FAST, today=_AFTER, resolution=resolution)
    assert [e["past"] for e in logs if e["event"] == "model.retiring"] == [True]


def test_a_family_listed_with_an_unreadable_date_counts_as_listed() -> None:
    """Its date falls back to the static table, but Flow still lists it: not refused."""
    families = [
        ModelFamily("veo_3_1_fast", "Veo 3.1 - Fast", True, None, date_readable=False),
        ModelFamily("veo_3_1_lite", "Veo 3.1 - Lite", True, None),
    ]
    snapshot = CatalogSnapshot.from_dict(
        CatalogSnapshot.from_families(families, observed_at=_OBSERVED).to_dict()
    )
    assert snapshot is not None
    resolution = CatalogResolution(CatalogSource.LIVE, _OBSERVED, snapshot)
    check_retirement(VideoModel.VEO_3_1_FAST, today=_AFTER, resolution=resolution)
    check_retirement(VideoModel.OMNI_FLASH, today=date(2026, 12, 1), resolution=resolution)
    with pytest.raises(ConfigurationError):
        check_retirement(VideoModel.OMNI_FLASH, today=_AFTER, resolution=resolution)


def test_a_snapshot_written_before_the_listing_was_kept_still_loads() -> None:
    doc = {
        "schema": 1,
        "observed_at": "2026-12-22T15:50:00Z",
        "families": [{"key": "veo_3_1_lite", "retires_on": None}],
    }
    snapshot = CatalogSnapshot.from_dict(doc)
    assert snapshot is not None and snapshot.listed is None


# --- the routes: refused before the transport is called ------------------------------------


class _Transport:
    def __init__(self) -> None:
        self.calls = 0

    def uses_page_owned_image_recaptcha(self) -> bool:
        return True

    async def generate_video(self, **_: Any) -> Any:
        self.calls += 1
        return MagicMock()

    async def generate_images(self, **_: Any) -> list[Any]:
        self.calls += 1
        return [MagicMock(media_name="m1", workflow_id="w1", transport=None)]


def _profile_with_catalog(*listed: str, observed: datetime) -> Path:
    pdir = get_settings().profile_subdir("retired_prof")
    pdir.mkdir(parents=True, exist_ok=True)
    families = [ModelFamily(key, key, True, None) for key in listed]
    assert svc.record_families(pdir, families, observed_at=observed)
    return pdir


async def _run(pdir: Path, model: VideoModel | ImageModel, transport: _Transport) -> None:
    client = FlowApiClient(profile_dir=pdir)
    client.transport = transport  # type: ignore[assignment]
    if isinstance(model, VideoModel):
        await client.generate_video(
            req=GenerateVideoRequest(prompt="x", mode=Mode.T2V, model=model), project_id="p1"
        )
    else:
        await client.generate_images_batch(
            req=GenerateImageRequest(prompt="x", model=model), project_id="p1"
        )


@pytest.mark.parametrize("model", [VideoModel.VEO_3_1_QUALITY, ImageModel.GEM_PIX_2])
async def test_the_client_refuses_before_submit(
    monkeypatch: pytest.MonkeyPatch, model: VideoModel | ImageModel
) -> None:
    monkeypatch.setattr(_flow_generation, "_today", lambda: _AFTER)
    pdir = _profile_with_catalog("veo_3_1_lite", observed=datetime.now(UTC))
    transport = _Transport()
    with pytest.raises(ConfigurationError):
        await _run(pdir, model, transport)
    assert transport.calls == 0


async def test_the_client_keeps_todays_behaviour_with_a_stale_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_flow_generation, "_today", lambda: _AFTER)
    pdir = _profile_with_catalog("veo_3_1_lite", observed=datetime(2026, 12, 1, tzinfo=UTC))
    transport = _Transport()
    await _run(pdir, VideoModel.VEO_3_1_QUALITY, transport)
    await _run(pdir, ImageModel.GEM_PIX_2, transport)
    assert transport.calls == 2
