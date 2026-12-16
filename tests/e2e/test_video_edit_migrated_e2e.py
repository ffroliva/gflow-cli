"""E2E: ``gflow video edit`` (video-to-video, ``jIps6``) on flow.google.com.

Includes $0 ``e2e_auth`` checks and paid ``e2e_video`` runs:

* the zero cap through CLI and MCP — ``--max-credits 0`` on an existing clip or local file
  with ``--count 2`` refuses (exit 45, ``charged: no``) before any submit click;
* the request contract, at $0, on clip editor, local file, and local file ``--count 2`` — the
  checked ``jIps6`` must target the source's workflow, carry an Omni edit model key and the
  uploaded reference ids, and is then aborted before Flow sees it;
* unported existing-clip forms, through the CLI — ``--ref`` (exit 11) and ``--count 2``
  (exit 36) with a media id refuse with ``charged: no`` before any browser work;
* ``e2e_video`` (SPENDS VEO CREDITS, opt in with ``GFLOW_CLI_E2E_RUN_VIDEO=1`` and only with
  the account owner's consent): single-clip CLI edit plus live CLI and MCP ``--count 2`` edits
  writing numbered mp4 clips and cataloguing results.

Belt and braces: a context-level route aborts every ``jIps6`` for the whole of each $0 test,
so even a fall-through in the driver cannot bill.

Env: ``GFLOW_CLI_E2E_PROFILE`` (profile served flow.google.com), ``GFLOW_CLI_E2E_PROJECT``,
``GFLOW_CLI_E2E_EXTEND_MEDIA`` (a finished video in that project; the extend tests use the
same clip).
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import pytest

from gflow_cli.api.transports import migrated_composer
from gflow_cli.api.transports import migrated_extend as mx
from gflow_cli.api.transports import migrated_video_edit as ve
from gflow_cli.api.transports._mc_common import DIRECT_COMMAND_CHANNEL_FRAGMENT
from gflow_cli.api.transports._mc_direct_command import is_direct_command_surface
from gflow_cli.api.transports.migrated_composer import MigratedComposer
from gflow_cli.api.transports.ui_automation import UiAutomationTransport
from gflow_cli.api.video import EditVideoRequest
from gflow_cli.config import reset_settings
from gflow_cli.errors import GFlowError

from .test_video_extend_migrated_e2e import _ids, _ref_png, _source_clip_file

pytestmark = pytest.mark.e2e

_PROMPT = "make it a snowy winter evening, same framing"
#: The page mints its own reCAPTCHA token before ``jIps6``; the observer caps the wait anyway.
_SUBMIT_WAIT_S = 60.0


def _decoded_edits(request: Any) -> list[Any]:
    body = migrated_composer.request_body(request)
    return mx._decode_rpc_frames(ve.EDIT_SUBMIT_RPC, body)  # noqa: SLF001


async def _live_page(
    profile: Path, captured: list[Any], attempted: list[str] | None = None
) -> tuple[UiAutomationTransport, Any]:
    """A live page whose context aborts (and records) every ``jIps6``, checked or not.

    ``attempted`` also records each ``jIps6`` the page *sends*, from the request event,
    which fires before any route: one the driver's own page route aborts (the pre-submit
    hold, the request check) never reaches the context route, and would otherwise be
    indistinguishable from no submit at all.
    """

    async def block_edit(route: Any, request: Any) -> None:
        edits = _decoded_edits(request)
        if edits:
            captured.extend(edits)
            await route.abort()
            return
        await route.fallback()

    async def block_webchannel(route: Any, request: Any) -> None:
        await route.abort()  # first: nothing below may leave the send unaborted
        # Only an agent-centric send counts, so a classic run that lost its jIps6 cannot skip.
        if (
            attempted is not None
            and request.method != "GET"
            and await is_direct_command_surface(request.frame.page)
        ):
            attempted.append("webchannel")

    transport = UiAutomationTransport()
    await transport.setup(profile)
    page = transport._page  # noqa: SLF001 - the e2e reads the live page
    assert page is not None
    await page.context.route("**/batchexecute*", block_edit)
    await page.context.route(f"**{DIRECT_COMMAND_CHANNEL_FRAGMENT}**", block_webchannel)
    if attempted is not None:
        page.on(
            "request",
            lambda request: attempted.extend(ve.EDIT_SUBMIT_RPC for _ in _decoded_edits(request)),
        )
    return transport, page


def _paid_cap() -> int:
    """The most a paid test may spend; Flow's higher quote is refused before submit."""
    return int(os.environ.get("GFLOW_CLI_E2E_MAX_CREDITS", "60"))


