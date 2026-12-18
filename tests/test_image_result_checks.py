"""#1534: every saved image is checked against its request; a mismatch warns, never fails."""

from __future__ import annotations

import hashlib
import io
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from rich.console import Console

from gflow_cli import image_batch, json_output
from gflow_cli.api.dto import GeneratedImage, ProjectInfo
from gflow_cli.api.image import (
    Aspect,
    GenerateImageRequest,
    ImageRef,
    describe_result_warning,
    saved_images_warnings,
)
from gflow_cli.image_batch import BatchOutcome, BatchPromptItem, render_image_batch_summary
from gflow_cli.worker import codec
from gflow_cli.worker.queue import make_checkpoint_document


def _png(width: int, height: int, size: int = 20_000) -> bytes:
    head = b"\x89PNG\r\n\x1a\n" + (13).to_bytes(4, "big") + b"IHDR"
    head += width.to_bytes(4, "big") + height.to_bytes(4, "big")
    return head + b"\0" * (size - len(head))


def _image(name: str = "m1") -> GeneratedImage:
    return GeneratedImage(
        media_name=name,
        workflow_id="w",
        seed=1,
        prompt="x",
        model_name_type=None,
        aspect_ratio="IMAGE_ASPECT_RATIO_LANDSCAPE",
        fife_url="https://example.invalid/i",
        dimensions=(1376, 768),
    )


def _check(tmp_path: Path, data: bytes, req: GenerateImageRequest, **kw: Any) -> list[str]:
    path = tmp_path / "out.png"
    path.write_bytes(data)
    return [w["type"] for w in saved_images_warnings(req, [_image()], [path], **kw)]


LANDSCAPE = GenerateImageRequest(prompt="x", aspect=Aspect.LANDSCAPE)


@pytest.mark.parametrize(
    ("aspect", "size"),
    [
        (Aspect.LANDSCAPE, (1376, 768)),  # 0.8 % off 16:9: within tolerance
        (Aspect.PORTRAIT, (768, 1376)),
        (Aspect.SQUARE, (1024, 1024)),
        (Aspect.LANDSCAPE_FOUR_THREE, (1200, 896)),
        (Aspect.PORTRAIT_THREE_FOUR, (896, 1200)),
    ],
)
def test_a_normal_result_passes_unchanged(
    tmp_path: Path, aspect: Aspect, size: tuple[int, int]
) -> None:
    data = _png(*size)
    assert _check(tmp_path, data, GenerateImageRequest(prompt="x", aspect=aspect)) == []
    assert (tmp_path / "out.png").read_bytes() == data  # never renamed, rewritten or deleted


def test_a_wrong_aspect_is_reported_with_the_decoded_size(tmp_path: Path) -> None:
    path = tmp_path / "out.png"
    path.write_bytes(_png(1024, 768))  # 4:3 for a 16:9 request: same orientation
    (warning,) = saved_images_warnings(LANDSCAPE, [_image()], [path])
    assert warning == {
        "type": "aspect_mismatch",
        "requested": "16:9",
        "width": 1024,
        "height": 768,
        "media_name": "m1",
    }
    assert path.exists()


def test_a_tiny_file_is_reported(tmp_path: Path) -> None:
    assert _check(tmp_path, _png(1376, 768, size=500), LANDSCAPE) == ["tiny_file"]


def test_an_undecodable_file_skips_only_the_aspect_rule(tmp_path: Path) -> None:
    assert _check(tmp_path, b"not an image" * 2000, LANDSCAPE) == []
    assert _check(tmp_path, b"tiny", LANDSCAPE) == ["tiny_file"]


@pytest.mark.parametrize("via", ["reference_files", "ref_paths", "local_path", "local_sha256"])
def test_a_result_identical_to_a_reference_is_reported(tmp_path: Path, via: str) -> None:
    data = _png(1376, 768)
    ref = tmp_path / "ref.png"
    ref.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    kw: dict[str, Any] = {}
    req = LANDSCAPE
    if via == "reference_files":
        kw["reference_files"] = [ref]
    elif via == "ref_paths":
        req = GenerateImageRequest(prompt="x", aspect=Aspect.LANDSCAPE, ref_paths=(ref,))
    else:
        image_ref = ImageRef(name="r", local_path=str(ref), local_sha256=digest)
        if via == "local_sha256":
            ref.unlink()  # the recorded digest alone is enough
        req = GenerateImageRequest(prompt="x", aspect=Aspect.LANDSCAPE, refs=(image_ref,))
    assert _check(tmp_path, data, req, **kw) == ["echoed_reference"]


