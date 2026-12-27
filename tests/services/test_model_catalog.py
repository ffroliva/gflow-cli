"""Runtime model-catalog service: live HTrJv read, 24 h snapshot, static fallback (#1375)."""

from __future__ import annotations

import json
import os
import stat
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from gflow_cli import profile_store, winsec
from gflow_cli.api import flow_wire
from gflow_cli.api.flow_wire import WireFallbackReason, WireReadUnavailable
from gflow_cli.api.image import Model as ImageModel
from gflow_cli.api.model_catalog import (
    CatalogSnapshot,
    CatalogSource,
    FamilySnapshot,
    listed_keys,
    parse_htrjv_families,
    retires_on,
)
from gflow_cli.api.video import VideoModel
from gflow_cli.config import Settings, get_settings
from gflow_cli.errors import ConfigurationError, RateLimitError, SecurityError
from gflow_cli.services import model_catalog as svc
from tests._catalog_costs import LIVE_KEYS

#: These dated models stand for one that is still leaving (#2068).
pytestmark = pytest.mark.usefixtures("no_retired_models")

FIXTURE = Path(__file__).parent.parent / "fixtures" / "flow_htrjv_model_families.json"
_T0 = datetime(2026, 12, 3, 21, 0, 0, tzinfo=UTC)


def _recorded() -> list[Any]:
    families: list[Any] = json.loads(FIXTURE.read_text(encoding="utf-8"))["families"]
    return families


def _variant_moved_dates() -> list[Any]:
    """Recorded fixture with moved, new and withdrawn index-6 retirement dates."""
    out: list[Any] = []
    for raw in _recorded():
        entry = list(raw)
        key = entry[3]
        if key == "veo_3_1_fast":
            entry[6] = [2026, 12, 19]  # moved later
        elif key == "veo_3_1_quality":
            entry[6] = None  # withdrawn
        elif key == "veo_3_1_lite":
            # pad indices 4, 5, 6 to carry a new retirement date
            while len(entry) < 7:
                entry.append(None)
            entry[6] = [2027, 2, 1]
        out.append(entry)
    return out


def _settings_on() -> Settings:
    return get_settings().model_copy(update={"wire_reads": True, "browser_proxy": None})


def _make_profile(name: str = "denon") -> Path:
    pdir = get_settings().profile_subdir(name)
    pdir.mkdir(parents=True, exist_ok=True)
    return pdir


class _FakeRead:
    def __init__(self, payload: object | None = None) -> None:
        self.payload: object = [_recorded()] if payload is None else payload
        self.calls: list[Path] = []

    async def __call__(self, profile_dir: Path, *, settings: Settings | None = None) -> object:
        del settings
        self.calls.append(profile_dir)
        return self.payload


# --- snapshot persistence & security -----------------------------------------


def test_save_and_load_snapshot_keeps_only_parsed_family_fields() -> None:
    pdir = _make_profile("denon")
    snap = CatalogSnapshot.from_families(
        parse_htrjv_families(_recorded()), observed_at=_T0, listed=frozenset()
    )

    assert svc.save_snapshot(pdir, snap) is True

    path = pdir / svc.SNAPSHOT_FILENAME
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["schema"] == 1
    assert raw["observed_at"] == "2026-12-03T21:00:00Z"
    # Parsed family fields only: never display_name, usages, or raw wire lists.
    for fam in raw["families"]:
        assert set(fam) == {"key", "retires_on"}
    assert "Omni 1.1 Flash" not in path.read_text(encoding="utf-8")
    assert "abra_t2v_4s" not in path.read_text(encoding="utf-8")

    loaded = svc.load_snapshot(pdir, now=_T0 + timedelta(hours=1))
    assert loaded == snap


def test_save_snapshot_applies_owner_only_permissions(monkeypatch: pytest.MonkeyPatch) -> None:
    pdir = _make_profile("denon")
    snap = CatalogSnapshot(
        observed_at=_T0,
        families=(FamilySnapshot(key="abra", retires_on=date(2026, 12, 5)),),
    )

    if sys.platform == "win32":
        hardened: list[str] = []
        orig = winsec.create_owner_only_file

        def spy(path: str) -> None:
            hardened.append(path)
            orig(path)

        monkeypatch.setattr(winsec, "create_owner_only_file", spy)
        assert svc.save_snapshot(pdir, snap) is True
        assert len(hardened) == 1
        assert hardened[0].startswith(str(pdir))
    else:
        assert svc.save_snapshot(pdir, snap) is True
        mode = stat.S_IMODE((pdir / svc.SNAPSHOT_FILENAME).stat().st_mode)
        assert mode == 0o600


