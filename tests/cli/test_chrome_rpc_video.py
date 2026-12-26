"""In-tab RPC image-to-video for an existing signed-in profile (``chrome-i2v --rpc``).

The browser primitives are replaced: one upload, one ``eb1hJf`` send, never a second one,
and every failure after the send warns that credits may be used.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from click.testing import CliRunner

from gflow_cli.api.transports import migrated_tab_video as tv
from gflow_cli.cli_chrome_i2v import chrome_i2v

ACCOUNT = "owner@example.com"
PROJECT_ID = "11111111-1111-4111-8111-111111111111"
PROJECT = f"https://flow.google.com/project/{PROJECT_ID}"
MEDIA = "22222222-2222-4222-8222-222222222222"
# A maseQ reply as batchexecute frames it: the new media id first.
UPLOADED = ")]}'\n\n" + json.dumps(
    [["wrb.fr", "maseQ", json.dumps([MEDIA, PROJECT_ID]), None, None, None, "generic"]]
)
# A 1x1 PNG: enough for image_dimensions and the upload MIME.
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"
)


@pytest.fixture
def frame(tmp_path: Path) -> Path:
    path = tmp_path / "frame.png"
    path.write_bytes(PNG)
    return path


def _done(workflow: str = "wf-1") -> SimpleNamespace:
    return SimpleNamespace(workflow_id=workflow, is_done=True, failure_message="")


def _patches(post: AsyncMock, poll: object) -> list[object]:
    return [
        patch.object(tv, "_mint", AsyncMock(return_value="tok")),
        patch.object(tv, "_wiz_tokens", AsyncMock(return_value={"at": "a", "bl": "", "fsid": ""})),
        patch.object(tv, "_post_rpc_in_page", post),
        patch.object(tv, "_submitted", lambda rpcid, text: _done()),
        patch.object(tv, "_poll", poll),
        patch.object(
            tv, "original_video_url", lambda text, wid: "https://storage.googleapis.com/v"
        ),
        patch.object(tv, "download_clip", AsyncMock(return_value=b"\0\0\0\x18ftypmp42")),
    ]


async def _run(frame: Path, post: AsyncMock, poll: object) -> bytes:
    patches = _patches(post, poll)
    for p in patches:
        p.start()  # type: ignore[attr-defined]
    try:
        return await tv.submit_video(object(), PROJECT_ID, "rise", frame, 60)  # type: ignore[arg-type]
    finally:
        for p in patches:
            p.stop()  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_uploads_once_submits_once_and_returns_the_clip(frame: Path) -> None:
    post = AsyncMock(side_effect=[UPLOADED, "submit-reply", "as29s-reply"])
    data = await _run(frame, post, AsyncMock(return_value=_done()))
    assert data[4:8] == b"ftyp"
    rpcids = [call.kwargs["rpcid"] for call in post.await_args_list]
    assert rpcids == ["maseQ", "eb1hJf", "as29s"]
    assert MEDIA in post.await_args_list[1].kwargs["body"]  # the uploaded frame is the start


@pytest.mark.asyncio
async def test_an_upload_without_media_id_sends_no_video(frame: Path) -> None:
    post = AsyncMock(return_value="no id here")
    with pytest.raises(ValueError, match="no video was requested"):
        await _run(frame, post, AsyncMock())
    assert [c.kwargs["rpcid"] for c in post.await_args_list] == ["maseQ"]


@pytest.mark.asyncio
async def test_a_failure_after_the_submit_warns_credits_and_never_resends(frame: Path) -> None:
    post = AsyncMock(side_effect=[UPLOADED, "submit-reply"])
    poll = AsyncMock(side_effect=RuntimeError("poll broke"))
    with pytest.raises(ValueError, match="may have used video credits"):
        await _run(frame, post, poll)
    assert [c.kwargs["rpcid"] for c in post.await_args_list].count("eb1hJf") == 1


@pytest.mark.asyncio
async def test_a_failed_clip_reports_flows_reason_with_the_warning(frame: Path) -> None:
    post = AsyncMock(side_effect=[UPLOADED, "submit-reply"])
    failed = SimpleNamespace(workflow_id="wf-1", is_done=False, failure_message="policy")
    with pytest.raises(ValueError, match="policy.*may have used video credits"):
        await _run(frame, post, AsyncMock(return_value=failed))


@pytest.mark.asyncio
async def test_clip_download_refuses_a_non_google_host_before_opening_a_tab() -> None:
    page = AsyncMock()
    with pytest.raises(ValueError, match="unexpected host"):
        await tv.download_clip(page, "https://evil.example.com/v.mp4")
    page.context.new_page.assert_not_called()


def _invoke(*args: str) -> object:
    return CliRunner().invoke(chrome_i2v, ["--project-url", PROJECT, "--account", ACCOUNT, *args])


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (("--endpoint", "http://127.0.0.1:9222", "--check"), "only together with --rpc"),
        (("--rpc", "--check"), "requires --endpoint"),
        (
            ("--rpc", "--endpoint", "http://127.0.0.1:9222", "--page-id", "1", "--check"),
            "--page-id",
        ),
        (("--rpc", "--endpoint", "http://127.0.0.1:9222", "--max-credits", "5", "--check"), "drop"),
    ],
)
def test_rpc_argument_rules(args: tuple[str, ...], message: str) -> None:
    result = _invoke(*args)
    assert result.exit_code != 0
    assert message in result.output  # type: ignore[attr-defined]


def test_rendering_needs_yes(frame: Path, tmp_path: Path) -> None:
    result = _invoke(
        "--rpc",
        "--endpoint",
        "http://127.0.0.1:9222",
        "--initial-frame",
        str(frame),
        "--prompt",
        "rise",
        "--out-file",
        str(tmp_path / "o.mp4"),
    )
    assert result.exit_code != 0
    assert "--yes" in result.output  # type: ignore[attr-defined]


def test_rendering_runs_the_in_tab_video(frame: Path, tmp_path: Path) -> None:
    out = tmp_path / "o.mp4"
    with patch("gflow_cli.chrome_rpc_video_cli.rpc_generate_video", AsyncMock()) as run:
        result = _invoke(
            "--rpc",
            "--endpoint",
            "http://127.0.0.1:9222",
            "--initial-frame",
            str(frame),
            "--prompt",
            "rise",
            "--out-file",
            str(out),
            "--yes",
            "--timeout",
            "90",
        )
    assert result.exit_code == 0, result.output  # type: ignore[attr-defined]
    assert run.await_args.kwargs["poll_timeout_s"] == 90
    assert run.await_args.kwargs["frame"] == frame
