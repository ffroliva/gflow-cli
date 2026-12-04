"""Tests for chained extends — the `--extend N` path.

The chain is where the predict council's two hard STOPs live, so they are
pinned as behaviour here:

* **serial by construction** — a 15-segment run submits one at a time. The
  110s generation floors the interval at the top of the measured-safe band
  (#241: 14 submissions in 10 min ended in a 403), and concurrency would
  collapse exactly that protection.
* **no auto-retry on refusal** — aborting with partials preserved is the
  documented contract; re-submitting into a wall is what ACCOUNT_SAFETY.md
  disowns.

Plus the property that makes an interrupted run recoverable: a segment is
recorded when it is SUBMITTED, not when it is downloaded. It is billed at
submit, so a crash in between must not make it look like it never happened.
"""

from __future__ import annotations

from typing import Any

import pytest

from gflow_cli.api.extend_chain import ExtendChainResult, run_extend_chain
from gflow_cli.api.video_extend import ExtendStarted
from gflow_cli.errors import WafRejectionError, WireFormatError, is_retryable

MEDIA = "b9458021-fc2d-4d95-ab53-cf844c6f1079"
PROJECT = "7d3d6bd9-a39f-4c2d-b772-146e73e539cf"
SCENE = "d7d1cc78-7a31-4924-a4aa-0669141a1ed8"


class _FakeClient:
    """Records the order of submits so serialism is observable."""

    def __init__(self, *, fail_at: int | None = None) -> None:
        self.events: list[str] = []
        self.submits: list[dict[str, Any]] = []
        self._n = 0
        self._fail_at = fail_at

    async def extend_video(self, **kwargs: Any) -> ExtendStarted:
        self._n += 1
        if self._fail_at is not None and self._n == self._fail_at:
            self.events.append(f"submit{self._n}-refused")
            raise WafRejectionError("blocked")
        self.events.append(f"submit{self._n}")
        self.submits.append(kwargs)
        return ExtendStarted(
            media_id=f"media-{self._n}",
            workflow_id=f"wf-{self._n}",
            model_key="veo_3_1_extension_lite",
            unit_cost=10,
        )

    async def poll_video_status(self, media_id: str, **_k: Any) -> Any:
        self.events.append(f"poll-{media_id}")
        return object()


@pytest.mark.asyncio
async def test_submits_one_segment_at_a_time() -> None:
    """Each submit must be followed by its poll before the next submit. Any
    interleaving would mean two generations in flight on one profile."""
    c = _FakeClient()
    await run_extend_chain(
        c, media_id=MEDIA, project_id=PROJECT, scene_id=SCENE, prompts=["a", "b", "c"]
    )
    assert c.events == [
        "submit1",
        "poll-media-1",
        "submit2",
        "poll-media-2",
        "submit3",
        "poll-media-3",
    ]


@pytest.mark.asyncio
async def test_each_segment_seeds_from_the_previous_one() -> None:
    """Tail-only chaining: the server caps input at 8s
    (inputSpec.maxInputV2vVideoDuration), so segment N+1 continues segment N,
    never the whole growing scene."""
    c = _FakeClient()
    await run_extend_chain(
        c, media_id=MEDIA, project_id=PROJECT, scene_id=SCENE, prompts=["a", "b", "c"]
    )
    assert [s["media_id"] for s in c.submits] == [MEDIA, "media-1", "media-2"]
    assert [s["position"] for s in c.submits] == [1, 2, 3]


@pytest.mark.asyncio
async def test_reuses_the_last_prompt_when_fewer_than_segments() -> None:
    c = _FakeClient()
    await run_extend_chain(
        c, media_id=MEDIA, project_id=PROJECT, scene_id=SCENE, prompts=["a"], segments=3
    )
    assert [s["prompt"] for s in c.submits] == ["a", "a", "a"]


