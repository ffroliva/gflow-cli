"""The retirement warning at the one video chokepoint, ``FlowApiClient.generate_video`` (#1375).

Every video route reaches it: ``gflow video t2v/i2v/r2v/generate``, ``video chain``, ``movie
run`` and the MCP worker. The warning is emitted there before anything is submitted, and the
request always proceeds: the date only warns, Flow's menu decides.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from structlog.testing import capture_logs

from gflow_cli.api import _flow_generation
from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.image import GenerateImageRequest
from gflow_cli.api.image import Model as ImageModel
from gflow_cli.api.video import GenerateVideoRequest, Mode, VideoModel


class _Transport:
    """Records each call and how many ``model.retiring`` events existed when it came."""

    def __init__(self, logs: Sequence[Mapping[str, Any]]) -> None:
        self.logs = logs
        self.warnings_before_submit: list[int] = []

    async def generate_video(self, *, request: Any, project_id: str | None, **_: Any) -> Any:
        self.warnings_before_submit.append(
            sum(1 for e in self.logs if e["event"] == "model.retiring")
        )
        return MagicMock(project_id=project_id)


def _client(tmp_path: Path, logs: Sequence[Mapping[str, Any]]) -> tuple[FlowApiClient, _Transport]:
    client = FlowApiClient(profile_dir=tmp_path / "prof")
    transport = _Transport(logs)
    client.transport = transport  # type: ignore[assignment]
    return client, transport


def _today(monkeypatch: pytest.MonkeyPatch, day: date) -> None:
    monkeypatch.setattr(_flow_generation, "_today", lambda: day)


@pytest.mark.parametrize(
    ("day", "past"),
    [(date(2026, 12, 6), False), (date(2026, 12, 7), True), (date(2027, 1, 1), True)],
    ids=["before", "on-the-day", "after"],
)
async def test_a_leaving_model_warns_before_submit_and_is_never_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, day: date, past: bool
) -> None:
    _today(monkeypatch, day)
    with capture_logs() as logs:
        client, transport = _client(tmp_path, logs)
        await client.generate_video(
            req=GenerateVideoRequest(prompt="x", mode=Mode.T2V, model=VideoModel.VEO_3_1_FAST),
            project_id="p1",
        )
    events = [e for e in logs if e["event"] == "model.retiring"]
    assert [(e["model"], e["retires_on"], e["past"]) for e in events] == [
        ("veo_3_1_fast", "2026-12-07", past)
    ]
    assert events[0]["log_level"] == "warning"
    assert transport.warnings_before_submit == [1]  # warned first, then submitted


@pytest.mark.parametrize("model", [VideoModel.VEO_3_1_LITE, VideoModel.OMNI_1_2_FLASH, None])
async def test_a_model_flow_is_not_retiring_gets_no_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, model: VideoModel | None
) -> None:
    """``None`` is Flow's own default model: gflow names nothing, so it warns about nothing."""
    _today(monkeypatch, date(2026, 12, 4))
    with capture_logs() as logs:
        client, transport = _client(tmp_path, logs)
        await client.generate_video(
            req=GenerateVideoRequest(prompt="x", mode=Mode.T2V, model=model), project_id="p1"
        )
    assert not [e for e in logs if e["event"] == "model.retiring"]
    assert transport.warnings_before_submit == [0]


async def test_generation_consults_local_snapshot_without_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime

    from gflow_cli.api import flow_wire
    from gflow_cli.api.model_catalog import CatalogSnapshot, FamilySnapshot
    from gflow_cli.config import get_settings
    from gflow_cli.services import model_catalog as svc

    pdir = get_settings().profile_subdir("snap_prof")
    pdir.mkdir(parents=True, exist_ok=True)
    snap = CatalogSnapshot(
        observed_at=datetime.now(UTC).replace(microsecond=0),
        families=(
            FamilySnapshot("veo_3_1_fast", date(2026, 12, 21)),
            FamilySnapshot("veo_3_1_quality", None),
        ),
    )
    svc.save_snapshot(pdir, snap)

    async def boom(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("generate_video must never make a network catalog read")

    monkeypatch.setattr(flow_wire, "read_model_catalog", boom)
    _today(monkeypatch, date(2026, 12, 4))

    with capture_logs() as logs:
        client = FlowApiClient(profile_dir=pdir)
        client.transport = _Transport(logs)  # type: ignore[assignment]
        await client.generate_video(
            req=GenerateVideoRequest(prompt="x", mode=Mode.T2V, model=VideoModel.VEO_3_1_FAST),
            project_id="p1",
        )
        await client.generate_video(
            req=GenerateVideoRequest(prompt="x", mode=Mode.T2V, model=VideoModel.VEO_3_1_QUALITY),
            project_id="p1",
        )

    events = [e for e in logs if e["event"] == "model.retiring"]
    assert [(e["model"], e["retires_on"], e["past"]) for e in events] == [
        ("veo_3_1_fast", "2026-12-21", False)
    ]


class _ImageTransport:
    """An image transport that records how many warnings existed when it was called."""

    def __init__(self, logs: Sequence[Mapping[str, Any]]) -> None:
        self.logs = logs
        self.warnings_before_submit: list[int] = []

    def uses_page_owned_image_recaptcha(self) -> bool:
        return True

    async def generate_images(self, *, project_id: str, request: Any, **_: Any) -> list[Any]:
        self.warnings_before_submit.append(
            sum(1 for e in self.logs if e["event"] == "model.retiring")
        )
        return [MagicMock(media_name="m1", workflow_id="w1", transport=None)]


async def _image_run(
    tmp_path: Path, logs: Sequence[Mapping[str, Any]], model: ImageModel
) -> _ImageTransport:
    client = FlowApiClient(profile_dir=tmp_path / "prof")
    transport = _ImageTransport(logs)
    client.transport = transport  # type: ignore[assignment]
    await client.generate_images_batch(
        req=GenerateImageRequest(prompt="x", model=model), project_id="p1"
    )
    return transport


@pytest.mark.parametrize(("day", "past"), [(date(2026, 12, 21), False), (date(2026, 12, 22), True)])
async def test_a_retiring_image_model_warns_before_submit_and_is_never_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, day: date, past: bool
) -> None:
    _today(monkeypatch, day)
    with capture_logs() as logs:
        transport = await _image_run(tmp_path, logs, ImageModel.GEM_PIX_2)
    events = [e for e in logs if e["event"] == "model.retiring"]
    assert [(e["model"], e["retires_on"], e["past"]) for e in events] == [
        ("GEM_PIX_2", "2026-12-22", past)
    ]
    assert transport.warnings_before_submit == [1]


async def test_an_image_model_flow_is_not_retiring_gets_no_warning(tmp_path: Path) -> None:
    with capture_logs() as logs:
        transport = await _image_run(tmp_path, logs, ImageModel.NARWHAL)
    assert not [e for e in logs if e["event"] == "model.retiring"]
    assert transport.warnings_before_submit == [0]