def test_snapshot_expires_after_24_hours() -> None:
    pdir = _make_profile("denon")
    snap = CatalogSnapshot.from_families(
        parse_htrjv_families(_recorded()), observed_at=_T0, listed=frozenset()
    )
    assert svc.save_snapshot(pdir, snap) is True

    assert svc.load_snapshot(pdir, now=_T0 + timedelta(hours=23, minutes=59)) == snap
    assert svc.load_snapshot(pdir, now=_T0 + timedelta(hours=24, seconds=1)) is None


def test_load_snapshot_rejects_corrupt_oversized_or_outside_home(tmp_path: Path) -> None:
    pdir = _make_profile("denon")
    target = pdir / svc.SNAPSHOT_FILENAME

    target.write_text("{not-json", encoding="utf-8")
    assert svc.load_snapshot(pdir, now=_T0) is None

    target.write_text(
        json.dumps({"schema": 99, "observed_at": "2026-12-03T21:00:00Z", "families": []}),
        encoding="utf-8",
    )
    assert svc.load_snapshot(pdir, now=_T0) is None

    target.write_bytes(b"x" * (svc._MAX_SNAPSHOT_BYTES + 1))  # noqa: SLF001
    assert svc.load_snapshot(pdir, now=_T0) is None

    outside = tmp_path / "outside_profile"
    outside.mkdir()
    assert svc.load_snapshot(outside, now=_T0) is None
    with pytest.raises(SecurityError):
        svc.save_snapshot(
            outside,
            CatalogSnapshot(
                observed_at=_T0,
                families=(FamilySnapshot("abra", date(2026, 12, 5)),),
            ),
        )


def test_save_snapshot_does_not_create_missing_profile_dir() -> None:
    missing = get_settings().profile_subdir("ghost")
    snap = CatalogSnapshot(
        observed_at=_T0,
        families=(FamilySnapshot("abra", date(2026, 12, 5)),),
    )
    assert svc.save_snapshot(missing, snap) is False
    assert not missing.exists()


# --- resolve_catalog (live -> snapshot -> static) ----------------------------


@pytest.mark.asyncio
async def test_resolve_catalog_reads_live_maps_index_6_and_caches_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pdir = _make_profile("denon")
    fake = _FakeRead([_variant_moved_dates()])
    monkeypatch.setattr(flow_wire, "read_model_catalog", fake)

    first = await svc.resolve_catalog(profile="denon", settings=_settings_on(), now=_T0)

    assert first.source is CatalogSource.LIVE
    assert first.observed_at == _T0
    assert first.retires_on(VideoModel.OMNI_FLASH) == date(2026, 12, 7)
    assert first.retires_on(VideoModel.VEO_3_1_FAST) == date(2026, 12, 19)
    assert first.retires_on(VideoModel.VEO_3_1_QUALITY) is None
    assert first.retires_on(VideoModel.VEO_3_1_LITE) == date(2027, 2, 1)
    assert fake.calls == [pdir]
    assert (pdir / svc.SNAPSHOT_FILENAME).is_file()

    # Second call within 24 h uses the local snapshot without touching the wire.
    second = await svc.resolve_catalog(
        profile="denon", settings=_settings_on(), now=_T0 + timedelta(hours=2)
    )
    assert second.source is CatalogSource.LIVE
    assert second.observed_at == _T0
    assert second.retires_on(VideoModel.VEO_3_1_FAST) == date(2026, 12, 19)
    assert fake.calls == [pdir]


def _leaving_rows(*tails: list[object]) -> list[Any]:
    """The three families Flow lists as leaving, each with the given row tail from index 4."""
    keys = ("abra", "veo_3_1_fast", "veo_3_1_quality")
    return [["Name", [["usage"]], True, key, *tail] for key, tail in zip(keys, tails, strict=True)]


