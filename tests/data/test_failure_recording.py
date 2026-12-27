"""Failure recording (#341): FAILED operation rows, taxonomy, and redaction."""

import hashlib
import json
from pathlib import Path

import pytest
import structlog

from gflow_cli.api.image import Aspect, GenerateImageRequest, Model
from gflow_cli.api.transports._ui_common import refused_download
from gflow_cli.api.video import (
    EditVideoRequest,
    GenerateVideoRequest,
    Mode,
    VideoResult,
    VideoStarted,
    VideoStatus,
)
from gflow_cli.data.models import OperationKind, OperationStatus
from gflow_cli.data.queries import get_asset_prompt, get_prompt_history
from gflow_cli.data.recorder import (
    OperationRecorder,
    _classify_failure,
    record_failed_operation_safe,
)
from gflow_cli.data.redaction import ERROR_DETAIL_MAX_CHARS, PromptMode, redact_error_detail
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from gflow_cli.errors import (
    ContentPolicyError,
    DataStoreError,
    MediaDownloadError,
    WafRejectionError,
    WireFormatError,
)


def _fetch_operations(store: DataStore) -> list[dict[str, object]]:
    rows = store.conn.execute(
        "SELECT command, mode, status, error_type, error_detail, prompt, prompt_hash, "
        "prompt_redacted, model, aspect_ratio, completed_at FROM operations"
    ).fetchall()
    cols = (
        "command",
        "mode",
        "status",
        "error_type",
        "error_detail",
        "prompt",
        "prompt_hash",
        "prompt_redacted",
        "model",
        "aspect_ratio",
        "completed_at",
    )
    return [dict(zip(cols, row, strict=True)) for row in rows]


# ---------------------------------------------------------------------------
# redact_error_detail
# ---------------------------------------------------------------------------


def test_redact_error_detail_scrubs_bearer_token() -> None:
    scrubbed = redact_error_detail("HTTP 403: denied for Bearer ya29.a0Af-secret123 token")
    assert "ya29" not in scrubbed
    assert "<redacted:secret>" in scrubbed


def test_redact_error_detail_scrubs_sapisidhash_and_cookies() -> None:
    scrubbed = redact_error_detail(
        "auth SAPISIDHASH 1234_deadbeef failed; cookie __Secure-next-auth.session-token=abc.def"
    )
    assert "deadbeef" not in scrubbed
    assert "abc.def" not in scrubbed


def test_redact_error_detail_scrubs_signed_urls() -> None:
    scrubbed = redact_error_detail(
        "download failed: https://cdn.example/media.png?X-Goog-Signature=abcd1234"
    )
    assert "abcd1234" not in scrubbed
    assert "<redacted:url>" in scrubbed


def test_redact_error_detail_truncates() -> None:
    # Prose, not one unbroken run: a 120+ char token-alphabet run is itself scrubbed
    # as a credential (TestBatchexecuteSecrets), which would mask what this pins.
    assert len(redact_error_detail("x" * 2000)) == ERROR_DETAIL_MAX_CHARS


# ---------------------------------------------------------------------------
# _classify_failure taxonomy
# ---------------------------------------------------------------------------


def test_classify_gflow_error_uses_problem_type_slug() -> None:
    error_type, detail = _classify_failure(WafRejectionError("blocked", status=403), mode="store")
    assert error_type == "waf-rejection"
    assert detail == "blocked"


def test_classify_non_gflow_error_hashes_message() -> None:
    error_type, detail = _classify_failure(RuntimeError("secret123"), mode="store")
    assert error_type == "RuntimeError"
    assert detail is not None
    assert "secret123" not in detail
    expected = hashlib.sha256(b"secret123").hexdigest()
    assert detail == f"sha256:{expected}"


# ---------------------------------------------------------------------------
# record_failed_operation — insert path (images / no prior row)
# ---------------------------------------------------------------------------


def test_record_failed_operation_inserts_failed_row_with_request_metadata(
    tmp_path: Path,
) -> None:
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        req = GenerateImageRequest(prompt="a red fox", aspect=Aspect.PORTRAIT, model=Model.NARWHAL)
        recorder.record_failed_operation(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            command="image t2i",
            mode=OperationKind.T2I,
            exc=WafRejectionError("blocked by WAF", status=403),
            request=req,
        )
        (op,) = _fetch_operations(store)
        assert op["status"] == OperationStatus.FAILED.value
        assert op["error_type"] == "waf-rejection"
        assert op["error_detail"] == "blocked by WAF"
        assert op["command"] == "image t2i"
        assert op["mode"] == "t2i"
        assert op["prompt"] == "a red fox"
        assert op["model"] == Model.NARWHAL.value
        assert op["completed_at"] is not None