@pytest.mark.asyncio
async def test_aborts_without_retrying_and_keeps_partials() -> None:
    """A refusal ends the run. Retrying only raises per-profile heat and never
    succeeds — the tier-403 rule in errors.py applies here verbatim."""
    c = _FakeClient(fail_at=3)
    result = await run_extend_chain(
        c, media_id=MEDIA, project_id=PROJECT, scene_id=SCENE, prompts=["a", "b", "c", "d"]
    )
    assert isinstance(result, ExtendChainResult)
    assert result.completed_media_ids == ["media-1", "media-2"]
    assert result.aborted is True
    assert c.events.count("submit3-refused") == 1
    assert not any(e.startswith("submit4") for e in c.events)


@pytest.mark.asyncio
async def test_records_at_submit_not_at_completion() -> None:
    """A segment is billed when Flow accepts it. If the recorder only fired
    after the poll, an interrupt in between would lose a paid segment."""
    recorded: list[str] = []
    c = _FakeClient()
    await run_extend_chain(
        c,
        media_id=MEDIA,
        project_id=PROJECT,
        scene_id=SCENE,
        prompts=["a", "b"],
        on_submitted=lambda started: recorded.append(started.media_id),
    )
    # Recorded before its own poll ran, for every segment.
    assert recorded == ["media-1", "media-2"]
    assert c.events.index("poll-media-1") > 0


@pytest.mark.asyncio
async def test_paces_between_segments() -> None:
    """Submission cadence must not be machine-perfect. `chain.py` defaults
    jitter to 0.0; extend must not inherit that."""
    slept: list[float] = []

    async def _sleep(s: float) -> None:
        slept.append(s)

    c = _FakeClient()
    await run_extend_chain(
        c,
        media_id=MEDIA,
        project_id=PROJECT,
        scene_id=SCENE,
        prompts=["a", "b", "c"],
        jitter_range=(2.0, 10.0),
        sleep=_sleep,
    )
    # One pause between segments, none before the first or after the last.
    assert len(slept) == 2
    assert all(2.0 <= s <= 10.0 for s in slept)


@pytest.mark.asyncio
async def test_resume_continues_at_the_given_position() -> None:
    """Resuming a scene that already holds N clips must append at N, not
    overwrite position 1 — those earlier clips are billed and real."""
    c = _FakeClient()
    await run_extend_chain(
        c,
        media_id="tail-media",
        project_id=PROJECT,
        scene_id=SCENE,
        prompts=["a", "b"],
        start_position=3,
    )
    assert [s["position"] for s in c.submits] == [3, 4]
    assert c.submits[0]["media_id"] == "tail-media"


@pytest.mark.asyncio
async def test_a_failed_poll_names_the_in_flight_segment() -> None:
    """#1201: the submitted segment remains uncertain, but its id survives a poll failure."""
    from gflow_cli.errors import FlowApiError

    class _PollFails(_FakeClient):
        async def poll_video_status(self, media_id: str, **_k: Any) -> Any:
            raise FlowApiError("Flow failed the generation")

    result = await run_extend_chain(
        _PollFails(), media_id=MEDIA, project_id=PROJECT, scene_id=SCENE, prompts=["a"]
    )
    assert result.credits_spent == 10
    assert getattr(result.error, "operation_id", "") == "media-1"
    assert result.error is not None
    assert result.error.resolved_next_action() == "reconcile"
    assert "retry" not in (result.error.remediation_hint or "").lower()


@pytest.mark.asyncio
async def test_a_retryable_poll_failure_after_submit_says_reconcile() -> None:
    """#1201: a 429 that outlasts the poll's retries must not advise re-running a billed segment."""
    from gflow_cli.errors import RateLimitError

    class _PollRateLimited(_FakeClient):
        async def poll_video_status(self, media_id: str, **_k: Any) -> Any:
            raise RateLimitError("too many requests")

    result = await run_extend_chain(
        _PollRateLimited(), media_id=MEDIA, project_id=PROJECT, scene_id=SCENE, prompts=["a"]
    )
    err = result.error
    assert isinstance(err, RateLimitError)
    assert (err.charged, err.resolved_next_action(), err.retryable) == ("maybe", "reconcile", False)
    assert "retry" not in (err.remediation_hint or "").lower()


