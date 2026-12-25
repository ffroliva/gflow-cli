"""#2068: a model whose retirement day has passed and that Flow's catalog no longer lists.

Refused before any submit (exit 11, ``charged: no``), naming what to use instead: gflow never
switches models itself, since price and output differ. The proof of absence is this profile's
fresh catalog snapshot (``listed``); with no such snapshot, or with the model still listed, the
date only warns, as before.
"""

from __future__ import annotations

import contextlib
from datetime import UTC, date, datetime

import pytest
from structlog.testing import capture_logs

from gflow_cli.api.image import Model as ImageModel
from gflow_cli.api.model_catalog import (
    RETIRED,
    CatalogResolution,
    CatalogSnapshot,
    CatalogSource,
    FamilySnapshot,
    ModelFamily,
    check_retirement,
    listed_keys,
    parse_htrjv_families,
)
from gflow_cli.api.video import VideoModel
from gflow_cli.config import get_settings
from gflow_cli.errors import EXIT_CODE_MAP, ConfigurationError
from gflow_cli.services import model_catalog as svc
from tests._catalog_costs import LIVE_IMAGE, LIVE_KEYS, LIVE_VIDEO

#: These dated models stand for one that is still leaving (#2068).
pytestmark = pytest.mark.usefixtures("no_retired_models")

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
        check_retirement(model, today=_AFTER, resolution=_resolution(*LIVE_KEYS))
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
        ImageModel.GEM_PIX_2, today=date(2026, 12, 21), resolution=_resolution("beluga_display")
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
        *(ModelFamily(key, key, True, None) for key in LIVE_KEYS),
    ]
    snapshot = CatalogSnapshot.from_dict(
        CatalogSnapshot.from_families(
            families, observed_at=_OBSERVED, listed=frozenset({"veo_3_1_fast", *LIVE_KEYS})
        ).to_dict()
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


# --- what counts as proof that Flow dropped the family ---------------------------------------


def _row(key: str, usages: object, *, name: str = "Name") -> list[object]:
    return [name, usages, True, key, None, None, None]


_IMAGE = [_row(key, [[f"{key}_usage"]]) for key in LIVE_IMAGE]
_VIDEO = [_row(key, [[f"{key}_usage"]]) for key in LIVE_VIDEO]
_FULL = [*_VIDEO, *_IMAGE]
_PRO, _FAST = ImageModel.GEM_PIX_2, VideoModel.VEO_3_1_FAST
#: Flow's reply also labels every model it ever had, retired ones too (live reply, 2026-12-22).
_LABELS = [
    ["veo_3_1_fast", ["Veo 3.1 - Fast"]],
    ["GEM_PIX_2", ["Nano Banana Pro"]],
    ["nano_banana_pro", ["Nano Banana Pro"]],
]


@pytest.mark.parametrize(
    ("model", "reply", "refused"),
    [
        pytest.param(_FAST, _FULL, True, id="video-gone"),
        pytest.param(_PRO, _FULL, True, id="image-gone"),
        pytest.param(_FAST, [_LABELS, _FULL], True, id="video-gone-but-still-labelled"),
        pytest.param(_PRO, [_LABELS, _FULL], True, id="image-gone-but-still-labelled"),
        pytest.param(_FAST, _IMAGE, False, id="image-only-reply"),
        pytest.param(_PRO, _VIDEO, False, id="video-only-reply"),
        pytest.param(_PRO, _IMAGE[:1], False, id="one-image-row"),
        pytest.param(_FAST, [*_VIDEO[1:], *_IMAGE], False, id="a-live-video-family-missing"),
        pytest.param(_PRO, [*_FULL, _row("nano_banana_pro", [])], False, id="empty-usages"),
        pytest.param(
            _PRO, [*_FULL, _row("nano_banana_pro", {"GEM_PIX_2": 1})], False, id="dict-usages"
        ),
        pytest.param(_PRO, [*_FULL, _row("renamed", [["GEM_PIX_2"]])], False, id="renamed"),
        pytest.param(
            _PRO, [*_FULL, _row("renamed", {"GEM_PIX_2": 1})], False, id="renamed-dict-usages"
        ),
        pytest.param(_FAST, [*_FULL, _row("veo_3_1_fast", None)], False, id="null-usages"),
        pytest.param(_FAST, [*_FULL, [None, [], True, "veo_3_1_fast"]], False, id="null-name"),
        pytest.param(
            _FAST, [*_FULL, ["Veo", "veo_3_1_fast", [], 1]], False, id="key-at-another-index"
        ),
        pytest.param(_FAST, [*_FULL, ["Veo", "veo_3_1_fast"]], False, id="short-row"),
        pytest.param(_FAST, [*_FULL, {"key": "veo_3_1_fast"}], False, id="dict-row"),
    ],
)
def test_only_a_clear_absence_refuses(
    model: VideoModel | ImageModel, reply: list[object], refused: bool
) -> None:
    snapshot = CatalogSnapshot.from_families(
        parse_htrjv_families(reply), observed_at=_OBSERVED, listed=listed_keys(reply)
    )
    resolution = CatalogResolution(CatalogSource.LIVE, _OBSERVED, snapshot)
    with pytest.raises(ConfigurationError) if refused else contextlib.nullcontext():
        check_retirement(model, today=_AFTER, resolution=resolution)


def test_doctors_catalog_read_keeps_what_the_parser_could_not_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``gflow doctor`` writes the snapshot too, from its own read of the reply."""
    from unittest.mock import AsyncMock

    from gflow_cli.api import flow_wire
    from gflow_cli.services import doctor

    pdir = get_settings().profile_subdir("retired_prof")
    pdir.mkdir(parents=True, exist_ok=True)
    reply = [*_FULL, _row("nano_banana_pro", [])]
    monkeypatch.setattr(flow_wire, "read_model_catalog", AsyncMock(return_value=reply))
    monkeypatch.setattr(doctor, "_default_profile", lambda _p: ("retired_prof", ""))
    doctor.check_model_catalog(get_settings().model_copy(update={"wire_reads": True}))
    resolution = svc.resolve_local_catalog(pdir)
    assert resolution.snapshot is not None
    check_retirement(ImageModel.GEM_PIX_2, today=_AFTER, resolution=resolution)


@pytest.mark.parametrize(
    ("model", "replacement"),
    [
        (VideoModel.OMNI_FLASH, "omni-1.2-flash"),
        (VideoModel.VEO_3_1_FAST, "veo-lite"),
        (VideoModel.VEO_3_1_QUALITY, "veo-lite"),
        (ImageModel.GEM_PIX_2, "nano3"),
        (ImageModel.IMAGEN_3_5, "nano2"),
    ],
)
def test_a_retired_model_is_refused_with_no_snapshot_and_on_any_day(
    monkeypatch: pytest.MonkeyPatch, model: VideoModel | ImageModel, replacement: str
) -> None:
    """#2068: the five models Flow has dropped are refused whatever the profile's catalog says."""
    monkeypatch.setattr("gflow_cli.api.model_catalog.RETIRED", RETIRED)
    no_snapshot = CatalogResolution.static()
    with pytest.raises(ConfigurationError) as caught:
        check_retirement(model, today=date(2026, 12, 1), resolution=no_snapshot)
    assert _exit_code(caught.value) == 11
    assert replacement in str(caught.value.remediation)