def test_record_failed_operation_records_entity_provenance(tmp_path: Path) -> None:
    """A failed entity-attach must stay attributable (#402): the FAILED row keeps
    the requested entity ids, so a wire-backstop rejection is distinguishable
    from a run that never asked for an entity."""
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        req = GenerateImageRequest(
            prompt="the same character",
            aspect=Aspect.PORTRAIT,
            model=Model.NARWHAL,
            reference_entities=("entity-abc",),
            reference_entity_names=("Ana",),
        )
        recorder.record_failed_operation(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            command="image i2i",
            mode=OperationKind.I2I,
            exc=WafRejectionError("blocked by WAF", status=403),
            request=req,
        )
        row = store.conn.execute("SELECT metadata_json FROM operations WHERE mode='i2i'").fetchone()
        meta = json.loads(row["metadata_json"])
        assert meta["entity_ids"] == ["entity-abc"]
        assert meta["entity_names"] == ["Ana"]


def test_record_failed_operation_honors_redacted_prompt_mode(tmp_path: Path) -> None:
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="redacted")
        req = GenerateImageRequest(prompt="a refused prompt")
        recorder.record_failed_operation(
            profile_name="default",
            profile_dir=tmp_path / "p",
            command="image t2i",
            mode=OperationKind.T2I,
            exc=ContentPolicyError("policy rejection"),
            request=req,
        )
        (op,) = _fetch_operations(store)
        assert op["error_type"] == "content-policy"
        assert op["prompt"] is None
        assert op["prompt_redacted"] == 1
        assert op["prompt_hash"] is not None


def test_record_failed_operation_scrubs_secret_in_detail(tmp_path: Path) -> None:
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        recorder.record_failed_operation(
            profile_name="default",
            profile_dir=tmp_path / "p",
            command="image t2i",
            mode=OperationKind.T2I,
            exc=WafRejectionError("denied Bearer ya29.topsecret", status=403),
        )
        (op,) = _fetch_operations(store)
        detail = op["error_detail"]
        assert isinstance(detail, str)
        assert "topsecret" not in detail


def test_record_failed_operation_without_request(tmp_path: Path) -> None:
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        recorder.record_failed_operation(
            profile_name="default",
            profile_dir=tmp_path / "p",
            command="video t2v",
            mode=OperationKind.T2V,
            exc=RuntimeError("boom"),
        )
        (op,) = _fetch_operations(store)
        assert op["status"] == OperationStatus.FAILED.value
        assert op["error_type"] == "RuntimeError"
        assert op["prompt"] is None


# ---------------------------------------------------------------------------
# record_failed_operation — video STARTED row update path
# ---------------------------------------------------------------------------


def _started_video(recorder: OperationRecorder, tmp_path: Path) -> GenerateVideoRequest:
    req = GenerateVideoRequest(prompt="a slow pan", mode=Mode.T2V)
    recorder.record_started_video(
        profile_name="default",
        profile_dir=tmp_path / "p",
        request=req,
        started=VideoStarted(media_id="media-1", project_id="proj-1", flow_operation_id="op-1"),
    )
    return req


def test_record_failed_operation_updates_started_video_row(tmp_path: Path) -> None:
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        req = _started_video(recorder, tmp_path)
        recorder.record_failed_operation(
            profile_name="default",
            profile_dir=tmp_path / "p",
            command="video t2v",
            mode=OperationKind.T2V,
            exc=WafRejectionError("poll blocked", status=403),
            request=req,
            flow_media_ids=["media-1"],
        )
        (op,) = _fetch_operations(store)  # updated in place — still exactly one row
        assert op["status"] == OperationStatus.FAILED.value
        assert op["error_type"] == "waf-rejection"
        assert op["completed_at"] is not None


def test_record_failed_operation_inserts_when_no_started_row(tmp_path: Path) -> None:
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        req = GenerateVideoRequest(prompt="early failure", mode=Mode.T2V)
        recorder.record_failed_operation(
            profile_name="default",
            profile_dir=tmp_path / "p",
            command="video t2v",
            mode=OperationKind.T2V,
            exc=WafRejectionError("pre-submit block", status=403),
            request=req,
            flow_media_ids=["media-never-inserted"],
        )
        (op,) = _fetch_operations(store)
        assert op["status"] == OperationStatus.FAILED.value