@pytest.mark.asyncio
async def test_pre_submit_failure_after_a_completed_segment_is_not_retryable() -> None:
    from gflow_cli.errors import UiSelectorDriftError, is_retryable

    class _SecondSubmitDrifts(_FakeClient):
        async def extend_video(self, **kwargs: Any) -> ExtendStarted:
            self._n += 1
            if self._n == 2:
                raise UiSelectorDriftError(detail="segment settings drift", charged="no")
            self.events.append(f"submit{self._n}")
            return ExtendStarted(
                media_id=f"media-{self._n}",
                workflow_id=f"wf-{self._n}",
                model_key="veo_3_1_extension_lite",
                unit_cost=10,
            )

    result = await run_extend_chain(
        _SecondSubmitDrifts(),
        media_id=MEDIA,
        project_id=PROJECT,
        scene_id=SCENE,
        prompts=["a", "b"],
    )

    assert result.error is not None
    assert result.error.charged == "yes"
    assert result.error.resolved_next_action() == "none"
    assert is_retryable(result.error) is False
    assert result.error.to_problem_details()["charged"] == "yes"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error_type,action",
    [("content", "fix_input"), ("auth", "reauth"), ("missing", "reauth")],
)
async def test_poll_failure_preserves_non_retry_advice_and_segment_hint(
    error_type: str, action: str
) -> None:
    from gflow_cli.errors import AuthExpiredError, AuthMissingError, ContentPolicyError

    error = {
        "content": ContentPolicyError("unsafe prompt"),
        "auth": AuthExpiredError("expired"),
        # A class whose default is charged="no": the accepted segment must not read uncharged.
        "missing": AuthMissingError("browser context gone"),
    }[error_type]
    original_hint = error.remediation_hint

    class _PollFails(_FakeClient):
        async def poll_video_status(self, media_id: str, **_k: Any) -> Any:
            raise error

    result = await run_extend_chain(
        _PollFails(), media_id=MEDIA, project_id=PROJECT, scene_id=SCENE, prompts=["a"]
    )
    assert result.error is error
    # The only segment is in flight: not proven billed, never reported uncharged either.
    assert error.charged == "maybe"
    assert error.resolved_next_action() == action
    assert error.retryable is False
    hint = error.remediation_hint or ""
    assert hint.startswith("Flow took segment 1 (media-1)")
    assert hint.endswith((original_hint or "").strip())
    assert error.operation_id == "media-1"


@pytest.mark.asyncio
async def test_poll_failure_after_a_finished_segment_is_charged() -> None:
    from gflow_cli.errors import GFlowError

    class _SecondPollFails(_FakeClient):
        async def poll_video_status(self, media_id: str, **_k: Any) -> Any:
            self.events.append(f"poll-{media_id}")
            if media_id == "media-2":
                raise GFlowError("poll failed", charged="no")
            return object()

    result = await run_extend_chain(
        _SecondPollFails(),
        media_id=MEDIA,
        project_id=PROJECT,
        scene_id=SCENE,
        prompts=["a", "b"],
    )

    assert result.error is not None
    assert (result.error.charged, result.error.next_action, result.error.retryable) == (
        "yes",
        "reconcile",
        False,
    )


@pytest.mark.asyncio
async def test_value_error_after_a_finished_segment_reports_prior_charge() -> None:
    from gflow_cli.errors import WireFormatError

    class _SecondSubmitValueError(_FakeClient):
        async def extend_video(self, **kwargs: Any) -> ExtendStarted:
            if self._n == 0:
                return await super().extend_video(**kwargs)
            raise WireFormatError("unexpected response shape")

    result = await run_extend_chain(
        _SecondSubmitValueError(),
        media_id=MEDIA,
        project_id=PROJECT,
        scene_id=SCENE,
        prompts=["a", "b"],
    )

    assert result.completed_media_ids == ["media-1"]
    assert result.error is not None
    assert (result.error.charged, result.error.resolved_next_action()) == ("yes", "reconcile")
    assert "retry" not in (result.error.remediation_hint or "").lower()
    assert "completed segments are already billed" in (result.error.remediation_hint or "").lower()