def test_a_different_reference_and_a_missing_one_are_not_echoes(tmp_path: Path) -> None:
    ref = tmp_path / "ref.png"
    ref.write_bytes(_png(1024, 1024))
    files = [ref, tmp_path / "gone.png"]
    assert _check(tmp_path, _png(1376, 768), LANDSCAPE, reference_files=files) == []


def test_cloud_and_unreadable_targets_are_skipped(tmp_path: Path) -> None:
    paths = [Path("gs://bucket/out.png"), tmp_path / "missing.png"]
    assert saved_images_warnings(LANDSCAPE, [_image(), _image("m2")], paths) == []


def test_only_the_saved_prefix_of_a_partial_result_is_checked(tmp_path: Path) -> None:
    path = tmp_path / "a.png"
    path.write_bytes(b"tiny")
    found = saved_images_warnings(LANDSCAPE, [_image("m1"), _image("m2")], [path])
    assert [w["media_name"] for w in found] == ["m1"]


@pytest.mark.parametrize(
    ("warning", "text"),
    [
        (
            {"type": "aspect_mismatch", "requested": "16:9", "width": 4, "height": 3},
            "is 4x3, not the requested 16:9",
        ),
        ({"type": "echoed_reference"}, "byte-identical to a reference image"),
        ({"type": "tiny_file", "bytes": 12}, "only 12 bytes"),
        (
            ProjectInfo("p", "Flow default", title_unconfirmed=True).title_warnings()[0],
            "Flow did not confirm the requested title; the project is saved as 'Flow default'.",
        ),
    ],
)
def test_each_warning_has_a_console_line(warning: dict[str, Any], text: str) -> None:
    assert text in describe_result_warning({**warning, "media_name": "m1"})


# --- the CLI door: --json -------------------------------------------------------------


def test_json_result_lists_the_check_warnings_beside_images_missing() -> None:
    found = [{"type": "tiny_file", "bytes": 1, "min_bytes": 8192, "media_name": "m1"}]
    payload = json_output.image_result(
        command="image t2i",
        project_id="p",
        model="NARWHAL",
        images=[_image()],
        saved_paths=[Path("a.png")],
        requested=2,
        warnings=found,
    )
    assert [w["type"] for w in payload["warnings"]] == ["images_missing", "tiny_file"]


def test_json_result_without_warnings_has_no_warnings_key() -> None:
    payload = json_output.image_result(
        command="image t2i",
        project_id="p",
        model="NARWHAL",
        images=[_image()],
        saved_paths=[Path("a.png")],
        requested=1,
        warnings=[],
    )
    assert "warnings" not in payload


# --- the MCP door: the worker's checkpoint -> task_warnings ---------------------------


def test_the_checkpoint_carries_the_result_warnings() -> None:
    found = [{"type": "echoed_reference", "media_name": "m1"}]
    doc = make_checkpoint_document(
        claimant="c", phase="completed", may_have_spent=True, project_id="p", result_warnings=found
    )
    assert doc["result_warnings"] == found
    bare = make_checkpoint_document(claimant="c", phase="x", may_have_spent=False, project_id=None)
    assert "result_warnings" not in bare


@pytest.mark.parametrize(
    ("checkpoint", "types"),
    [
        ({"media_ids": ["m1"], "result_warnings": [{"type": "tiny_file"}]}, ["tiny_file"]),
        ({"media_ids": ["m1"]}, []),
        ({"media_ids": ["m1"], "result_warnings": "hand-edited"}, []),
        ({"media_ids": ["m1"], "result_warnings": ["not a dict"]}, []),
    ],
)
def test_mcp_task_warnings_report_the_result_checks(checkpoint: Any, types: list[str]) -> None:
    task: Any = SimpleNamespace(task_type="t2i", payload={"count": 1}, checkpoint=checkpoint)
    assert [w["type"] for w in codec.task_warnings(task).get("warnings", [])] == types


# --- batch / gflow run: the summary table ----------------------------------------------