def test_record_failed_operation_never_downgrades_succeeded_row(tmp_path: Path) -> None:
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        req = _started_video(recorder, tmp_path)
        op_row = store.conn.execute("SELECT id FROM operations").fetchone()
        recorder.repository.update_operation_status(
            op_row[0], OperationStatus.SUCCEEDED, "2026-07-18T00:00:00Z", None, None
        )
        recorder.record_failed_operation(
            profile_name="default",
            profile_dir=tmp_path / "p",
            command="video t2v",
            mode=OperationKind.T2V,
            exc=RuntimeError("late failure"),
            request=req,
            flow_media_ids=["media-1"],
        )
        ops = _fetch_operations(store)
        statuses = sorted(str(op["status"]) for op in ops)
        assert statuses == ["failed", "succeeded"]  # new row inserted, old row untouched


# ---------------------------------------------------------------------------
# record_failed_operation_safe
# ---------------------------------------------------------------------------


def test_record_failed_operation_safe_swallows_data_store_error(tmp_path: Path) -> None:
    class _ExplodingRecorder(OperationRecorder):
        def record_failed_operation(self, **kwargs: object) -> None:  # type: ignore[override]
            raise DataStoreError("db gone")

    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = _ExplodingRecorder(DataRepository(store), prompt_mode="store")
        record_failed_operation_safe(
            recorder,
            logger=structlog.get_logger("test"),
            profile_name="default",
            profile_dir=tmp_path / "p",
            command="image t2i",
            mode=OperationKind.T2I,
            exc=RuntimeError("original"),
        )  # must not raise


def test_record_failed_operation_safe_accepts_none_recorder(tmp_path: Path) -> None:
    record_failed_operation_safe(
        None,
        logger=structlog.get_logger("test"),
        profile_name="default",
        profile_dir=tmp_path / "p",
        command="image t2i",
        mode=OperationKind.T2I,
        exc=RuntimeError("original"),
    )


# ---------------------------------------------------------------------------
# #341 review-round additions
# ---------------------------------------------------------------------------


def test_redact_error_detail_scrubs_bare_sid_and_equals_sapisidhash() -> None:
    scrubbed = redact_error_detail(
        "cookie: sapisid=xyz; SID=g.a000abc; OSID=o1; SAPISIDHASH=169_deadbeef"
    )
    assert "g.a000abc" not in scrubbed
    assert "xyz" not in scrubbed
    assert "o1" not in scrubbed
    assert "deadbeef" not in scrubbed


def test_redact_error_detail_scrubs_uppercase_and_bare_signed_query() -> None:
    scrubbed = redact_error_detail(
        "fail at HTTPS://cdn.example/x?X-Goog-Signature=abc123 and path?expires=999&sig"
    )
    assert "abc123" not in scrubbed
    assert "expires=999" not in scrubbed


def test_all_gflow_error_slugs_unique_and_nonempty() -> None:
    """The error_type vocabulary is derived from problem_type URIs — pin that
    every subclass yields a distinct, non-empty slug so the taxonomy can't
    silently collapse (#341 review)."""
    import gflow_cli.errors as errors_mod
    from gflow_cli.errors import GFlowError

    def _subclasses(cls: type) -> set[type]:
        out: set[type] = set()
        for sub in cls.__subclasses__():
            out.add(sub)
            out |= _subclasses(sub)
        return out

    slugs: dict[str, str] = {}
    for cls in _subclasses(GFlowError):
        if cls.__module__ != errors_mod.__name__:
            continue
        error_type, _ = _classify_failure(cls("x"), mode="store")
        assert error_type, f"{cls.__name__} produced an empty error_type"
        prior = slugs.get(error_type)
        # Parent/child pairs sharing a URI would collapse — only identical
        # problem_type inheritance (no override) is allowed to collide.
        if prior is not None:
            assert cls.problem_type == getattr(errors_mod, prior).problem_type, (
                f"slug {error_type!r} claimed by both {prior} and {cls.__name__} "
                "with DIFFERENT problem_type URIs"
            )
        slugs[error_type] = cls.__name__


def test_record_failed_operation_updates_all_started_rows_count_gt_1(tmp_path: Path) -> None:
    """count>1 fires on_started per output; a failure must not strand siblings."""
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        req = GenerateVideoRequest(prompt="two outputs", mode=Mode.T2V, count=2)
        for media_id in ("media-a", "media-b"):
            recorder.record_started_video(
                profile_name="default",
                profile_dir=tmp_path / "p",
                request=req,
                started=VideoStarted(media_id=media_id, project_id="proj-1"),
            )
        recorder.record_failed_operation(
            profile_name="default",
            profile_dir=tmp_path / "p",
            command="video t2v",
            mode=OperationKind.T2V,
            exc=WafRejectionError("blocked", status=403),
            request=req,
            flow_media_ids=["media-a", "media-b"],
        )
        statuses = [
            str(r[0]) for r in store.conn.execute("SELECT status FROM operations").fetchall()
        ]
    assert statuses == ["failed", "failed"]  # no stranded STARTED sibling, no extra insert


