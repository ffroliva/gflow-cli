"""Unit tests for gflow_cli.chain — sequential last-frame I2V orchestrator (Task 1, RED).

================================================================================
run_chain SIGNATURE CONTRACT (Task 7 MUST conform to this — keep it stable)
================================================================================

    async def run_chain(
        *,
        client: FlowApiClient,                 # mocked here; async generate_video(req=...)
        links: list[ChainLinkSpec],            # ordered per-link prompts/overrides
        out_dir: Path,                         # where clips + seed frames land
        model: VideoModel,                     # MUST support i2v; else reject up front
        extractor: FrameExtractor = ...,       # (src, dst, *, offset_ms=0) -> Path
        recorder: ChainRecorder | None = None, # record_chain_link(...) BEFORE extraction
        aspect: Aspect = Aspect.PORTRAIT,
        seed_offset_ms: int = 0,
        jitter: float = 0.0,
    ) -> list[ChainLinkResult]

Behavioural contract asserted below:
  * Links run STRICTLY sequentially (concurrency=1); generate_video is awaited
    once per link in order.
  * Link 0 is T2V (no start_image); link N>0 is I2V whose ``start_image`` is the
    extracted last frame of link N-1.
  * A per-link ``WireFormatError`` (i2v silently routed to t2v backstop) ABORTS
    the chain and raises ``ChainPartialError(partial_results=[...])`` carrying the
    Paths of the links completed BEFORE the failure.
  * RECORD-BEFORE-EXTRACT: for each completed link the recorder is invoked
    (clip persisted) BEFORE the extractor runs on that clip — so a crash in the
    download->extract gap resumes at extraction, never re-generates.
  * A model chains cannot use (omni_flash — single-clip start-frame i2v
    only, refs #125) is REJECTED up front (``ModelModeIncompatibilityError``)
    before any generate_video call fires.

Types referenced (defined by Task 7 in chain.py): ``ChainLinkSpec`` (prompt +
optional model/duration/aspect override) and ``ChainLinkResult`` (carries
``local_path: Path`` + ``media_id``). The tests below are permissive about the
exact extra fields and only pin the load-bearing ones.

Until Task 7 lands ``src/gflow_cli/chain.py`` this module fails at import /
collection — that is the EXPECTED red state.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from playwright.async_api import Error as PlaywrightError

import gflow_cli.chain as chain_mod
from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.credit_cap import CreditBudget
from gflow_cli.api.dto import ProjectInfo
from gflow_cli.api.transports.migrated_composer import attach_submit_evidence
from gflow_cli.api.video import (
    Aspect,
    GenerateVideoRequest,
    Mode,
    VideoModel,
    VideoResult,
    VideoStatus,
)
from gflow_cli.chain import ChainLinkSpec, reject_unusable_links, run_chain
from gflow_cli.cli_video_reporting import _chain_json
from gflow_cli.config import Settings
from gflow_cli.diagnostics import IncidentRecorder
from gflow_cli.errors import (
    AuthExpiredError,
    ChainPartialError,
    ContentPolicyError,
    CreditCapExceededError,
    GFlowError,
    ModelModeIncompatibilityError,
    TransportTimeoutError,
    WireFormatError,
    exit_code_for,
)


# --------------------------------------------------------------------------- #
# helpers / fixtures
# --------------------------------------------------------------------------- #
def _ok_result(media_id: str, local_path: Path, quoted_credits: int | None = None) -> VideoResult:
    """A successful, downloaded VideoResult for one link."""
    return VideoResult(
        status=VideoStatus(media_id=media_id, status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
        local_path=local_path,
        project_id=f"proj-{media_id}",
        flow_operation_id=f"op-{media_id}",
        quoted_credits=quoted_credits,
    )


def _make_client(results: list[VideoResult]) -> MagicMock:
    """A mock FlowApiClient whose ``generate_video`` yields ``results`` in order.

    Each call writes its ``local_path`` to disk so a real extractor (if used)
    would have a file — but tests inject a fake extractor, so the file content
    is irrelevant; we still ``touch`` it to mimic a completed download.
    """
    client = MagicMock(name="FlowApiClient")
    results_iter = iter(results)

    async def _gen(*, req: GenerateVideoRequest, **_: Any) -> VideoResult:
        result = next(results_iter)
        if result.local_path is not None:
            result.local_path.parent.mkdir(parents=True, exist_ok=True)
            result.local_path.write_bytes(b"\x00\x00\x00\x18ftypmp42fake-clip")
        return result

    client.generate_video = AsyncMock(side_effect=_gen)
    return client


def _fake_extractor(written: list[Path]) -> Any:
    """A drop-in for ``extract_last_frame``: writes a JPEG-ish file to ``dst``
    and records the call order in ``written``."""

    def _extract(src: Path, dst: Path, *, offset_ms: int = 0) -> Path:
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(b"\xff\xd8\xff\xd9")  # minimal JPEG sentinel
        written.append(dst)
        return dst

    return _extract


def _two_link_specs() -> list[ChainLinkSpec]:
    return [
        ChainLinkSpec(prompt="a cat wakes up"),
        ChainLinkSpec(prompt="the cat stretches and walks off"),
    ]


# --------------------------------------------------------------------------- #
# tests
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_chain_deducts_credit_quote_and_marks_partial_refusal(tmp_path: Path) -> None:
    accepted: list[GenerateVideoRequest] = []

    async def generate(*, req: GenerateVideoRequest, **_: Any) -> VideoResult:
        accepted.append(req)
        if req.max_credits == 2:
            raise CreditCapExceededError(quoted=4, max_credits=2)
        return _ok_result("m0", tmp_path / "link0.mp4", quoted_credits=4)

    client = MagicMock(name="FlowApiClient")
    client.generate_video = AsyncMock(side_effect=generate)
    with pytest.raises(CreditCapExceededError) as caught:
        await run_chain(
            client=client,
            links=_two_link_specs(),
            out_dir=tmp_path,
            model=VideoModel.VEO_3_1_LITE,
            extractor=_fake_extractor([]),
            max_credits=6,
        )
    assert [req.max_credits for req in accepted] == [6, 2]
    assert caught.value.charged == "yes"
    assert caught.value.next_action == "reconcile"
    assert caught.value.completed_media_ids == ["m0"]
    assert caught.value.to_problem_details()["completed_media_ids"] == ["m0"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error_type", "raised_type"),
    [
        (TransportTimeoutError, TransportTimeoutError),
        (WireFormatError, ChainPartialError),
        (AuthExpiredError, AuthExpiredError),
        (ContentPolicyError, ContentPolicyError),
    ],
)
async def test_chain_lists_completed_and_accepted_media(
    tmp_path: Path, error_type: type[GFlowError], raised_type: type[GFlowError]
) -> None:
    error = error_type("poll failed")
    attach_submit_evidence(error, quoted_credits=None, started_ids=["m2"])
    client = MagicMock()
    client.generate_video = AsyncMock(
        side_effect=[
            _ok_result("m0", tmp_path / "0.mp4"),
            _ok_result("m1", tmp_path / "1.mp4"),
            error,
        ]
    )
    with pytest.raises(raised_type) as caught:
        await run_chain(
            client=client,
            links=[ChainLinkSpec(prompt=f"link {i}") for i in range(3)],
            out_dir=tmp_path,
            model=VideoModel.VEO_3_1_LITE,
            extractor=_fake_extractor([]),
        )
    assert caught.value.to_problem_details()["completed_media_ids"] == ["m0", "m1", "m2"]
    if raised_type is error_type:
        assert caught.value is error


@pytest.mark.parametrize("finished_links", [0, 1])
async def test_a_refused_finished_link_keeps_its_reason_and_is_not_generated_again(
    tmp_path: Path, finished_links: int
) -> None:
    """#2279: the refused link is finished in Flow, so the chain continues from its file."""
    from gflow_cli.api.transports._ui_common import refused_download

    error = refused_download(
        "https://evil.example/x",
        detail="refusing 'evil.example'",
        route="r",
        item="clip",
        media_id="m1",
    )
    attach_submit_evidence(error, quoted_credits=None, started_ids=["m1"])
    done = [_ok_result("m0", tmp_path / "0.mp4")] * finished_links
    client = MagicMock()
    client.generate_video = AsyncMock(side_effect=[*done, error])
    with pytest.raises(ChainPartialError) as caught:
        await run_chain(
            client=client,
            links=_two_link_specs(),
            out_dir=tmp_path,
            model=VideoModel.VEO_3_1_LITE,
            extractor=_fake_extractor([]),
        )
    assert exit_code_for(caught.value) == 21
    assert caught.value.to_problem_details().get("reason") == "host-not-listed"
    assert "evil.example" in caught.value.detail
    assert "is in your Flow project" in caught.value.remediation
    assert ".gflow-pending-<media_id>.mp4" in caught.value.remediation
    assert "simpler prompt" not in caught.value.remediation


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError("synthetic-private-chain-sentinel"),
        PlaywrightError("Target closed: synthetic-private-chain-sentinel"),
    ],
    ids=["runtime", "target-closed"],
)
async def test_chain_preserves_partial_result_after_raw_accepted_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    clip = tmp_path / "link0.mp4"
    budget = CreditBudget(10)
    monkeypatch.setattr(chain_mod, "CreditBudget", lambda _: budget)
    requests: list[GenerateVideoRequest] = []

    class Transport:
        async def generate_video(self, *, request: GenerateVideoRequest, **_: Any) -> VideoResult:
            requests.append(request)
            if len(requests) == 1:
                clip.write_bytes(b"fake clip")
                return _ok_result("m0", clip, quoted_credits=4)
            attach_submit_evidence(error, quoted_credits=3, started_ids=["m1"])
            raise error

    settings = Settings(home=tmp_path, incident_capture=True)
    client = FlowApiClient(profile_dir=tmp_path / "profile", settings=settings)
    client._recorder = IncidentRecorder(settings)
    client.transport = Transport()  # type: ignore[assignment]
    client.create_project = AsyncMock(return_value=ProjectInfo(project_id="project", title="p"))
    recorder = MagicMock()

    with pytest.raises(ChainPartialError) as caught:
        await run_chain(
            client=client,
            links=_two_link_specs(),
            out_dir=tmp_path,
            model=VideoModel.VEO_3_1_LITE,
            extractor=_fake_extractor([]),
            recorder=recorder,
            max_credits=10,
        )

    partial = caught.value
    assert [req.max_credits for req in requests] == [10, 6]
    assert budget.remaining == 3
    assert getattr(partial, "quoted_credits", None) == 3
    assert partial.completed_media_ids == ["m0", "m1"]
    assert partial.partial_results == [clip] and clip.is_file()
    assert partial.retryable is False
    assert partial.next_action == "reconcile"
    assert partial.incident_ref is not None
    assert partial.incident_ref is getattr(error, "incident_ref", None)
    assert "synthetic-private-chain-sentinel" not in partial.detail
    assert "m1" in partial.detail  # the console prints detail, never completed_media_ids
    envelope = partial.to_problem_details()
    assert envelope["completed_media_ids"] == ["m0", "m1"]
    assert "synthetic-private-chain-sentinel" not in repr(envelope)
    assert "--resume-from" in partial.remediation_hint
    assert exit_code_for(partial) == 21
    result = _chain_json(
        chain_id="fake-chain",
        results=[],
        partial=True,
        completed_paths=partial.partial_results,
        error=partial,
    )
    assert result["partial"] is True
    assert result["completed_paths"] == [str(clip)]
    assert result["charged"] == "maybe"
    assert result["next_action"] == "reconcile"
    assert result["completed_media_ids"] == ["m0", "m1"]
    completed, pending = [call.args[0] for call in recorder.record_chain_link.call_args_list]
    assert completed.local_path == clip
    assert pending.media_id == "m1" and not pending.local_path.exists()


