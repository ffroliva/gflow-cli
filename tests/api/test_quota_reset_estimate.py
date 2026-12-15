"""The quota refusal carries the estimated reset from gflow's own catalog (#2000)."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from gflow_cli.api._flow_generation import GenerationSurface
from gflow_cli.api.image import GenerateImageRequest, Model
from gflow_cli.api.submit_policy import mark_possibly_billed
from gflow_cli.config import Settings
from gflow_cli.data.models import OperationKind
from gflow_cli.errors import ModelQuotaReachedError
from gflow_cli.json_output import error_payload
from gflow_cli.mcp import openai_errors
from gflow_cli.mcp.tools import _gflow_error_dict  # pyright: ignore[reportPrivateUsage]
from gflow_cli.services.image_usage import collect_image_usage
from gflow_cli.worker.queue import _abort_record  # pyright: ignore[reportPrivateUsage]
from tests.data.test_image_usage import NB3, record


async def _refused(tmp_path: Path, settings: Settings | None = None) -> ModelQuotaReachedError:
    client = MagicMock()
    client.settings = settings or Settings()
    client.profile_dir = tmp_path / "profile_a"
    client.transport.uses_page_owned_image_recaptcha.return_value = True
    client.transport.generate_images = AsyncMock(
        side_effect=ModelQuotaReachedError(detail="Flow refused the submit")
    )
    with pytest.raises(ModelQuotaReachedError) as caught:
        await GenerationSurface._drive_images_generation(  # pyright: ignore[reportPrivateUsage]
            client,
            project_id="p",
            req=GenerateImageRequest(prompt="x", model=Model.BELUGA_THINKING_MED),
            recaptcha_action="imageGeneration",
        )
    return caught.value


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "gflow.db"
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(path))
    return path


@pytest.mark.asyncio
async def test_every_envelope_carries_the_estimated_reset(db: Path, tmp_path: Path) -> None:
    record(db, "one", OperationKind.T2I, NB3, outputs=1)

    err = await _refused(tmp_path)

    (window,) = collect_image_usage("a", db)["windows"]
    for problem in (error_payload(err)["error"], _gflow_error_dict(err), _abort_record(err)):
        assert problem["resets_at"] == window["resets_at"]
    assert window["resets_at"] in err.remediation_hint
    response = openai_errors.tool_failure({"status": "error", "error": _gflow_error_dict(err)})
    assert json.loads(bytes(response.body))["error"]["resets_at"] == window["resets_at"]


@pytest.mark.asyncio
async def test_the_estimate_reads_the_catalog_the_client_records_into(
    db: Path, tmp_path: Path
) -> None:
    own = tmp_path / "client.db"
    record(own, "one", OperationKind.T2I, NB3, outputs=1)

    err = await _refused(tmp_path, Settings(db_path=own))

    (window,) = collect_image_usage("a", own)["windows"]
    assert err.resets_at == window["resets_at"]


def test_a_possibly_billed_refusal_still_names_the_estimate() -> None:
    err = ModelQuotaReachedError(detail="Flow refused the submit")
    mark_possibly_billed(err)
    err.resets_at = "2026-12-14T10:00:00+00:00"

    assert err.charged == "maybe"
    assert err.resets_at in err.remediation_hint


@pytest.mark.asyncio
async def test_no_open_window_on_this_profile_omits_the_field(db: Path, tmp_path: Path) -> None:
    record(db, "other", OperationKind.T2I, NB3, outputs=1, profile="b")

    err = await _refused(tmp_path)

    assert "resets_at" not in err.to_problem_details()


@pytest.mark.asyncio
async def test_an_unreadable_catalog_keeps_the_quota_error(db: Path, tmp_path: Path) -> None:
    db.write_bytes(b"not a database" * 100)

    err = await _refused(tmp_path)

    assert "resets_at" not in err.to_problem_details()


@pytest.mark.asyncio
async def test_quota_reset_estimate_runs_off_the_event_loop(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    loop_thread = threading.get_ident()
    seen: list[int] = []

    def _spy(profile: str, model: str, db_path: Path) -> str | None:
        seen.append(threading.get_ident())
        return "2026-12-13T00:00:00Z"

    monkeypatch.setattr("gflow_cli.api._flow_generation.quota_reset_estimate", _spy)

    err = await _refused(tmp_path)

    assert seen
    assert seen[0] != loop_thread
    assert err.resets_at == "2026-12-13T00:00:00Z"