@pytest.mark.asyncio
async def test_value_error_from_poll_keeps_in_flight_segment_uncertain() -> None:
    class _PollValueError(_FakeClient):
        async def poll_video_status(self, media_id: str, **_k: Any) -> Any:
            raise ValueError("unexpected status shape")

    result = await run_extend_chain(
        _PollValueError(), media_id=MEDIA, project_id=PROJECT, scene_id=SCENE, prompts=["a"]
    )

    assert result.error is not None
    assert (result.error.charged, result.error.resolved_next_action()) == ("maybe", "reconcile")
    assert result.error.operation_id == "media-1"
    assert "retry" not in (result.error.remediation_hint or "").lower()
    assert isinstance(result.error.__cause__, ValueError)


@pytest.mark.asyncio
async def test_untyped_poll_error_returns_result_with_reconcile_1761() -> None:
    """#1761: an untyped poll failure never escapes, and is not reported as a wire format
    error: only a ``ValueError`` from the parser is."""

    class _PollRuntimeError(_FakeClient):
        async def poll_video_status(self, media_id: str, **_k: Any) -> Any:
            raise RuntimeError("page went away")

    result = await run_extend_chain(
        _PollRuntimeError(), media_id=MEDIA, project_id=PROJECT, scene_id=SCENE, prompts=["a"]
    )

    assert result.error is not None
    assert (result.error.charged, result.error.resolved_next_action()) == ("maybe", "reconcile")
    assert is_retryable(result.error) is False
    assert not isinstance(result.error, WireFormatError)
    assert "page went away" in (result.error.detail or "")
    assert result.error.operation_id == "media-1"
    assert isinstance(result.error.__cause__, RuntimeError)


@pytest.mark.asyncio
async def test_a_failing_on_submitted_keeps_the_segments_and_the_spend_1761() -> None:
    """#1761: the recorder hook fails after Flow took segment 2; nothing billed is lost."""
    calls: list[str] = []

    def on_submitted(started: ExtendStarted) -> None:
        calls.append(started.media_id)
        if len(calls) == 2:
            raise RuntimeError("recorder broke")

    result = await run_extend_chain(
        _FakeClient(),
        media_id=MEDIA,
        project_id=PROJECT,
        scene_id=SCENE,
        prompts=["a", "b"],
        on_submitted=on_submitted,
    )

    assert result.error is not None
    assert result.completed_media_ids == [calls[0]]
    assert result.credits_spent == 20
    assert result.error.operation_id == calls[1]
    assert (result.error.charged, result.error.resolved_next_action()) == ("yes", "reconcile")
    assert result.error.retryable is False


@pytest.mark.asyncio
async def test_first_submit_wire_error_does_not_claim_completed_segments() -> None:
    from gflow_cli.errors import WireFormatError

    class _MalformedSubmit(_FakeClient):
        async def extend_video(self, **_kwargs: Any) -> ExtendStarted:
            raise WireFormatError("missing generated media")

    result = await run_extend_chain(
        _MalformedSubmit(), media_id=MEDIA, project_id=PROJECT, scene_id=SCENE, prompts=["a"]
    )

    assert result.error is not None
    assert (
        "completed segments are already billed" not in (result.error.remediation_hint or "").lower()
    )


@pytest.mark.asyncio
async def test_invalid_first_segment_prompt_is_pre_submit() -> None:
    from gflow_cli.errors import ConfigurationError

    class _ValidatingClient(_FakeClient):
        async def extend_video(self, **kwargs: Any) -> ExtendStarted:
            assert kwargs["prompt"].isspace()
            raise ValueError("prompt must not be empty")

    result = await run_extend_chain(
        _ValidatingClient(), media_id=MEDIA, project_id=PROJECT, scene_id=SCENE, prompts=["   "]
    )

    assert isinstance(result.error, ConfigurationError)
    assert (result.error.charged, result.error.resolved_next_action()) == ("no", "fix_input")