def _isolate(e2e_env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    """The real authenticated home, with this test's own catalog and output directory."""
    for key in ("GFLOW_CLI_DB_PATH", "GFLOW_CLI_OUTPUT_DIR"):
        monkeypatch.setenv(key, e2e_env[key])
    monkeypatch.delenv("GFLOW_CLI_FLOW_HOST", raising=False)
    monkeypatch.delenv("GFLOW_CLI_MAX_CREDITS", raising=False)
    reset_settings()


@pytest.mark.e2e_auth
def test_e2e_cli_edit_with_a_zero_cap_is_exit_45_and_nothing_is_submitted(
    e2e_env: dict[str, str],
) -> None:
    from .test_image_uuid_ref_e2e import _events, _run_gflow

    project, media = _ids()
    proc = _run_gflow(
        ["video", "edit", media, _PROMPT, "--project", project, "--max-credits", "0", "--json"],
        e2e_env,
    )
    assert proc.returncode == 45, proc.stderr[-800:]
    error = json.loads(proc.stdout)["error"]
    assert error["charged"] == "no", error
    assert re.search(r"Flow quoted [1-9]\d* credits", error["detail"]), error
    assert "migrated.submit_clicked" not in _events(proc.stderr)


@pytest.mark.asyncio
@pytest.mark.e2e_auth
async def test_e2e_mcp_edit_with_a_zero_cap_is_refused_before_any_submit(
    e2e_env: dict[str, str], e2e_profile_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del e2e_profile_dir  # selects the real authenticated gflow home
    from gflow_cli.mcp import video_edit_tools

    project, media = _ids()
    _isolate(e2e_env, monkeypatch)
    submits: list[Any] = []

    async def never_submit(_self: Any, _page: Any, **kwargs: Any) -> Any:
        submits.append(kwargs)
        raise AssertionError("the zero cap must refuse before the submit is clicked")

    monkeypatch.setattr(MigratedComposer, "submit_and_observe", never_submit)
    result = await video_edit_tools.gflow_edit_video(
        source=media,
        prompt=_PROMPT,
        project=project,
        max_credits=0,
        profile=e2e_env["GFLOW_CLI_PROFILE"],
        wait=True,
    )

    assert result["status"] == "failed", result
    assert result["error"]["exit_code"] == 45, result
    assert result["error"]["charged"] == "no", result
    assert re.search(r"Flow quoted [1-9]\d* credits", result["error"]["detail"]), result
    assert submits == []


@pytest.mark.asyncio
@pytest.mark.e2e_auth
@pytest.mark.parametrize("source", ["clip_editor_no_ref", "local_file"])
async def test_e2e_edit_request_targets_the_source_and_carries_the_ref_at_zero_cost(
    source: str, e2e_profile_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, media = _ids()
    monkeypatch.delenv("GFLOW_CLI_FLOW_HOST", raising=False)
    reset_settings()
    ref = _ref_png(tmp_path / "ref.png")
    if source == "local_file":
        clip = await _source_clip_file(e2e_profile_dir, tmp_path / "source.mp4")
        request = EditVideoRequest(prompt=_PROMPT, source_video=clip, reference_images=(ref,))
    else:
        request = EditVideoRequest(prompt=_PROMPT, source_media_id=media)

    seen: dict[str, Any] = {"workflow": None, "refs": []}
    real_require, real_upload_mention = ve.require_video_source, ve.upload_video_for_mention
    real_upload = MigratedComposer.upload

    def spy_require(clip: Any, **kw: Any) -> str:
        seen["workflow"] = real_require(clip, **kw)
        return seen["workflow"]

    async def spy_upload_mention(*args: Any, **kw: Any) -> Any:
        uploaded = await real_upload_mention(*args, **kw)
        seen["workflow"] = uploaded.workflow_id
        return uploaded

    async def spy_upload(self: Any, *args: Any, **kw: Any) -> Any:
        ref_id, name = await real_upload(self, *args, **kw)
        seen["refs"].append(ref_id)
        return ref_id, name

    monkeypatch.setattr(ve, "require_video_source", spy_require)
    monkeypatch.setattr(ve, "upload_video_for_mention", spy_upload_mention)
    monkeypatch.setattr(MigratedComposer, "upload", spy_upload)
    captured: list[Any] = []
    attempted: list[str] = []
    transport, page = await _live_page(e2e_profile_dir, captured, attempted)
    try:
        with pytest.raises(GFlowError) as raised:  # the aborted submit never gets a reply
            await ve.run_video_edit(
                page,
                request,
                project_id=project,
                save=lambda *_a, **_k: None,  # type: ignore[arg-type, return-value]
                poll_timeout_s=_SUBMIT_WAIT_S,
                download=False,
                on_started=None,
            )
    finally:
        await transport.teardown()

    # Exactly one jIps6 left the page, and the production check let it through: it targets
    # the source's workflow, carries an Omni edit key and exactly the uploaded reference.
    if "webchannel" in attempted and "jIps6" not in attempted and not captured:
        pytest.skip(
            "direct_command composer submits over WebChannel instead of jIps6 (aborted at $0)"
        )
    outcome = (type(raised.value).__name__, raised.value.detail, attempted)
    assert len(captured) == 1, outcome
    entry = ve._at(captured[0], 0, 0)  # noqa: SLF001
    assert ve._at(entry, 0, 1) == seen["workflow"], (entry, seen)  # noqa: SLF001
    assert "_edit" in str(ve._at(entry, 2)), entry  # noqa: SLF001
    assert mx._extract_reference_ids(entry) == list(seen["refs"]), (entry, seen)  # noqa: SLF001
    assert len(seen["refs"]) == (1 if source == "local_file" else 0), seen


@pytest.mark.e2e_auth
def test_e2e_cli_references_with_an_existing_clip_are_refused_before_any_browser(
    e2e_env: dict[str, str], tmp_path: Path
) -> None:
    """$0: exit 11, charged no; no browser event, so nothing was uploaded or created."""
    from .test_image_uuid_ref_e2e import _events, _run_gflow

    project, media = _ids()
    ref = _ref_png(tmp_path / "ref.png")
    proc = _run_gflow(
        ["video", "edit", media, _PROMPT, "--project", project, "--ref", str(ref), "--json"],
        e2e_env,
    )
    assert proc.returncode == 11, proc.stderr[-800:]
    error = json.loads(proc.stdout)["error"]
    assert error["charged"] == "no", error
    assert "not ported" in error["detail"], error
    assert not [e for e in _events(proc.stderr) if e.startswith("migrated.")], proc.stderr[-800:]


@pytest.mark.e2e_video
def test_e2e_one_paid_edit_of_a_project_clip(e2e_env: dict[str, str]) -> None:
    """SPENDS VEO CREDITS. One edit of the project clip through the CLI; the output is an mp4
    and the catalog lists it."""
    if os.environ.get("GFLOW_CLI_E2E_RUN_VIDEO") != "1":
        pytest.skip("spends Veo credits — set GFLOW_CLI_E2E_RUN_VIDEO=1 (owner consent)")
    from gflow_cli.data.repository import DataRepository
    from gflow_cli.data.store import DataStore

    from .test_image_uuid_ref_e2e import _run_gflow

    project, media = _ids()
    # Capped, so the price tooltip is open when submit is clicked.
    proc = _run_gflow(
        [
            "video",
            "edit",
            media,
            _PROMPT,
            "--project",
            project,
            "--max-credits",
            str(_paid_cap()),
            "--json",
        ],
        e2e_env,
    )
    assert proc.returncode == 0, proc.stderr[-800:]
    payload = json.loads(proc.stdout)
    assert Path(payload["local_path"]).read_bytes()[4:8] == b"ftyp", payload
    # Flow keeps the source's id, so the edit must not take the source clip's file name.
    assert payload["media_id"] == media, payload
    assert Path(payload["local_path"]).stem.startswith(f"{media}_edit-"), payload
    with DataStore.open(Path(e2e_env["GFLOW_CLI_DB_PATH"])) as store:
        row = DataRepository(store).get_asset_by_flow_media_id(
            e2e_env["GFLOW_CLI_PROFILE"], payload["media_id"]
        )
    assert row is not None, payload


@pytest.mark.asyncio
@pytest.mark.e2e_auth
async def test_e2e_local_edit_count_two_zero_cap_reads_quote_and_submits_nothing(
    e2e_profile_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """$0: bind ``x2`` in Main Composer settings and enforce live quote before submit."""
    from gflow_cli.errors import CreditCapExceededError

    project, _media = _ids()
    monkeypatch.delenv("GFLOW_CLI_FLOW_HOST", raising=False)
    reset_settings()
    clip = await _source_clip_file(e2e_profile_dir, tmp_path / "source.mp4")
    captured: list[Any] = []
    attempted: list[str] = []
    transport, page = await _live_page(e2e_profile_dir, captured, attempted)
    try:
        with pytest.raises(CreditCapExceededError) as raised:
            await ve.run_video_edit(
                page,
                EditVideoRequest(prompt=_PROMPT, source_video=clip, count=2, max_credits=0),
                project_id=project,
                save=lambda *_a, **_k: None,  # type: ignore[arg-type, return-value]
                poll_timeout_s=_SUBMIT_WAIT_S,
                download=False,
                on_started=None,
            )
    finally:
        await transport.teardown()

    assert raised.value.charged == "no"
    assert raised.value.quoted is not None and raised.value.quoted > 0
    assert attempted == []


@pytest.mark.e2e_auth
def test_e2e_cli_count_on_existing_clip_is_exit_36_before_any_browser(
    e2e_env: dict[str, str],
) -> None:
    """$0: exit 36, charged no; existing-clip count > 1 refuses before any browser event."""
    from .test_image_uuid_ref_e2e import _events, _run_gflow

    project, media = _ids()
    proc = _run_gflow(
        ["video", "edit", media, _PROMPT, "--project", project, "--count", "2", "--json"],
        e2e_env,
    )
    assert proc.returncode == 36, proc.stderr[-800:]
    error = json.loads(proc.stdout)["error"]
    assert error["charged"] == "no", error
    assert "count" in error["detail"].lower(), error
    assert not [e for e in _events(proc.stderr) if e.startswith("migrated.")], proc.stderr[-800:]


@pytest.mark.asyncio
@pytest.mark.e2e_auth
async def test_e2e_local_edit_count_two_request_contract_at_zero_cost(
    e2e_profile_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """$0: local-file ``count=2`` with ``--ref`` sends two valid ``jIps6`` edit entries."""
    project, _media = _ids()
    monkeypatch.delenv("GFLOW_CLI_FLOW_HOST", raising=False)
    reset_settings()
    ref = _ref_png(tmp_path / "ref.png")
    clip = await _source_clip_file(e2e_profile_dir, tmp_path / "source.mp4")
    request = EditVideoRequest(prompt=_PROMPT, source_video=clip, reference_images=(ref,), count=2)

    seen: dict[str, Any] = {"workflow": None, "refs": []}
    real_upload_mention = ve.upload_video_for_mention
    real_upload = MigratedComposer.upload

    async def spy_upload_mention(*args: Any, **kw: Any) -> Any:
        uploaded = await real_upload_mention(*args, **kw)
        seen["workflow"] = uploaded.workflow_id
        return uploaded

    async def spy_upload(self: Any, *args: Any, **kw: Any) -> Any:
        ref_id, name = await real_upload(self, *args, **kw)
        seen["refs"].append(ref_id)
        return ref_id, name

    monkeypatch.setattr(ve, "upload_video_for_mention", spy_upload_mention)
    monkeypatch.setattr(MigratedComposer, "upload", spy_upload)
    captured: list[Any] = []
    attempted: list[str] = []
    transport, page = await _live_page(e2e_profile_dir, captured, attempted)
    try:
        with pytest.raises(GFlowError) as raised:
            await ve.run_video_edit(
                page,
                request,
                project_id=project,
                save=lambda *_a, **_k: None,  # type: ignore[arg-type, return-value]
                poll_timeout_s=30.0,
                download=False,
                on_started=None,
            )
    finally:
        await transport.teardown()

    if "webchannel" in attempted and "jIps6" not in attempted and not captured:
        pytest.skip(
            "direct_command composer submits over WebChannel instead of jIps6 (aborted at $0)"
        )
    entries = [
        entry
        for frame in captured
        for entry in (ve._at(frame, 0) or [])  # noqa: SLF001
        if isinstance(entry, list)
    ]
    outcome = (type(raised.value).__name__, raised.value.detail, attempted)
    assert len(entries) == 2, outcome
    for entry in entries:
        assert ve._at(entry, 0, 1) == seen["workflow"], (entry, seen)  # noqa: SLF001
        assert "_edit" in str(ve._at(entry, 2)), entry  # noqa: SLF001
        assert mx._extract_reference_ids(entry) == list(seen["refs"]), (entry, seen)  # noqa: SLF001
    assert len(seen["refs"]) == 1, seen


@pytest.mark.asyncio
@pytest.mark.e2e_auth
async def test_e2e_mcp_local_edit_count_two_zero_cap_is_refused_before_any_submit(
    e2e_env: dict[str, str], e2e_profile_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """$0: MCP ``gflow_edit_video`` with ``count=2`` and ``max_credits=0`` refuses pre-submit."""
    from gflow_cli.mcp import video_edit_tools

    project, _media = _ids()
    _isolate(e2e_env, monkeypatch)
    clip = await _source_clip_file(e2e_profile_dir, tmp_path / "source.mp4")
    submits: list[Any] = []

    async def never_submit_many(_self: Any, _page: Any, **kwargs: Any) -> Any:
        submits.append(kwargs)
        raise AssertionError("the zero cap must refuse before the submit is clicked")

    monkeypatch.setattr(MigratedComposer, "submit_and_observe_many", never_submit_many)
    result = await video_edit_tools.gflow_edit_video(
        source=str(clip),
        prompt=_PROMPT,
        project=project,
        count=2,
        max_credits=0,
        profile=e2e_env["GFLOW_CLI_PROFILE"],
        wait=True,
    )

    assert result["status"] == "failed", result
    assert result["error"]["exit_code"] == 45, result
    assert result["error"]["charged"] == "no", result
    assert submits == []


@pytest.mark.e2e_video
@pytest.mark.asyncio
async def test_e2e_paid_local_edit_count_two_writes_numbered_clips(
    e2e_env: dict[str, str], e2e_profile_dir: Path, tmp_path: Path
) -> None:
    """SPENDS VEO CREDITS. Local-file ``--count 2 --out-file`` writes numbered mp4 clips."""
    if os.environ.get("GFLOW_CLI_E2E_RUN_VIDEO") != "1":
        pytest.skip("spends Veo credits — set GFLOW_CLI_E2E_RUN_VIDEO=1 (owner consent)")
    from gflow_cli.data.repository import DataRepository
    from gflow_cli.data.store import DataStore

    from .test_image_uuid_ref_e2e import _run_gflow

    project, _media = _ids()
    clip = await _source_clip_file(e2e_profile_dir, tmp_path / "source.mp4")
    out_file = tmp_path / "edited.mp4"
    proc = _run_gflow(
        [
            "video",
            "edit",
            str(clip),
            _PROMPT,
            "--project",
            project,
            "--count",
            "2",
            "--out-file",
            str(out_file),
            "--max-credits",
            str(_paid_cap()),
            "--json",
        ],
        e2e_env,
    )
    assert proc.returncode in (0, 80), proc.stderr[-800:]
    payload = json.loads(proc.stdout)
    assert payload["requested"] == 2, payload
    assert payload["returned"] == len(payload["local_paths"]), payload
    assert payload["returned"] >= 1, payload
    assert len(payload["results"]) >= 1, payload
    assert all(r["outcome"] in ("succeeded", "failed", "unknown") for r in payload["results"]), (
        payload
    )
    for idx_path in payload["local_paths"]:
        saved = Path(idx_path)
        assert saved.name.startswith("edited_") and saved.suffix == ".mp4", saved
        assert saved.read_bytes()[4:8] == b"ftyp", saved
    with DataStore.open(Path(e2e_env["GFLOW_CLI_DB_PATH"])) as store:
        repo = DataRepository(store)
        for mid in payload["media_ids"]:
            assert repo.get_asset_by_flow_media_id(e2e_env["GFLOW_CLI_PROFILE"], mid) is not None


@pytest.mark.e2e_video
@pytest.mark.asyncio
async def test_e2e_paid_mcp_local_edit_count_two_returns_results_and_numbered_files(
    e2e_env: dict[str, str], e2e_profile_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SPENDS VEO CREDITS. MCP ``gflow_edit_video`` ``count=2`` returns ordered results/files."""
    if os.environ.get("GFLOW_CLI_E2E_RUN_VIDEO") != "1":
        pytest.skip("spends Veo credits — set GFLOW_CLI_E2E_RUN_VIDEO=1 (owner consent)")
    from gflow_cli.data.repository import DataRepository
    from gflow_cli.data.store import DataStore
    from gflow_cli.mcp import video_edit_tools

    project, _media = _ids()
    _isolate(e2e_env, monkeypatch)
    clip = await _source_clip_file(e2e_profile_dir, tmp_path / "source.mp4")
    result = await video_edit_tools.gflow_edit_video(
        source=str(clip),
        prompt=_PROMPT,
        project=project,
        count=2,
        max_credits=_paid_cap(),
        out_file="mcp_edited.mp4",
        profile=e2e_env["GFLOW_CLI_PROFILE"],
        wait=True,
    )

    assert result["status"] == "completed", result
    assert result["requested"] == 2, result
    assert result["returned"] >= 1, result
    assert len(result["files"]) == result["returned"], result
    assert len(result["results"]) >= 1, result
    assert all(r["outcome"] in ("succeeded", "failed", "unknown") for r in result["results"]), (
        result
    )
    for out_path in result["files"]:
        saved = Path(out_path)
        assert saved.name.startswith("mcp_edited_") and saved.suffix == ".mp4", saved
        assert saved.read_bytes()[4:8] == b"ftyp", saved
    succeeded_ids = [
        r["media_id"]
        for r in result["results"]
        if r.get("outcome") == "succeeded" and r.get("media_id")
    ]
    assert len(succeeded_ids) == result["returned"], result
    with DataStore.open(Path(e2e_env["GFLOW_CLI_DB_PATH"])) as store:
        repo = DataRepository(store)
        for mid in succeeded_ids:
            assert repo.get_asset_by_flow_media_id(e2e_env["GFLOW_CLI_PROFILE"], mid) is not None