def test_batch_summary_shows_a_row_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    out = io.StringIO()
    monkeypatch.setattr(image_batch, "console", Console(file=out, width=300))
    item = BatchPromptItem(index=0, text="x", aspect_ratio="16:9", model="nano2")
    outcome = BatchOutcome(
        index=0,
        prompt=item,
        status="ok",
        saved_paths=[Path("0.png")],
        warnings=[{"type": "echoed_reference", "media_name": "m1"}],
    )
    assert render_image_batch_summary([outcome], title="t") == 0
    assert "byte-identical to a reference image" in out.getvalue()


# --- both doors, end to end with a fake client -----------------------------------------

PORTRAIT_PNG = _png(768, 1376)  # the default 9:16 request, a normal size


def _writing_client(make: Any, data: bytes, **kw: Any) -> Any:
    from unittest.mock import AsyncMock

    from tests.test_image_download_failure_records import PROJECT, ProjectInfo

    client = make(**kw)
    client.create_project = AsyncMock(return_value=ProjectInfo(project_id=PROJECT, title="t"))
    client.transport.last_image_route = "migrated"
    client.upload_reference_in_place = AsyncMock(return_value=None)

    async def _download(_img: GeneratedImage, target: Path, **_kwargs: Any) -> Path:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return target

    client.download_image = AsyncMock(side_effect=_download)
    return client