@pytest.mark.parametrize("mode", ["store", "redacted"])
def test_record_completed_video_records_failed_when_not_succeeded(
    tmp_path: Path, mode: PromptMode
) -> None:
    """A poll that completes with succeeded=False is a FAILED generation (#341
    review) — previously recorded SUCCEEDED and invisible to `data list errors`."""
    from gflow_cli.api.video import VideoResult, VideoStatus

    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode=mode)
        req = _started_video(recorder, tmp_path)
        result = VideoResult(
            status=VideoStatus(
                media_id="media-1",
                status="MEDIA_GENERATION_STATUS_FAILED",
                failure_reasons=("PUBLIC_ERROR_UNSAFE_GENERATION",),
            ),
            local_path=None,
            project_id="proj-1",
            flow_operation_id="op-1",
        )
        recorder.record_completed_video(
            profile_name="default",
            _profile_dir=tmp_path / "p",
            request=req,
            result=result,
        )
        (op,) = _fetch_operations(store)
        assert op["status"] == OperationStatus.FAILED.value
        assert op["error_type"] == "generation-failed"
        # Flow enum reason codes stay readable in redacted mode for `gflow data list errors`.
        assert op["error_detail"] == "PUBLIC_ERROR_UNSAFE_GENERATION"


@pytest.mark.parametrize("mode", ["store", "redacted"])
def test_record_completed_video_hashes_free_text_error_message_in_redacted(
    tmp_path: Path, mode: PromptMode
) -> None:
    """When Flow omits failure_reasons, the free-text error_message fallback is hashed."""
    from gflow_cli.api.video import VideoResult, VideoStatus

    fallback_msg = "Failed mentioning '@Zephyrine' in prompt"
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode=mode)
        req = _started_video(recorder, tmp_path)
        result = VideoResult(
            status=VideoStatus(
                media_id="media-1",
                status="MEDIA_GENERATION_STATUS_FAILED",
                failure_reasons=(),
                error_message=fallback_msg,
            ),
            local_path=None,
            project_id="proj-1",
            flow_operation_id="op-1",
        )
        recorder.record_completed_video(
            profile_name="default",
            _profile_dir=tmp_path / "p",
            request=req,
            result=result,
        )
        (op,) = _fetch_operations(store)
        expected = (
            fallback_msg
            if mode == "store"
            else "sha256:" + hashlib.sha256(fallback_msg.encode()).hexdigest()
        )
        assert op["error_detail"] == expected


# ---------------------------------------------------------------------------
# #896 — a download that fails AFTER Flow reported the clip done
# ---------------------------------------------------------------------------


def _asset_status(store: DataStore, media_id: str) -> str:
    (status,) = store.conn.execute(
        "SELECT status FROM assets WHERE flow_media_id = ?", (media_id,)
    ).fetchone()
    return status


def test_failed_download_records_the_clip_as_generated(tmp_path: Path) -> None:
    """Flow said DONE and billed; only the transfer died. The asset must say so,
    and the operation must name the download — not the generation — as what failed."""
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        req = _started_video(recorder, tmp_path)
        recorder.record_failed_operation(
            profile_name="default",
            profile_dir=tmp_path / "p",
            command="video t2v",
            mode=OperationKind.T2V,
            exc=MediaDownloadError(detail="reset", media_id="media-1"),
            request=req,
            flow_media_ids=["media-1"],
        )
        assert _asset_status(store, "media-1") == "MEDIA_GENERATION_STATUS_SUCCESSFUL"
        (op,) = _fetch_operations(store)
        assert op["status"] == OperationStatus.FAILED.value
        assert op["error_type"] == "media-download"


def _refused(media_id: str) -> WireFormatError:
    return refused_download(
        "https://evil.example/x", detail="refused", route="r", item="clip", media_id=media_id
    )