@pytest.mark.asyncio
async def test_chain_persists_a_started_but_unresolved_link_for_resume(
    tmp_path: Path,
) -> None:
    from gflow_cli.errors import CreditCapExceededError

    client = MagicMock(name="FlowApiClient")
    error = CreditCapExceededError(quoted=None, max_credits=4, completed_media_ids=["orphan"])
    error.charged, error.next_action = "maybe", "reconcile"
    client.generate_video = AsyncMock(side_effect=error)
    recorder = MagicMock()

    with pytest.raises(CreditCapExceededError):
        await run_chain(
            client=client,
            links=_two_link_specs(),
            out_dir=tmp_path,
            model=VideoModel.VEO_3_1_LITE,
            recorder=recorder,
            extractor=_fake_extractor([]),
            max_credits=4,
        )

    (pending,) = recorder.record_chain_link.call_args.args
    assert pending.media_id == "orphan"
    assert pending.local_path.name == ".gflow-pending-orphan.mp4"
    assert not pending.local_path.exists()


@pytest.mark.asyncio
async def test_chain_records_completed_link_when_billed_submit_returns_no_quote(
    tmp_path: Path,
) -> None:
    from gflow_cli.errors import CreditCapExceededError

    clip = tmp_path / "m0.mp4"
    clip.write_bytes(b"mp4")
    client = MagicMock(name="FlowApiClient")
    client.generate_video = AsyncMock(
        return_value=VideoResult(
            status=VideoStatus(media_id="m0", status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
            local_path=clip,
            quoted_credits=None,
        )
    )
    recorder = MagicMock()

    with pytest.raises(CreditCapExceededError) as caught:
        await run_chain(
            client=client,
            links=_two_link_specs(),
            out_dir=tmp_path,
            model=VideoModel.VEO_3_1_LITE,
            recorder=recorder,
            extractor=_fake_extractor([tmp_path / "f0.jpg"]),
            max_credits=4,
        )

    assert caught.value.charged == "maybe"
    assert caught.value.next_action == "reconcile"
    assert caught.value.completed_media_ids == ["m0"]
    recorder.record_chain_link.assert_called_once()
    assert recorder.record_chain_link.call_args.args[0].media_id == "m0"


async def test_links_run_strictly_sequentially(tmp_path: Path) -> None:
    """generate_video is awaited exactly once per link, in link order."""
    results = [
        _ok_result("m0", tmp_path / "link0.mp4"),
        _ok_result("m1", tmp_path / "link1.mp4"),
        _ok_result("m2", tmp_path / "link2.mp4"),
    ]
    client = _make_client(results)
    specs = [
        ChainLinkSpec(prompt="p0"),
        ChainLinkSpec(prompt="p1"),
        ChainLinkSpec(prompt="p2"),
    ]

    out = await run_chain(
        client=client,
        links=specs,
        out_dir=tmp_path,
        model=VideoModel.VEO_3_1_LITE,
        extractor=_fake_extractor([]),
    )

    assert client.generate_video.await_count == 3
    assert len(out) == 3
    # The prompts went out in order.
    sent_prompts = [c.kwargs["req"].prompt for c in client.generate_video.await_args_list]
    assert sent_prompts == ["p0", "p1", "p2"]


async def test_link0_is_t2v_and_subsequent_links_chain_last_frame(tmp_path: Path) -> None:
    """Link 0 is T2V (no start_image); link N's start_image is the extracted
    last frame of link N-1 (the file the extractor wrote after link N-1)."""
    results = [
        _ok_result("m0", tmp_path / "link0.mp4"),
        _ok_result("m1", tmp_path / "link1.mp4"),
    ]
    client = _make_client(results)
    written: list[Path] = []

    await run_chain(
        client=client,
        links=_two_link_specs(),
        out_dir=tmp_path,
        model=VideoModel.VEO_3_1_LITE,
        extractor=_fake_extractor(written),
    )

    reqs = [c.kwargs["req"] for c in client.generate_video.await_args_list]
    assert len(reqs) == 2

    # Link 0: text-to-video, no seed frame.
    assert reqs[0].mode is Mode.T2V
    assert reqs[0].start_image is None

    # Link 1: image-to-video seeded by the frame the extractor produced for link 0.
    assert reqs[1].mode is Mode.I2V
    assert reqs[1].start_image is not None
    assert written, "extractor must have run on link 0 before link 1 generated"
    assert reqs[1].start_image == written[0], (
        "link 1 start_image must be the extracted last frame of link 0"
    )


async def test_record_before_extract_ordering(tmp_path: Path) -> None:
    """RECORD-BEFORE-EXTRACT: each link's clip is persisted via the recorder
    BEFORE the extractor is invoked on that clip.

    A shared ``MagicMock`` (manager) records both the recorder call and the
    extractor call, so ``mock_calls`` preserves their relative ordering.
    """
    results = [
        _ok_result("m0", tmp_path / "link0.mp4"),
        _ok_result("m1", tmp_path / "link1.mp4"),
    ]
    client = _make_client(results)

    manager = MagicMock()
    recorder = MagicMock(name="ChainRecorder")
    recorder.record_chain_link = manager.record  # funnel into the shared manager

    def _spy_extract(src: Path, dst: Path, *, offset_ms: int = 0) -> Path:
        manager.extract(src, dst)
        dst.write_bytes(b"\xff\xd8\xff\xd9")
        return dst

    await run_chain(
        client=client,
        links=_two_link_specs(),
        out_dir=tmp_path,
        model=VideoModel.VEO_3_1_LITE,
        extractor=_spy_extract,
        recorder=recorder,
    )

    # Reduce mock_calls to the ordered sequence of method names.
    order = [c[0] for c in manager.mock_calls if c[0] in ("record", "extract")]
    # For link 0: record MUST precede extract.
    assert order[0] == "record", f"expected record-before-extract, got order={order}"
    assert "extract" in order
    assert order.index("record") < order.index("extract"), (
        f"clip must be persisted before extraction; order={order}"
    )


async def test_aborts_on_wire_format_error_preserving_partial_results(tmp_path: Path) -> None:
    """A per-link WireFormatError (i2v routed to t2v backstop) aborts the chain
    and raises ChainPartialError carrying the Paths of the links completed BEFORE
    the failure. The failing link and any later links are NOT generated."""
    good = _ok_result("m0", tmp_path / "link0.mp4")
    client = MagicMock(name="FlowApiClient")
    calls = 0

    async def _gen(*, req: GenerateVideoRequest, **_: Any) -> VideoResult:
        nonlocal calls
        idx = calls
        calls += 1
        if idx == 0:
            assert good.local_path is not None
            good.local_path.write_bytes(b"\x00\x00\x00\x18ftypmp42")
            return good
        # link 1 silently routed to the text endpoint -> backstop fires.
        raise WireFormatError(
            detail="i2v_routed_to_t2v",
            discovery={"route_name": "batchAsyncGenerateVideoText"},
        )

    client.generate_video = AsyncMock(side_effect=_gen)

    specs = [
        ChainLinkSpec(prompt="p0"),
        ChainLinkSpec(prompt="p1"),
        ChainLinkSpec(prompt="p2"),
    ]

    with pytest.raises(ChainPartialError) as excinfo:
        await run_chain(
            client=client,
            links=specs,
            out_dir=tmp_path,
            model=VideoModel.VEO_3_1_LITE,
            extractor=_fake_extractor([]),
        )

    # Only the first link generated + the failing link were attempted: 2 calls.
    assert client.generate_video.await_count == 2, "must NOT generate link 2 after abort"

    partials = excinfo.value.partial_results
    assert isinstance(partials, list)
    assert len(partials) == 1, "exactly the one completed link is preserved"
    assert all(isinstance(p, Path) for p in partials)
    assert partials[0] == good.local_path


@pytest.mark.parametrize("completed", [0, 1])
async def test_a_refused_link_keeps_the_cooldown_advice(tmp_path: Path, completed: int) -> None:
    """The default hint says to resume at once: another submit on a profile Flow just flagged."""
    from gflow_cli.api.refusal import COOLDOWN_GUIDANCE, unusual_activity_refusal

    refusal = unusual_activity_refusal(
        "refused", route="test", charged="maybe", next_action="reconcile"
    )
    good = _ok_result("m0", tmp_path / "link0.mp4")
    assert good.local_path is not None
    good.local_path.write_bytes(b"\x00\x00\x00\x18ftypmp42")
    client = MagicMock(name="FlowApiClient")
    client.generate_video = AsyncMock(side_effect=[good][:completed] + [refusal])

    with pytest.raises(ChainPartialError) as excinfo:
        await run_chain(
            client=client,
            links=[ChainLinkSpec(prompt="p0"), ChainLinkSpec(prompt="p1")],
            out_dir=tmp_path,
            model=VideoModel.VEO_3_1_LITE,
            extractor=_fake_extractor([]),
        )

    assert COOLDOWN_GUIDANCE in excinfo.value.remediation
    assert excinfo.value.retryable is False
    assert ("--resume-from" in excinfo.value.remediation) is bool(completed)


@pytest.mark.parametrize("model", [VideoModel.OMNI_FLASH, VideoModel.OMNI_1_2_FLASH])
async def test_rejects_non_interpolation_model_up_front(tmp_path: Path, model: VideoModel) -> None:
    """omni_flash is rejected for chains BEFORE any spend (single-clip
    start-frame i2v only, refs #125): ModelModeIncompatibilityError, and
    generate_video is never awaited."""
    client = _make_client([])

    with pytest.raises(ModelModeIncompatibilityError):
        await run_chain(
            client=client,
            links=_two_link_specs(),
            out_dir=tmp_path,
            model=model,
            extractor=_fake_extractor([]),
        )

    client.generate_video.assert_not_awaited()


async def test_rejects_invalid_per_link_duration_up_front(tmp_path: Path) -> None:
    links = [ChainLinkSpec(prompt="a cat wakes up", duration=5)]

    with pytest.raises(ModelModeIncompatibilityError, match="unsupported|invalid"):
        reject_unusable_links(model=VideoModel.VEO_3_1_LITE, links=links)


async def test_rejects_per_link_duration_up_front(tmp_path: Path) -> None:
    """#634: duration 10 is rejected BEFORE any spend.

    10s and longer need an Omni model, and chains reject both Omni models outright.
    So any chain link with duration=10 is unsatisfiable by construction.
    """
    client = _make_client([_ok_result("m0", tmp_path / "link0.mp4")])
    links = [
        ChainLinkSpec(prompt="a cat wakes up"),
        ChainLinkSpec(prompt="the cat stretches", duration=10),
    ]

    with pytest.raises(ModelModeIncompatibilityError) as excinfo:
        await run_chain(
            client=client,
            links=links,
            out_dir=tmp_path,
            model=VideoModel.VEO_3_1_LITE,
            extractor=_fake_extractor([tmp_path / "link0_lastframe.jpg"]),
        )

    msg = str(excinfo.value)
    assert "duration" in msg.lower()
    assert "links[1]" in msg, "names the offending link index"
    client.generate_video.assert_not_awaited()


@pytest.mark.parametrize("model", [VideoModel.OMNI_FLASH, VideoModel.OMNI_1_2_FLASH])
async def test_rejects_per_link_omni_flash_override_up_front(
    tmp_path: Path, model: VideoModel
) -> None:
    """#634: a per-LINK ``model`` override of omni_flash is rejected too.

    ``run_chain`` only ever tested the chain-level ``model``, but
    ``_build_link_request`` prefers ``spec.model`` when set — so a manifest line
    carrying ``"model": "omni-flash"`` walked straight past the up-front
    rejection and into a generation the chain invariant forbids.
    """
    # Link 0 is given a WORKING result on purpose: without the guard it renders
    # and bills before link 1 dies, which is precisely the mid-spend failure.
    client = _make_client([_ok_result("m0", tmp_path / "link0.mp4")])
    links = [
        ChainLinkSpec(prompt="a cat wakes up"),
        ChainLinkSpec(prompt="the cat stretches", model=model),
    ]

    with pytest.raises(ModelModeIncompatibilityError) as excinfo:
        await run_chain(
            client=client,
            links=links,
            out_dir=tmp_path,
            model=VideoModel.VEO_3_1_LITE,
            extractor=_fake_extractor([tmp_path / "link0_lastframe.jpg"]),
        )

    assert "omni" in str(excinfo.value).lower()
    client.generate_video.assert_not_awaited()


async def test_per_link_veo_model_override_still_allowed(tmp_path: Path) -> None:
    """Negative control for the two guards above: a per-link override of a
    NON-omni model with no duration is still accepted and still generates.

    Without this, "reject per-link overrides" could quietly grow into "reject
    all per-link models" and no test would notice.
    """
    results = [
        _ok_result("m0", tmp_path / "link0.mp4"),
        _ok_result("m1", tmp_path / "link1.mp4"),
    ]
    client = _make_client(results)
    links = [
        ChainLinkSpec(prompt="a cat wakes up"),
        ChainLinkSpec(prompt="the cat stretches", model=VideoModel.VEO_3_1_FAST, duration=8),
    ]

    out = await run_chain(
        client=client,
        links=links,
        out_dir=tmp_path,
        model=VideoModel.VEO_3_1_LITE,
        extractor=_fake_extractor([tmp_path / "link0_lastframe.jpg"]),
    )

    assert len(out) == 2
    assert client.generate_video.await_count == 2
    # The override must actually REACH the request. Asserting only the await
    # count would pass an implementation that silently dropped spec.model.
    link1_req = client.generate_video.await_args_list[1].kwargs["req"]
    assert link1_req.model is VideoModel.VEO_3_1_FAST
    assert link1_req.duration == 8
    link0_req = client.generate_video.await_args_list[0].kwargs["req"]
    assert link0_req.model is VideoModel.VEO_3_1_LITE, "link 0 inherits the chain default"


async def test_per_link_recording_hooks_threaded_with_own_request(tmp_path: Path) -> None:
    """run_chain forwards the per-link ``on_started`` into generate_video and
    calls ``on_link_completed`` once per link — each with that link's OWN request
    (link 0 T2V, link 1 I2V). This is the catalog-persistence wiring the CLI uses
    to record every chain link in the ``videos`` table (parity with t2v/i2v).
    """
    results = [
        _ok_result("m0", tmp_path / "link0.mp4"),
        _ok_result("m1", tmp_path / "link1.mp4"),
    ]
    client = _make_client(results)

    # on_link_started is a factory: given the link's request, it returns the
    # ``on_started`` callback forwarded into generate_video. Track which request
    # each factory call saw and return a distinct sentinel per link.
    started_requests: list[GenerateVideoRequest] = []
    sentinels: dict[int, Any] = {}

    def _on_link_started(request: GenerateVideoRequest) -> Any:
        idx = len(started_requests)
        started_requests.append(request)
        sentinel = object()
        sentinels[idx] = sentinel
        return sentinel

    completed: list[tuple[GenerateVideoRequest, VideoResult]] = []

    def _on_link_completed(request: GenerateVideoRequest, result: VideoResult) -> None:
        completed.append((request, result))

    await run_chain(
        client=client,
        links=_two_link_specs(),
        out_dir=tmp_path,
        model=VideoModel.VEO_3_1_LITE,
        extractor=_fake_extractor([]),
        on_link_started=_on_link_started,
        on_link_completed=_on_link_completed,
    )

    # The factory ran once per link, with that link's own request (correct mode).
    assert len(started_requests) == 2
    assert started_requests[0].mode is Mode.T2V
    assert started_requests[1].mode is Mode.I2V

    # generate_video received each link's on_started sentinel (per-link, in order).
    forwarded = [c.kwargs.get("on_started") for c in client.generate_video.await_args_list]
    assert forwarded == [sentinels[0], sentinels[1]]

    # on_link_completed fired once per link, with the SAME per-link request that
    # was sent to generate_video and the matching result.
    assert len(completed) == 2
    sent_reqs = [c.kwargs["req"] for c in client.generate_video.await_args_list]
    assert completed[0][0] is sent_reqs[0]
    assert completed[1][0] is sent_reqs[1]
    assert completed[0][1] is results[0]
    assert completed[1][1] is results[1]


async def test_aspect_propagates_to_every_link(tmp_path: Path) -> None:
    """The chain-level aspect is applied to each generated link (continuity
    requires a uniform aspect across the sequence)."""
    results = [
        _ok_result("m0", tmp_path / "link0.mp4"),
        _ok_result("m1", tmp_path / "link1.mp4"),
    ]
    client = _make_client(results)

    await run_chain(
        client=client,
        links=_two_link_specs(),
        out_dir=tmp_path,
        model=VideoModel.VEO_3_1_LITE,
        aspect=Aspect.LANDSCAPE,
        extractor=_fake_extractor([]),
    )

    aspects = {c.kwargs["req"].aspect for c in client.generate_video.await_args_list}
    assert aspects == {Aspect.LANDSCAPE}


async def test_on_link_failed_hook_receives_request_and_error(tmp_path: Path) -> None:
    """#341: a link failure invokes on_link_failed with the link's own request
    and the original exception, before ChainPartialError is raised."""
    ok = _ok_result("m0", tmp_path / "link0.mp4")
    client = MagicMock(name="FlowApiClient")
    calls: list[Any] = [ok, WireFormatError("i2v routed to t2v backstop")]

    async def _gen(*, req: GenerateVideoRequest, **_: Any) -> VideoResult:
        item = calls.pop(0)
        if isinstance(item, Exception):
            raise item
        assert item.local_path is not None
        item.local_path.parent.mkdir(parents=True, exist_ok=True)
        item.local_path.write_bytes(b"\x00\x00\x00\x18ftypmp42fake-clip")
        return item

    client.generate_video = AsyncMock(side_effect=_gen)
    written: list[Path] = []
    failed: list[tuple[GenerateVideoRequest, BaseException]] = []

    with pytest.raises(ChainPartialError):
        await run_chain(
            client=client,
            links=_two_link_specs(),
            out_dir=tmp_path,
            model=VideoModel.VEO_3_1_LITE,
            extractor=_fake_extractor(written),
            on_link_failed=lambda request, exc: failed.append((request, exc)),
        )

    assert len(failed) == 1
    failed_req, failed_exc = failed[0]
    assert failed_req.prompt == "the cat stretches and walks off"
    assert isinstance(failed_exc, WireFormatError)


async def test_a_resumed_link_keeps_its_manifest_index_and_is_seeded(tmp_path: Path) -> None:
    """#1300: link 2 of a resumed chain is link 2, an i2v seeded from link 1's clip."""
    prev_clip = tmp_path / "link1.mp4"
    prev_clip.write_bytes(b"\x00\x00\x00\x18ftypmp42")
    client = _make_client([_ok_result("m2", tmp_path / "link2.mp4")])
    recorder = MagicMock()
    extracted: list[tuple[Path, Path]] = []

    def _extract(src: Path, dst: Path, *, offset_ms: int = 0) -> Path:
        dst.write_bytes(b"\xff\xd8\xff\xd9")
        extracted.append((src, dst))
        return dst

    out = await run_chain(
        client=client,
        links=[ChainLinkSpec(prompt="p2")],
        out_dir=tmp_path,
        model=VideoModel.VEO_3_1_LITE,
        extractor=_extract,
        recorder=recorder,
        start_index=2,
        seed_clip=prev_clip,
    )

    req = client.generate_video.await_args.kwargs["req"]
    assert req.mode == Mode.I2V
    assert extracted == [(prev_clip, tmp_path / "link1_lastframe.jpg")]
    assert req.start_image == tmp_path / "link1_lastframe.jpg"
    assert [r.index for r in out] == [2]
    assert recorder.record_chain_link.call_args.args[0].index == 2
    assert out[0].frame_path is None  # still the final link


async def test_a_resumed_link_without_a_seed_is_refused_not_sent_as_t2v(tmp_path: Path) -> None:
    """#1300: an index past 0 with nothing to seed it must not fall back to t2v."""
    client = _make_client([_ok_result("m1", tmp_path / "link1.mp4")])

    with pytest.raises(ValueError, match="seed_clip"):
        await run_chain(
            client=client,
            links=[ChainLinkSpec(prompt="p1")],
            out_dir=tmp_path,
            model=VideoModel.VEO_3_1_LITE,
            extractor=_fake_extractor([]),
            start_index=1,
        )
    client.generate_video.assert_not_awaited()


async def test_a_raising_relocate_leaves_the_downloaded_clip_recorded(tmp_path: Path) -> None:
    """#1293 review: the relocate hook runs off the loop, and any error it raises is
    absorbed so the paid clip is still recorded and returned at its download path."""
    import threading

    clip = tmp_path / "link0.mp4"
    client = _make_client([_ok_result("m0", clip)])
    recorder = MagicMock()
    threads: list[int] = []

    def _relocate(index: int, result: VideoResult) -> VideoResult:
        threads.append(threading.get_ident())
        raise RuntimeError("relocate bug")

    out = await run_chain(
        client=client,
        links=[ChainLinkSpec(prompt="p0")],
        out_dir=tmp_path,
        model=VideoModel.VEO_3_1_LITE,
        extractor=_fake_extractor([]),
        recorder=recorder,
        relocate=_relocate,
    )

    assert threads and threads[0] != threading.get_ident(), "relocate ran on the event loop"
    assert [r.local_path for r in out] == [clip]
    assert recorder.record_chain_link.call_args.args[0].local_path == clip