@pytest.mark.parametrize(("data", "types"), [(PORTRAIT_PNG, None), (b"\x89PNG", ["tiny_file"])])
def test_cli_t2i_json_reports_the_checks(tmp_path: Path, data: bytes, types: Any) -> None:
    import json

    from tests.cli.test_cli_image import _make_t2i_client
    from tests.test_image_download_failure_records import _invoke

    client = _writing_client(_make_t2i_client, data)
    result = _invoke(
        ["image", "t2i", "a cat", "--out", str(tmp_path / "o"), "--json"], client, tmp_path
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert [w["type"] for w in payload.get("warnings", [])] == (types or [])


def test_cli_i2i_console_reports_an_echoed_local_reference(tmp_path: Path) -> None:
    from tests.cli.test_cli_image import _make_i2i_client
    from tests.test_image_download_failure_records import _invoke

    ref = tmp_path / "ref.png"
    ref.write_bytes(PORTRAIT_PNG)
    client = _writing_client(_make_i2i_client, PORTRAIT_PNG)
    args = ["image", "i2i", "blue", "--ref", str(ref), "--out", str(tmp_path / "o")]
    result = _invoke(args, client, tmp_path)
    assert result.exit_code == 0, result.output
    assert "byte-identical to a reference image" in result.stdout


@pytest.mark.parametrize(("data", "types"), [(PORTRAIT_PNG, []), (b"\x89PNG", ["tiny_file"])])
def test_mcp_generate_image_reports_the_checks(
    tmp_path: Path, data: bytes, types: list[str]
) -> None:
    from gflow_cli.data.store import DataStore
    from gflow_cli.mcp.tools import task_payload
    from tests.test_image_download_failure_records import _image, _mcp_generate, _worker_client

    with DataStore.open(tmp_path / "worker.db") as store:
        store.conn.execute(
            "INSERT INTO profiles(name, profile_dir, first_seen_at) "
            "VALUES ('default', 'C:/profiles/default', '2026-06-24T00:00:00Z')"
        )
        store.conn.commit()
        client = _worker_client([_image("w1")], fail_from=1)
        written = _writing_client(lambda: client, data)
        reply = _mcp_generate(store, tmp_path, written, out_file="cat.png", aspect="9:16")
        assert reply["status"] == "completed", reply
        for door in (reply, task_payload("default", reply["task_id"], store.path)):
            assert [w["type"] for w in door.get("warnings", [])] == types


# --- review follow-ups: tolerance, never fail the run, batch reference wiring ----------


@pytest.mark.parametrize(
    ("aspect", "size", "warned"),
    [
        (Aspect.LANDSCAPE, (1376, 768), False),  # 0.8 % off 16:9: known Flow size
        (Aspect.SQUARE, (1050, 1000), False),  # exact +5 % boundary: within tolerance
        (Aspect.SQUARE, (950, 1000), False),  # exact -5 % boundary: within tolerance
        (Aspect.SQUARE, (1051, 1000), True),  # 5.1 % off 1:1: just over tolerance
        (Aspect.SQUARE, (949, 1000), True),  # -5.1 % off 1:1: just over tolerance
        (Aspect.PORTRAIT_FOUR_FIVE, (896, 1152), False),  # 2.8 % off 4:5: within 5 %
        (Aspect.PORTRAIT_FOUR_FIVE, (896, 1200), True),  # 3:4 for a 4:5 request (~6.7 % off)
        (Aspect.PORTRAIT_THREE_FOUR, (1080, 1350), True),  # 4:5 for a 3:4 request (~6.7 % off)
        (Aspect.LANDSCAPE_FIVE_FOUR, (1200, 896), True),  # 4:3 for a 5:4 request (~7.1 % off)
        (Aspect.LANDSCAPE_FOUR_THREE, (1250, 1000), True),  # 5:4 for a 4:3 request (~6.25 % off)
        (Aspect.LANDSCAPE, (1024, 768), True),  # a 4:3 file for 16:9 is 25 % off
    ],
)
def test_the_tolerance_is_five_percent(
    tmp_path: Path, aspect: Aspect, size: tuple[int, int], warned: bool
) -> None:
    req = GenerateImageRequest(prompt="x", aspect=aspect)
    assert _check(tmp_path, _png(*size), req) == (["aspect_mismatch"] if warned else [])


def test_a_check_that_raises_never_fails_the_run(tmp_path: Path) -> None:
    from structlog.testing import capture_logs

    class Boom(type(tmp_path)):  # type: ignore[misc]
        def read_bytes(self) -> bytes:
            raise RuntimeError("unexpected")

    with capture_logs() as logs:
        found = _check(tmp_path, _png(1376, 768), LANDSCAPE, reference_files=[Boom(tmp_path)])
    assert found == []
    (event,) = [e for e in logs if e["event"] == "image.result_check_failed"]
    assert event["error_class"] == "RuntimeError"
    assert event["log_level"] == "warning"


def test_gflow_run_rows_report_an_echoed_reference(tmp_path: Path) -> None:
    """A local-file ref and a ``batch:N`` parent both reach the echo check."""
    import asyncio

    from gflow_cli.image_batch import run_image_batch
    from tests.test_batch_outcomes import FakeClient

    data = _png(1024, 1024)
    ref = tmp_path / "ref.png"
    ref.write_bytes(data)

    class Echo(FakeClient):
        async def upload_reference(self, project_id: str, path: Path) -> ImageRef:
            return ImageRef(name="up-1", display_name="ref", in_project=True)

        async def download_image(self, img: GeneratedImage, target: Path) -> Path:
            target.write_bytes(data)  # every result echoes the same bytes
            return target

    rows = (
        BatchPromptItem(text="a", index=0, aspect_ratio="1:1"),
        BatchPromptItem(text="b", index=1, aspect_ratio="1:1", ref="batch:0"),
        BatchPromptItem(text="c", index=2, aspect_ratio="1:1", ref=str(ref)),
    )
    outcomes = asyncio.run(
        run_image_batch(
            profile_dir=tmp_path,
            transport=None,
            prompts=rows,
            output_dir=tmp_path / "out",
            continue_on_error=True,
            project_title="t",
            client_factory=lambda **_: Echo(fail_generate=set(), fail_download=set()),
            jitter_range=(0, 0),
            _command="run",
        )
    )
    types = {o.index: [w["type"] for w in o.warnings] for o in outcomes}
    assert types == {0: [], 1: ["echoed_reference"], 2: ["echoed_reference"]}


def test_a_manifest_batch_row_carries_its_check_warnings(tmp_path: Path) -> None:
    import asyncio

    from gflow_cli.api.dto import BatchSubmissionResult
    from gflow_cli.image_batch import _process_ok_row  # pyright: ignore[reportPrivateUsage]
    from tests.test_batch_outcomes import FakeClient

    client = FakeClient(fail_generate=set(), fail_download=set())  # writes 4 bytes
    result = BatchSubmissionResult(
        status="ok", project_id="p", prompt_idx=0, prompt_hash="h", images=(_image(),)
    )
    outcome = asyncio.run(
        _process_ok_row(
            client=client,
            item=BatchPromptItem(text="x", index=0, aspect_ratio="16:9"),
            result=result,
            output_dir=tmp_path,
            profile_name=None,
            profile_dir=None,
            recorder=None,
        )
    )
    assert [w["type"] for w in outcome.warnings] == ["tiny_file"]