def test_a_refused_download_records_the_clip_as_generated(tmp_path: Path) -> None:
    """#2279: the clip is finished in Flow; only its link was refused."""
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        req = _started_video(recorder, tmp_path)
        recorder.record_failed_operation(
            profile_name="default",
            profile_dir=tmp_path / "p",
            command="video t2v",
            mode=OperationKind.T2V,
            exc=_refused("media-1"),
            request=req,
            flow_media_ids=["media-1"],
        )
        assert _asset_status(store, "media-1") == "MEDIA_GENERATION_STATUS_SUCCESSFUL"
        (op,) = _fetch_operations(store)
        assert (op["status"], op["error_type"]) == (OperationStatus.FAILED.value, "media-download")


def test_a_refused_clip_says_nothing_about_the_other_clips_of_the_run(tmp_path: Path) -> None:
    """#2279: a movie scene lists every started clip on the error, also one that failed."""
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        req = _started_video(recorder, tmp_path)
        exc = _refused("another-clip")
        exc.completed_media_ids = ["another-clip", "media-1"]  # type: ignore[attr-defined]
        recorder.record_failed_operation(
            profile_name="default",
            profile_dir=tmp_path / "p",
            command="movie run",
            mode=OperationKind.T2V,
            exc=exc,
            request=req,
            flow_media_ids=["media-1"],
        )
        assert _asset_status(store, "media-1") != "MEDIA_GENERATION_STATUS_SUCCESSFUL"


def test_failed_generation_leaves_the_clip_pending(tmp_path: Path) -> None:
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        req = _started_video(recorder, tmp_path)
        recorder.record_failed_operation(
            profile_name="default",
            profile_dir=tmp_path / "p",
            command="video t2v",
            mode=OperationKind.T2V,
            exc=WafRejectionError("poll blocked", status=403),
            request=req,
            flow_media_ids=["media-1"],
        )
        assert _asset_status(store, "media-1") == "pending"


_CLIP = "11111111-2222-4333-8444-555555555555"


def _edit(prompt: str) -> EditVideoRequest:
    return EditVideoRequest(prompt=prompt, source_media_id=_CLIP)


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (MediaDownloadError(detail="reset", media_id=_CLIP), "snow"),
        (MediaDownloadError(detail="reset", media_id="another-new-clip"), "rain"),
        (_refused(_CLIP), "snow"),
        (WafRejectionError(detail="blocked"), "rain"),
    ],
)
def test_a_raised_in_place_edit_names_the_clip_only_when_flow_finished_it(
    tmp_path: Path, exc: Exception, expected: str
) -> None:
    db = tmp_path / "gflow.db"
    profile_dir = tmp_path / "profile_default"
    with DataStore.open(db) as store:
        repo = DataRepository(store)
        recorder = OperationRecorder(repo, prompt_mode="store")
        repo.upsert_profile("default", profile_dir)
        recorder.record_completed_video(
            profile_name="default",
            _profile_dir=profile_dir,
            request=_edit("rain"),
            result=VideoResult(
                status=VideoStatus(media_id=_CLIP, status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
                local_path=None,
            ),
        )
        recorder.record_failed_operation(
            profile_name="default",
            profile_dir=profile_dir,
            command="video edit",
            mode=OperationKind.EDIT,
            exc=exc,
            request=_edit("snow"),
            flow_media_ids=[_CLIP],
        )
    history = get_prompt_history(db_path=db, profile_name="default", media_id=_CLIP)
    assert history["submitted_prompt"] == expected


def test_of_two_operations_in_one_millisecond_the_later_written_is_the_latest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = iter(f"{n:03}" for n in range(999, 0, -1))  # the later the write, the lower the id
    monkeypatch.setattr("gflow_cli.data._recording_video._new_id", lambda: next(ids))
    db = tmp_path / "gflow.db"
    profile_dir = tmp_path / "profile_default"
    with DataStore.open(db) as store:
        repo = DataRepository(store)
        recorder = OperationRecorder(repo, prompt_mode="store")
        repo.upsert_profile("default", profile_dir)
        for prompt in ("rain", "snow"):
            recorder.record_completed_video(
                profile_name="default",
                _profile_dir=profile_dir,
                request=_edit(prompt),
                result=VideoResult(
                    status=VideoStatus(media_id=_CLIP, status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
                    local_path=None,
                ),
            )
        store.conn.execute("UPDATE operations SET started_at = '2026-12-24T00:00:00.000Z'")
        store.conn.commit()
        order = [r[0] for r in store.conn.execute("SELECT prompt FROM operations ORDER BY id")]
    assert order == ["snow", "rain"]
    history = get_prompt_history(db_path=db, profile_name="default", media_id=_CLIP)
    assert history["submitted_prompt"] == "snow"
    assert get_asset_prompt(db_path=db, media_id=_CLIP) == "snow"