@pytest.mark.asyncio
async def test_only_a_null_date_slot_withdraws_a_date_unreadable_ones_keep_the_static_date(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _make_profile("denon")
    # string date, a short row (no slot 6), and an explicit null
    rows = [
        *_leaving_rows([None, None, "2026-12-05"], [None], [None, None, None]),
        *_undated(*LIVE_KEYS),
    ]
    monkeypatch.setattr(flow_wire, "read_model_catalog", _FakeRead([rows]))

    for now in (_T0, _T0 + timedelta(hours=1)):  # the live read, then the snapshot
        res = await svc.resolve_catalog(profile="denon", settings=_settings_on(), now=now)
        assert res.retires_on(VideoModel.OMNI_FLASH) == date(2026, 12, 7)  # "abra": string
        assert res.retires_on(VideoModel.VEO_3_1_FAST) == date(2026, 12, 7)  # short row
        assert res.retires_on(VideoModel.VEO_3_1_QUALITY) is None  # withdrawn
        assert res.model_provenance(VideoModel.OMNI_FLASH) == (CatalogSource.STATIC, None)


@pytest.mark.asyncio
async def test_a_payload_with_no_readable_date_slot_keeps_the_static_dates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pdir = _make_profile("denon")
    rows = [
        *_leaving_rows([None, None, "2026-12-05"], [None, None, [1]], [None]),
        *_undated(*LIVE_KEYS),
    ]
    monkeypatch.setattr(flow_wire, "read_model_catalog", _FakeRead([rows]))

    res = await svc.resolve_catalog(profile="denon", settings=_settings_on(), now=_T0)

    assert res.source is CatalogSource.STATIC
    assert res.retires_on(VideoModel.VEO_3_1_QUALITY) == date(2026, 12, 7)
    assert (pdir / svc.SNAPSHOT_FILENAME).exists()  # #2068: it shows what Flow lists
    again = await svc.resolve_catalog(profile="denon", settings=_settings_on(), now=_T0)
    assert again.provenance_dict() == {"source": "static", "observed_at": None}


@pytest.mark.asyncio
async def test_refresh_bypasses_fresh_snapshot_and_updates_observed_at(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pdir = _make_profile("denon")
    fake = _FakeRead([_recorded()])
    monkeypatch.setattr(flow_wire, "read_model_catalog", fake)

    await svc.resolve_catalog(profile="denon", settings=_settings_on(), now=_T0)
    t1 = _T0 + timedelta(minutes=10)
    fake.payload = [_variant_moved_dates()]

    refreshed = await svc.resolve_catalog(
        profile="denon", refresh=True, settings=_settings_on(), now=t1
    )
    assert refreshed.source is CatalogSource.LIVE
    assert refreshed.observed_at == t1
    assert refreshed.retires_on(VideoModel.VEO_3_1_FAST) == date(2026, 12, 19)
    assert fake.calls == [pdir, pdir]


@pytest.mark.asyncio
async def test_refresh_failure_falls_back_to_fresh_snapshot_then_static(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pdir = _make_profile("denon")
    snap = CatalogSnapshot.from_families(
        parse_htrjv_families(_variant_moved_dates()), observed_at=_T0, listed=frozenset()
    )
    svc.save_snapshot(pdir, snap)

    async def fail(_profile_dir: Path, *, settings: Settings | None = None) -> object:
        del settings
        raise WireReadUnavailable(WireFallbackReason.SIGNED_OUT_SHELL)

    monkeypatch.setattr(flow_wire, "read_model_catalog", fail)

    still_fresh = await svc.resolve_catalog(
        profile="denon", refresh=True, settings=_settings_on(), now=_T0 + timedelta(hours=1)
    )
    assert still_fresh.source is CatalogSource.LIVE
    assert still_fresh.observed_at == _T0
    assert still_fresh.retires_on(VideoModel.VEO_3_1_FAST) == date(2026, 12, 19)

    expired = await svc.resolve_catalog(
        profile="denon", refresh=True, settings=_settings_on(), now=_T0 + timedelta(hours=25)
    )
    assert expired.source is CatalogSource.STATIC
    assert expired.observed_at is None
    assert expired.retires_on(VideoModel.VEO_3_1_FAST) == date(2026, 12, 7)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exc",
    [
        WireReadUnavailable(WireFallbackReason.NETWORK),
        RateLimitError("HTTP 429", status=429, route="credits_wire", retry_after=60.0),
    ],
)
async def test_wire_errors_fall_back_to_static_without_browser(
    monkeypatch: pytest.MonkeyPatch, exc: Exception
) -> None:
    _make_profile("denon")

    async def fail(_profile_dir: Path, *, settings: Settings | None = None) -> object:
        del settings
        raise exc

    monkeypatch.setattr(flow_wire, "read_model_catalog", fail)

    resolved = await svc.resolve_catalog(profile="denon", settings=_settings_on(), now=_T0)
    assert resolved.source is CatalogSource.STATIC
    assert resolved.observed_at is None
    assert resolved.retires_on(VideoModel.OMNI_FLASH) == date(2026, 12, 7)


@pytest.mark.asyncio
async def test_empty_htrjv_payload_falls_back_to_static_without_clobbering_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pdir = _make_profile("denon")
    snap = CatalogSnapshot.from_families(
        parse_htrjv_families(_variant_moved_dates()), observed_at=_T0, listed=frozenset()
    )
    svc.save_snapshot(pdir, snap)
    fake = _FakeRead([[1, 2, 3]])
    monkeypatch.setattr(flow_wire, "read_model_catalog", fake)

    res = await svc.resolve_catalog(
        profile="denon", refresh=True, settings=_settings_on(), now=_T0 + timedelta(minutes=5)
    )
    assert res.source is CatalogSource.LIVE
    assert res.observed_at == _T0
    assert svc.load_snapshot(pdir, now=_T0 + timedelta(minutes=6)) == snap


@pytest.mark.asyncio
async def test_wire_reads_off_uses_snapshot_or_static_with_no_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pdir = _make_profile("denon")
    fake = _FakeRead()
    monkeypatch.setattr(flow_wire, "read_model_catalog", fake)
    off = get_settings().model_copy(update={"wire_reads": False})

    static = await svc.resolve_catalog(profile="denon", settings=off, now=_T0)
    assert static.source is CatalogSource.STATIC
    assert fake.calls == []

    snap = CatalogSnapshot.from_families(
        parse_htrjv_families(_variant_moved_dates()), observed_at=_T0, listed=frozenset()
    )
    svc.save_snapshot(pdir, snap)
    cached = await svc.resolve_catalog(
        profile="denon", settings=off, now=_T0 + timedelta(minutes=5)
    )
    assert cached.source is CatalogSource.LIVE
    assert cached.observed_at == _T0
    assert fake.calls == []


@pytest.mark.asyncio
async def test_no_profiles_falls_back_to_static(monkeypatch: pytest.MonkeyPatch) -> None:
    def none(_flag: str | None) -> str:
        raise profile_store.NoProfilesError

    monkeypatch.setattr(profile_store, "resolve_profile", none)
    fake = _FakeRead()
    monkeypatch.setattr(flow_wire, "read_model_catalog", fake)

    resolved = await svc.resolve_catalog(settings=_settings_on(), now=_T0)
    assert resolved.source is CatalogSource.STATIC
    assert resolved.observed_at is None
    assert fake.calls == []


# --- generation-path local lookup (NEVER network, NEVER browser) -------------


def test_local_lookup_never_calls_wire_and_reads_fresh_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pdir = _make_profile("denon")

    async def boom(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("generation path must never make a network catalog read")

    monkeypatch.setattr(flow_wire, "read_model_catalog", boom)

    # Without snapshot -> static.
    assert svc.retires_on_local(VideoModel.VEO_3_1_FAST, profile_dir=pdir, now=_T0) == date(
        2026, 12, 7
    )

    # With fresh snapshot -> snapshot value.
    snap = CatalogSnapshot.from_families(
        parse_htrjv_families(_variant_moved_dates()), observed_at=_T0, listed=frozenset()
    )
    svc.save_snapshot(pdir, snap)
    assert svc.retires_on_local(
        VideoModel.VEO_3_1_FAST, profile_dir=pdir, now=_T0 + timedelta(hours=1)
    ) == date(2026, 12, 19)
    assert (
        svc.retires_on_local(
            VideoModel.VEO_3_1_QUALITY, profile_dir=pdir, now=_T0 + timedelta(hours=1)
        )
        is None
    )
    assert svc.retires_on_local(
        VideoModel.VEO_3_1_LITE, profile_dir=pdir, now=_T0 + timedelta(hours=1)
    ) == date(2027, 2, 1)

    # Expired snapshot -> static fallback.
    assert svc.retires_on_local(
        VideoModel.VEO_3_1_FAST, profile_dir=pdir, now=_T0 + timedelta(hours=25)
    ) == date(2026, 12, 7)
    assert os.environ.get("GFLOW_CLI_WIRE_READS") == "0"


# --- a reply in which no listed family carries a date (#2068) --------------------------------

_AFTER_PRO = date(2026, 12, 23)


def _undated(*keys: str) -> list[Any]:
    """Rows as Flow sends undated families: four slots, no date slot."""
    return [[key, [[f"{key}_usage"]], True, key] for key in keys]


def _doctor_records(pdir: Path, reply: Any) -> None:
    svc.record_families(pdir, parse_htrjv_families(reply), listed=listed_keys(reply))


def _models_records(pdir: Path, reply: Any) -> None:
    svc._commit_live_payload(pdir, reply, datetime.now(UTC))


@pytest.mark.parametrize("record", [_doctor_records, _models_records])
def test_a_reply_without_any_date_still_proves_a_model_gone(record: Any) -> None:
    pdir = get_settings().profile_subdir("undated")
    pdir.mkdir(parents=True, exist_ok=True)
    record(pdir, _undated(*LIVE_KEYS))
    with pytest.raises(ConfigurationError, match="no longer lists"):
        svc.check_request_models(pdir, [ImageModel.GEM_PIX_2], today=_AFTER_PRO)
    resolution = svc.resolve_local_catalog(pdir)
    for model in (*VideoModel, *ImageModel):  # what models, doctor and MCP show
        assert resolution.retires_on(model) == retires_on(model)
        assert resolution.model_provenance(model) == (CatalogSource.STATIC, None)


@pytest.mark.parametrize("record", [_doctor_records, _models_records])
@pytest.mark.parametrize(
    "reply",
    [
        [],
        None,
        "garbage",
        {"error": "bad"},
        _undated("veo_9"),
        [["Veo 9", [["veo_9_t2v"]], True, "veo_9", None, None, None]],
        [["Veo 9", [["veo_9_t2v"]], True, "veo_9", None, None, [2027, 1, 1]]],
        [["TTS", [["gemini_tts"]], True, "gemini_tts", None, None, None]],
        _undated("beluga_display"),
        ["error", ["veo_3_1_lite", "beluga_display"]],
        ["error", list(LIVE_KEYS)],
        [*_undated("beluga_display"), *([None, [], True, key] for key in LIVE_KEYS)],
    ],
    ids=[
        "empty",
        "none",
        "string-garbage",
        "dict-garbage",
        "no-known-key",
        "unmapped-null-date",
        "unmapped-dated-row",
        "ignored-null-date",
        "one-row",
        "error",
        "error-naming-all",
        "malformed-rows",
    ],
)
def test_a_partial_or_error_reply_saves_nothing_and_never_refuses(record: Any, reply: Any) -> None:
    pdir = get_settings().profile_subdir("undated")
    pdir.mkdir(parents=True, exist_ok=True)
    record(pdir, reply)
    assert svc.load_snapshot(pdir) is None
    svc.check_request_models(pdir, [ImageModel.GEM_PIX_2], today=_AFTER_PRO)
    good = [*_undated(*LIVE_KEYS)]
    good.append(["Pro", [["GEM_PIX_2"]], True, "nano_banana_pro", None, None, [2027, 1, 15]])
    _models_records(pdir, good)
    before = (pdir / svc.SNAPSHOT_FILENAME).read_bytes()
    record(pdir, reply)
    assert (pdir / svc.SNAPSHOT_FILENAME).read_bytes() == before
    assert svc.retires_on_local(ImageModel.GEM_PIX_2, profile_dir=pdir) == date(2027, 1, 15)
    svc.check_request_models(pdir, [ImageModel.GEM_PIX_2], today=_AFTER_PRO)


@pytest.mark.parametrize("record", [_doctor_records, _models_records])
def test_incomplete_reply_missing_one_family_keeps_dates_without_listed(record: Any) -> None:
    """#2260: dropping one mapped family must not discard every readable retirement date."""
    pdir = _make_profile("incomplete")
    reply = [row for row in _variant_moved_dates() if row[3] != "veo_3_1_lite_low_priority"]
    record(pdir, reply)

    snap = svc.load_snapshot(pdir)
    assert snap is not None
    assert snap.listed is None
    assert svc.retires_on_local(VideoModel.VEO_3_1_FAST, profile_dir=pdir) == date(2026, 12, 19)
    assert svc.retires_on_local(VideoModel.VEO_3_1_QUALITY, profile_dir=pdir) is None
    assert svc.retires_on_local(VideoModel.VEO_3_1_LITE, profile_dir=pdir) == date(2027, 2, 1)
    # Omitted family falls back to static; listed=None never proves absence.
    assert svc.retires_on_local(VideoModel.VEO_3_1_LITE_LOWER_PRIORITY, profile_dir=pdir) is None
    svc.check_request_models(pdir, [ImageModel.GEM_PIX_2], today=_AFTER_PRO)


@pytest.mark.parametrize("record", [_doctor_records, _models_records])
@pytest.mark.parametrize(
    ("reply", "model", "expected_date"),
    [
        (
            [["Nano Banana 2.1", [["BELUGA"]], True, "beluga_display", None, None, None]],
            ImageModel.NARWHAL,
            None,
        ),
        (
            [["Pro", [["GEM_PIX_2"]], True, "nano_banana_pro", None, None, [2027, 1, 16]]],
            ImageModel.GEM_PIX_2,
            date(2027, 1, 16),
        ),
    ],
    ids=["one-row-null-date", "one-dated-row"],
)
def test_single_readable_row_saves_date_with_listed_unset(
    record: Any, reply: list[Any], model: ImageModel, expected_date: date | None
) -> None:
    pdir = _make_profile("single-row")
    record(pdir, reply)

    snap = svc.load_snapshot(pdir)
    assert snap is not None
    assert snap.listed is None
    assert svc.retires_on_local(model, profile_dir=pdir) == expected_date
    svc.check_request_models(pdir, [ImageModel.GEM_PIX_2], today=_AFTER_PRO)


@pytest.mark.asyncio
async def test_resolve_catalog_caches_incomplete_reply_with_readable_dates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pdir = _make_profile("denon")
    incomplete = [row for row in _variant_moved_dates() if row[3] != "veo_3_1_lite_low_priority"]
    fake = _FakeRead([incomplete])
    monkeypatch.setattr(flow_wire, "read_model_catalog", fake)

    first = await svc.resolve_catalog(profile="denon", settings=_settings_on(), now=_T0)
    assert first.source is CatalogSource.LIVE
    assert first.retires_on(VideoModel.VEO_3_1_FAST) == date(2026, 12, 19)
    assert first.snapshot is not None
    assert first.snapshot.listed is None
    assert not first.no_longer_lists(ImageModel.GEM_PIX_2)
    assert len(fake.calls) == 1

    # Second call reuses the saved snapshot instead of re-reading HTrJv.
    second = await svc.resolve_catalog(
        profile="denon", settings=_settings_on(), now=_T0 + timedelta(minutes=5)
    )
    assert second.source is CatalogSource.LIVE
    assert second.retires_on(VideoModel.VEO_3_1_FAST) == date(2026, 12, 19)
    assert len(fake.calls) == 1
    assert svc.load_snapshot(pdir, now=_T0 + timedelta(minutes=5)) == first.snapshot


def test_record_families_return_value_for_incomplete_and_empty_replies() -> None:
    pdir = _make_profile("returns")
    incomplete = [row for row in _variant_moved_dates() if row[3] != "veo_3_1_lite_low_priority"]
    assert (
        svc.record_families(pdir, parse_htrjv_families(incomplete), listed=listed_keys(incomplete))
        is True
    )
    snap = svc.load_snapshot(pdir)
    assert snap is not None
    assert snap.listed is None

    empty_dir = _make_profile("empty-returns")
    assert svc.record_families(empty_dir, [], listed=frozenset()) is False
    assert svc.load_snapshot(empty_dir) is None


@pytest.mark.parametrize("record", [_doctor_records, _models_records])
def test_incomplete_reply_keeps_existing_fresh_complete_snapshot(record: Any) -> None:
    """A partial reply must not overwrite a fresh complete snapshot (and its listed set)."""
    pdir = _make_profile("keep-complete")
    complete = _variant_moved_dates()
    assert (
        svc.record_families(pdir, parse_htrjv_families(complete), listed=listed_keys(complete))
        is True
    )
    before = (pdir / svc.SNAPSHOT_FILENAME).read_bytes()

    partial = [row for row in _recorded() if row[3] != "veo_3_1_lite_low_priority"]
    record(pdir, partial)

    assert (pdir / svc.SNAPSHOT_FILENAME).read_bytes() == before
    snap = svc.load_snapshot(pdir)
    assert snap is not None
    assert snap.listed is not None
    assert svc.retires_on_local(VideoModel.VEO_3_1_FAST, profile_dir=pdir) == date(2026, 12, 19)


@pytest.mark.asyncio
async def test_failed_save_of_partial_reply_falls_back_to_cached_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When saving a partial reply fails, resolve_catalog falls back to the cached snapshot."""
    pdir = _make_profile("denon")
    prior_partial = [row for row in _variant_moved_dates() if row[3] != "veo_3_1_lite_low_priority"]
    assert (
        svc.record_families(
            pdir,
            parse_htrjv_families(prior_partial),
            listed=listed_keys(prior_partial),
            observed_at=_T0,
        )
        is True
    )

    later_partial = [row for row in _recorded() if row[3] != "veo_3_1_lite_low_priority"]
    fake = _FakeRead([later_partial])
    monkeypatch.setattr(flow_wire, "read_model_catalog", fake)
    monkeypatch.setattr(svc, "save_snapshot", lambda *_: False)

    resolved = await svc.resolve_catalog(
        profile="denon",
        refresh=True,
        settings=_settings_on(),
        now=_T0 + timedelta(minutes=10),
    )
    assert resolved.source is CatalogSource.LIVE
    assert resolved.observed_at == _T0
    assert resolved.retires_on(VideoModel.VEO_3_1_FAST) == date(2026, 12, 19)


@pytest.mark.asyncio
async def test_resolve_catalog_returns_complete_snapshot_saved_during_incomplete_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#2260: if a complete snapshot lands during an incomplete read, show it, not static."""
    _make_profile("denon")
    complete = _variant_moved_dates()
    incomplete = [row for row in _recorded() if row[3] != "veo_3_1_lite_low_priority"]

    async def read_while_complete_lands(
        profile_dir: Path, *, settings: Settings | None = None
    ) -> object:
        del settings
        assert (
            svc.record_families(
                profile_dir,
                parse_htrjv_families(complete),
                listed=listed_keys(complete),
                observed_at=_T0,
            )
            is True
        )
        return [incomplete]

    monkeypatch.setattr(flow_wire, "read_model_catalog", read_while_complete_lands)

    resolved = await svc.resolve_catalog(profile="denon", settings=_settings_on(), now=_T0)
    assert resolved.source is CatalogSource.LIVE
    assert resolved.observed_at == _T0
    assert resolved.snapshot is not None
    assert resolved.snapshot.listed is not None
    assert resolved.retires_on(VideoModel.VEO_3_1_FAST) == date(2026, 12, 19)


@pytest.mark.asyncio
async def test_incomplete_reply_with_new_date_keeps_fresh_complete_snapshot_until_expiry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#2260: a fresh complete snapshot is kept over an incomplete reply with a new date;
    once it expires, the incomplete reply's readable date is saved and shown."""
    pdir = _make_profile("denon")
    complete_before = [row for row in _variant_moved_dates() if row[3] != "veo_3_1_lite"] + [
        row for row in _recorded() if row[3] == "veo_3_1_lite"
    ]
    assert (
        svc.record_families(
            pdir,
            parse_htrjv_families(complete_before),
            listed=listed_keys(complete_before),
            observed_at=_T0,
        )
        is True
    )
    before = (pdir / svc.SNAPSHOT_FILENAME).read_bytes()

    incomplete_new_date = [
        row for row in _variant_moved_dates() if row[3] != "veo_3_1_lite_low_priority"
    ]
    fake = _FakeRead([incomplete_new_date])
    monkeypatch.setattr(flow_wire, "read_model_catalog", fake)

    # While complete snapshot is fresh: refresh keeps cached complete snapshot (not static).
    fresh_res = await svc.resolve_catalog(
        profile="denon",
        refresh=True,
        settings=_settings_on(),
        now=_T0 + timedelta(hours=1),
    )
    assert (pdir / svc.SNAPSHOT_FILENAME).read_bytes() == before
    assert fresh_res.source is CatalogSource.LIVE
    assert fresh_res.observed_at == _T0
    assert fresh_res.snapshot is not None and fresh_res.snapshot.listed is not None
    assert fresh_res.retires_on(VideoModel.VEO_3_1_FAST) == date(2026, 12, 19)
    assert fresh_res.retires_on(VideoModel.VEO_3_1_LITE) is None

    # After 24 h expiry: incomplete reply is saved with listed=None and exposes the new date.
    after_ttl = _T0 + timedelta(hours=25)
    expired_res = await svc.resolve_catalog(profile="denon", settings=_settings_on(), now=after_ttl)
    assert expired_res.source is CatalogSource.LIVE
    assert expired_res.observed_at == after_ttl
    assert expired_res.snapshot is not None and expired_res.snapshot.listed is None
    assert expired_res.retires_on(VideoModel.VEO_3_1_LITE) == date(2027, 2, 1)


@pytest.mark.asyncio
async def test_incomplete_2026_12_24_reply_never_treats_absent_families_as_retired(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2260: with listed=None on the 2026-12-24 shape (four retired families plus one live
    family absent), no reader (refusals, warnings, models, MCP) treats an absent family as gone."""
    from gflow_cli.api.model_catalog import warn_if_retiring
    from gflow_cli.cli_models import build_catalog
    from gflow_cli.data.store import DataStore
    from gflow_cli.mcp.tools import gflow_list_models, task_payload
    from gflow_cli.worker.queue import QueueRepository

    pdir = _make_profile("denon")
    dropped = {
        "abra",
        "veo_3_1_fast",
        "veo_3_1_quality",
        "nano_banana_pro",
        "veo_3_1_lite_low_priority",
    }
    incomplete_real_shape = [row for row in _variant_moved_dates() if row[3] not in dropped]
    fake = _FakeRead([incomplete_real_shape])
    monkeypatch.setattr(flow_wire, "read_model_catalog", fake)
    monkeypatch.setattr(svc, "_utc_now", lambda: _T0)
    monkeypatch.setenv("GFLOW_CLI_WIRE_READS", "1")
    from gflow_cli.config import reset_settings

    reset_settings()

    res = await svc.resolve_catalog(profile="denon", settings=_settings_on(), now=_T0)
    assert res.source is CatalogSource.LIVE
    assert res.snapshot is not None and res.snapshot.listed is None
    assert len(fake.calls) == 1

    # 1. Refusals: no absent family is refused even past its static date.
    svc.check_request_models(
        pdir,
        [
            VideoModel.OMNI_FLASH,
            VideoModel.VEO_3_1_FAST,
            VideoModel.VEO_3_1_QUALITY,
            VideoModel.VEO_3_1_LITE_LOWER_PRIORITY,
            VideoModel.VEO_3_1_LITE,
            ImageModel.GEM_PIX_2,
        ],
        today=_AFTER_PRO,
    )

    # 2. Warnings: present family uses live date; absent families fall back to static (no refusal).
    lite_notice = warn_if_retiring(VideoModel.VEO_3_1_LITE, today=_AFTER_PRO, resolution=res)
    assert lite_notice is not None and lite_notice.retires_on == date(2027, 2, 1)
    assert (
        warn_if_retiring(VideoModel.VEO_3_1_LITE_LOWER_PRIORITY, today=_AFTER_PRO, resolution=res)
        is None
    )
    fast_notice = warn_if_retiring(VideoModel.VEO_3_1_FAST, today=_AFTER_PRO, resolution=res)
    assert fast_notice is not None and fast_notice.retires_on == date(2026, 12, 7)

    # 3. `gflow models` & MCP `gflow_list_models`: absent live family still offered (static),
    #    present family shows live date, and MCP reuses the cached snapshot without re-reading.
    catalog = build_catalog(res)
    mcp_catalog = await gflow_list_models(profile="denon")
    assert mcp_catalog == catalog
    assert len(fake.calls) == 1
    by_vid = {m["name"]: m for m in mcp_catalog["video"]["models"]}
    assert by_vid["veo_3_1_lite"]["retires_on"] == "2027-02-01"
    assert by_vid["veo_3_1_lite"]["retires_on_source"] == "live"
    assert by_vid["veo_3_1_lite_lower_priority"]["retires_on"] is None
    assert by_vid["veo_3_1_lite_lower_priority"]["retires_on_source"] == "static"

    # 4. MCP worker task warnings (`worker/codec.py`): live date for present, none for absent live.
    store = DataStore.open(tmp_path / "q.db")
    store.conn.execute(
        "INSERT OR IGNORE INTO profiles (name, first_seen_at) VALUES ('denon', CURRENT_TIMESTAMP)"
    )
    repo = QueueRepository(store)
    repo.enqueue_task("t-lite", "denon", "t2v", {"prompt": "x", "model": "veo-lite"})
    repo.update_task_status("t-lite", "completed")
    repo.enqueue_task("t-lp", "denon", "t2v", {"prompt": "x", "model": "veo-lite-lp"})
    repo.update_task_status("t-lp", "completed")
    assert task_payload("denon", "t-lite", store.path)["warnings"] == [
        {"type": "model_retiring", "model": "veo_3_1_lite", "retires_on": "2027-02-01"}
    ]
    assert "warnings" not in task_payload("denon", "t-lp", store.path)
    store.close()
