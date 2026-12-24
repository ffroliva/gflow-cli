"""Tests for image manifest parsing (TSV + JSON) and run_manifest_image_batch."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from structlog.testing import capture_logs

from gflow_cli.api.dto import GeneratedImage
from gflow_cli.errors import BatchIntegrityError, BatchPartialError, ConfigurationError
from gflow_cli.image_batch import (
    MAX_BATCH_PROMPTS,
    BatchPromptItem,
    parse_json_manifest,
    parse_manifest_file,
    parse_tsv_manifest,
    refuse_retired_rows,
    render_image_batch_summary,
    run_manifest_image_batch,
)

# ---------------------------------------------------------------------------
# FakeRecorder shared by recorder-integration tests
# ---------------------------------------------------------------------------


class FakeRecorder:
    def __init__(self) -> None:
        self.generated: list[dict] = []
        self.uploads: list[dict] = []
        self.closed = False
        self.fail_index: int | None = None  # if set, raise DataStoreError on that 0-based call
        # media_names the #281 pre-download guard should treat as already-recorded.
        self.recorded_media_ids: set[str] = set()

    def close(self) -> None:
        self.closed = True

    def record_upload_image(self, **kwargs):  # type: ignore[no-untyped-def]
        self.uploads.append(kwargs)

    def record_generated_images(self, **kwargs):  # type: ignore[no-untyped-def]
        idx = len(self.generated)
        self.generated.append(kwargs)
        if self.fail_index is not None and idx == self.fail_index:
            from gflow_cli.errors import DataStoreError

            raise DataStoreError(detail="boom", route="test")

    def is_media_recorded(self, *, profile_name: str, flow_media_id: str) -> bool:
        return flow_media_id in self.recorded_media_ids

    def verify_media_attribution(
        self, *, profile_name: str, images: Sequence[GeneratedImage]
    ) -> None:
        """Mirrors ``OperationRecorder.verify_media_attribution`` (issue #283)."""
        from gflow_cli.errors import MediaAttributionError

        already_recorded = [
            img.media_name
            for img in images
            if self.is_media_recorded(profile_name=profile_name, flow_media_id=img.media_name)
        ]
        if already_recorded:
            msg = (
                "the driver returned media that already exists in local history — "
                "wrong-media attribution (#281); nothing was downloaded: "
                f"{', '.join(already_recorded)}"
            )
            raise MediaAttributionError(msg)


# ---------------------------------------------------------------------------
# TSV parsing
# ---------------------------------------------------------------------------


class TestParseTsvManifest:
    def test_minimal_row(self) -> None:
        items = parse_tsv_manifest("a sunny beach\n")
        assert len(items) == 1
        assert items[0].text == "a sunny beach"
        assert items[0].count == 1  # default

    def test_count_column(self) -> None:
        items = parse_tsv_manifest("a beach\t4\n")
        assert items[0].count == 4

    def test_aspect_and_model_columns(self) -> None:
        items = parse_tsv_manifest("a beach\t2\t16:9\tnano-pro\n")
        assert items[0].count == 2
        assert items[0].aspect_ratio == "16:9"
        assert items[0].model == "nano-pro"

    def test_empty_optional_columns_use_defaults(self) -> None:
        items = parse_tsv_manifest("a beach\t\t\t\n")
        assert items[0].count == 1
        assert items[0].aspect_ratio == "9:16"
        assert items[0].model == "nano2"

    def test_skips_comments_and_blanks(self) -> None:
        text = "# header\n\na beach\t2\n# another comment\na forest\n"
        items = parse_tsv_manifest(text)
        assert len(items) == 2
        assert items[0].text == "a beach"
        assert items[1].text == "a forest"

    def test_default_count_override(self) -> None:
        items = parse_tsv_manifest("a beach\n", default_count=3)
        assert items[0].count == 3

    def test_invalid_count_raises(self) -> None:
        with pytest.raises(ConfigurationError, match="not an integer"):
            parse_tsv_manifest("a beach\tbad\n")

    def test_count_out_of_range_raises(self) -> None:
        with pytest.raises(ConfigurationError, match="count must be"):
            parse_tsv_manifest("a beach\t5\n")

    def test_invalid_aspect_raises(self) -> None:
        with pytest.raises(ConfigurationError, match="aspect_ratio"):
            parse_tsv_manifest("a beach\t1\t9:99\n")

    def test_invalid_model_raises(self) -> None:
        with pytest.raises(ConfigurationError, match="model"):
            parse_tsv_manifest("a beach\t1\t\tbogus-model\n")

    def test_empty_prompt_raises(self) -> None:
        with pytest.raises(ConfigurationError, match="prompt column is required"):
            parse_tsv_manifest("\t2\n")

    def test_too_many_prompts_raises(self) -> None:
        lines = "".join(f"prompt {i}\n" for i in range(MAX_BATCH_PROMPTS + 1))
        with pytest.raises(ConfigurationError, match=str(MAX_BATCH_PROMPTS)):
            parse_tsv_manifest(lines)

    def test_empty_manifest_raises(self) -> None:
        with pytest.raises(ConfigurationError, match="between 1 and"):
            parse_tsv_manifest("# only comments\n\n")

    def test_bom_stripped(self) -> None:
        items = parse_tsv_manifest("﻿a beach\n")
        assert items[0].text == "a beach"

    def test_indices_assigned_sequentially(self) -> None:
        text = "alpha\nbeta\ngamma\n"
        items = parse_tsv_manifest(text)
        assert [i.index for i in items] == [0, 1, 2]


# ---------------------------------------------------------------------------
# JSON parsing
# ---------------------------------------------------------------------------


class TestParseJsonManifest:
    def test_minimal_entry(self) -> None:
        data = [{"text": "a sunny beach"}]
        items = parse_json_manifest(data)
        assert items[0].text == "a sunny beach"
        assert items[0].count == 1

    def test_full_entry(self) -> None:
        data = [{"text": "a beach", "count": 4, "aspect_ratio": "16:9", "model": "nano-pro"}]
        items = parse_json_manifest(data)
        assert items[0].count == 4
        assert items[0].aspect_ratio == "16:9"
        assert items[0].model == "nano-pro"

    def test_default_count_override(self) -> None:
        data = [{"text": "a beach"}]
        items = parse_json_manifest(data, default_count=3)
        assert items[0].count == 3

    def test_entry_count_overrides_default(self) -> None:
        data = [{"text": "a beach", "count": 2}]
        items = parse_json_manifest(data, default_count=4)
        assert items[0].count == 2

    def test_not_a_list_raises(self) -> None:
        with pytest.raises(ConfigurationError, match="top-level array"):
            parse_json_manifest({"text": "a beach"})  # type: ignore[arg-type]

    def test_entry_not_a_dict_raises(self) -> None:
        with pytest.raises(ConfigurationError, match="must be an object"):
            parse_json_manifest(["not-a-dict"])  # type: ignore[list-item]

    def test_too_many_prompts_raises(self) -> None:
        data = [{"text": f"prompt {i}"} for i in range(MAX_BATCH_PROMPTS + 1)]
        with pytest.raises(ConfigurationError, match=str(MAX_BATCH_PROMPTS)):
            parse_json_manifest(data)

    def test_invalid_count_raises(self) -> None:
        with pytest.raises(ConfigurationError, match="count"):
            parse_json_manifest([{"text": "a beach", "count": 5}])


# ---------------------------------------------------------------------------
# parse_manifest_file dispatcher
# ---------------------------------------------------------------------------


class TestParseManifestFile:
    def test_tsv_dispatch(self, tmp_path: Path) -> None:
        f = tmp_path / "m.tsv"
        f.write_text("a beach\t2\n", encoding="utf-8")
        items = parse_manifest_file(f)
        assert items[0].count == 2

    def test_json_dispatch(self, tmp_path: Path) -> None:
        f = tmp_path / "m.json"
        f.write_text(json.dumps([{"text": "a beach", "count": 3}]), encoding="utf-8")
        items = parse_manifest_file(f)
        assert items[0].count == 3

    def test_unsupported_extension_raises(self, tmp_path: Path) -> None:
        f = tmp_path / "m.csv"
        f.write_text("a beach,2\n", encoding="utf-8")
        with pytest.raises(ConfigurationError, match="Unsupported manifest format"):
            parse_manifest_file(f)

    def test_missing_file_raises(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigurationError, match="not found"):
            parse_manifest_file(tmp_path / "ghost.tsv")

    def test_invalid_json_raises(self, tmp_path: Path) -> None:
        f = tmp_path / "m.json"
        f.write_text("{bad json}", encoding="utf-8")
        with pytest.raises(ConfigurationError, match="not valid JSON"):
            parse_manifest_file(f)

    def test_defaults_propagated(self, tmp_path: Path) -> None:
        f = tmp_path / "m.tsv"
        f.write_text("a beach\n", encoding="utf-8")
        items = parse_manifest_file(f, default_count=4, default_aspect_ratio="16:9")
        assert items[0].count == 4
        assert items[0].aspect_ratio == "16:9"


# ---------------------------------------------------------------------------
# run_manifest_image_batch
# ---------------------------------------------------------------------------


def _make_items(n: int = 2) -> tuple[BatchPromptItem, ...]:
    return tuple(
        BatchPromptItem(text=f"prompt {i}", count=1, index=i, output_filename=f"p{i}")
        for i in range(n)
    )


def _make_batch_factory(
    *,
    project_id: str = "shared-proj",
    fail_on_idx: int | None = None,
    returned: int | None = None,
) -> type:
    """Build a client factory stub whose transport implements generate_images_batch.

    ``returned``: if set, every ok row gets that many images instead of ``req.count``.

    ``fail_on_idx``: if set, the BatchSubmissionResult at that index will have
    status='fail'. This exercises the _download_results fail-row path.
    """
    from gflow_cli.api.dto import BatchSubmissionResult, GeneratedImage
    from gflow_cli.api.transports.ui_automation import UiAutomationTransport

    fake_image = GeneratedImage(
        media_name="m1",
        workflow_id="wf1",
        seed=1,
        prompt="p",
        model_name_type="NARWHAL",
        aspect_ratio="IMAGE_ASPECT_RATIO_PORTRAIT",
        fife_url="https://example.com/img.png",
        dimensions=(64, 64),
    )

    class _FakeTransport(UiAutomationTransport):
        def __init__(self) -> None:  # skip super().__init__ to avoid Playwright
            pass

    class _FakeClient:
        def __init__(self, **_: object) -> None:
            transport_instance = _FakeTransport()

            def make_results(prompts, **__):  # type: ignore[no-untyped-def]
                results = []
                for idx, req in enumerate(prompts):
                    if fail_on_idx is not None and idx == fail_on_idx:
                        results.append(
                            BatchSubmissionResult(
                                status="fail",
                                project_id=project_id,
                                prompt_idx=idx,
                                prompt_hash="deadbeef",
                                images=(),
                                error=None,
                            )
                        )
                    else:
                        results.append(
                            BatchSubmissionResult(
                                status="ok",
                                project_id=project_id,
                                prompt_idx=idx,
                                prompt_hash="aabbccdd",
                                images=(fake_image,)
                                * (req.count if returned is None else returned),
                            )
                        )
                return results

            async def _batch_impl(prompts, jitter_range, continue_on_error=False):  # type: ignore[no-untyped-def]
                return make_results(prompts)

            transport_instance.generate_images_batch = _batch_impl  # type: ignore[method-assign]
            self.transport = transport_instance

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *_: object) -> None:
            pass

        async def download_image(self, img: object, target: Path) -> Path:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"PNG")
            return target

    return _FakeClient


class TestRunManifestImageBatch:
    """Smoke-level tests using stub client factories."""

    async def test_calls_transport_once_and_downloads(self, tmp_path: Path) -> None:
        """Orchestrator calls transport.generate_images_batch exactly once, then
        downloads each ok-result's images via client.download_image."""
        factory = _make_batch_factory(project_id="proj-abc")

        outcomes = await run_manifest_image_batch(
            profile_dir=tmp_path,
            transport=None,
            prompts=_make_items(2),
            output_dir=tmp_path / "out",
            continue_on_error=False,
            jitter_range=(0.0, 0.0),
            client_factory=factory,
        )

        assert len(outcomes) == 2
        assert all(o.status == "ok" for o in outcomes)
        # Each outcome must have a saved file
        for o in outcomes:
            assert len(o.saved_paths) == 1
            assert o.saved_paths[0].exists()

    async def test_fail_row_produces_fail_outcome(self, tmp_path: Path) -> None:
        """A BatchSubmissionResult with status='fail' at idx=1 produces a fail outcome."""
        factory = _make_batch_factory(project_id="proj-abc", fail_on_idx=1)

        outcomes = await run_manifest_image_batch(
            profile_dir=tmp_path,
            transport=None,
            prompts=_make_items(3),
            output_dir=tmp_path / "out",
            continue_on_error=True,
            jitter_range=(0.0, 0.0),
            client_factory=factory,
        )

        assert len(outcomes) == 3
        assert outcomes[0].status == "ok"
        assert outcomes[1].status == "fail"
        assert outcomes[2].status == "ok"

    async def test_a_short_reply_is_an_ok_row_with_the_returned_images(
        self, tmp_path: Path
    ) -> None:
        """#1489: Flow returning 2 of 4 images is reported, not an integrity failure."""
        item = BatchPromptItem(text="p", count=4, index=0, output_filename="p0")

        (outcome,) = await run_manifest_image_batch(
            profile_dir=tmp_path,
            transport=None,
            prompts=(item,),
            output_dir=tmp_path / "out",
            continue_on_error=False,
            jitter_range=(0.0, 0.0),
            client_factory=_make_batch_factory(returned=2),
        )

        assert outcome.status == "ok"
        assert len(outcome.saved_paths) == 2
        assert len(outcome.images) == 2

    async def test_a_file_lost_after_download_still_fails_the_integrity_check(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Fewer saved files than images Flow returned is a delivery loss."""
        from gflow_cli import image_batch

        real = image_batch._download_item_images  # pyright: ignore[reportPrivateUsage]

        async def _drop_one(**kwargs: Any) -> list[Path]:
            saved = await real(**kwargs)
            saved.pop()
            return saved

        monkeypatch.setattr(image_batch, "_download_item_images", _drop_one)
        item = BatchPromptItem(text="p", count=4, index=0, output_filename="p0")

        with pytest.raises(BatchIntegrityError, match="expected 2 files, got 1"):
            await run_manifest_image_batch(
                profile_dir=tmp_path,
                transport=None,
                prompts=(item,),
                output_dir=tmp_path / "out",
                continue_on_error=False,
                jitter_range=(0.0, 0.0),
                client_factory=_make_batch_factory(returned=2),
            )

    async def test_wrong_transport_raises(self, tmp_path: Path) -> None:
        """A non-UiAutomation transport raises RuntimeError."""

        class _WrongTransport:
            pass

        class _WrongClient:
            def __init__(self, **_: object) -> None:
                self.transport = _WrongTransport()

            async def __aenter__(self) -> _WrongClient:
                return self

            async def __aexit__(self, *_: object) -> None:
                pass

        import pytest

        with pytest.raises(RuntimeError, match="ui_automation"):
            await run_manifest_image_batch(
                profile_dir=tmp_path,
                transport=None,
                prompts=_make_items(1),
                output_dir=tmp_path / "out",
                continue_on_error=False,
                client_factory=_WrongClient,
            )


# ---------------------------------------------------------------------------
# Malformed-row negative fixtures (Wave 3 Task 3.3)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "row, expected_substring",
    [
        ("prompt with bad count\tnot-a-number", "count"),
        ("prompt with bad aspect\t1\t9999:9999", "aspect"),
        ("prompt with unknown model\t1\t16:9\timaginary-model", "model"),
    ],
)
def test_manifest_invalid_row_pins_specific_error(row: str, expected_substring: str) -> None:
    """Each malformed row must surface the field name in the error message."""
    with pytest.raises(ConfigurationError) as exc_info:
        parse_tsv_manifest(
            row + "\n",
            default_count=1,
            default_aspect_ratio="16:9",
            default_model="nano2",
            source_label="<test>",
        )
    assert expected_substring in str(exc_info.value).lower(), exc_info.value


def test_manifest_dispatcher_raises_on_invalid_fixture() -> None:
    """End-to-end: the committed sample_batch_invalid.tsv must raise."""
    fixture = Path("test_assets/sample_batch_invalid.tsv")
    assert fixture.is_file(), "fixture must be committed"
    with pytest.raises(ConfigurationError):
        parse_manifest_file(fixture)


# ---------------------------------------------------------------------------
# OperationRecorder integration tests for run_manifest_image_batch
# ---------------------------------------------------------------------------


def _make_recorder_batch_factory(
    *,
    project_id: str = "flow-project-batch",
    n_rows: int = 2,
    fail_download_on_idx: int | None = None,
) -> type:
    """Build a client factory for recorder-integration tests.

    ``fail_download_on_idx``: if set, ``download_image`` raises on that row index
    to exercise the partial-results + recorder path.
    """
    from gflow_cli.api.dto import BatchSubmissionResult, GeneratedImage
    from gflow_cli.api.transports.ui_automation import UiAutomationTransport

    fake_image = GeneratedImage(
        media_name="m1",
        workflow_id="wf1",
        seed=1,
        prompt="p",
        model_name_type="NARWHAL",
        aspect_ratio="IMAGE_ASPECT_RATIO_PORTRAIT",
        fife_url="https://example.com/img.png",
        dimensions=(64, 64),
    )

    class _FakeTransport(UiAutomationTransport):
        def __init__(self) -> None:
            pass

    class _FakeClient:
        def __init__(self, **_: object) -> None:
            transport_instance = _FakeTransport()
            _n = n_rows

            async def _batch_impl(prompts, jitter_range, continue_on_error=False):  # type: ignore[no-untyped-def]
                results = []
                for idx, req in enumerate(prompts):
                    results.append(
                        BatchSubmissionResult(
                            status="ok",
                            project_id=project_id,
                            prompt_idx=idx,
                            prompt_hash="aabbccdd",
                            images=(fake_image,) * req.count,
                        )
                    )
                return results

            transport_instance.generate_images_batch = _batch_impl  # type: ignore[method-assign]
            self.transport = transport_instance
            self._download_call_idx = 0

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *_: object) -> None:
            pass

        async def download_image(self, img: object, target: Path) -> Path:
            idx = self._download_call_idx
            self._download_call_idx += 1
            if fail_download_on_idx is not None and idx == fail_download_on_idx:
                raise RuntimeError(f"simulated download failure at idx {idx}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"PNG")
            return target

    return _FakeClient


class TestRunManifestImageBatchRecorder:
    @pytest.mark.asyncio
    async def test_run_manifest_image_batch_records_each_row(self, tmp_path: Path) -> None:
        """Recorder receives one entry per ok row with correct fields."""
        recorder = FakeRecorder()
        factory = _make_recorder_batch_factory(project_id="flow-project-batch", n_rows=2)
        items = _make_items(2)

        await run_manifest_image_batch(
            profile_dir=tmp_path,
            transport=None,
            prompts=items,
            output_dir=tmp_path / "out",
            continue_on_error=True,
            jitter_range=(0.0, 0.0),
            client_factory=factory,
            profile_name="default",
            recorder=recorder,
        )

        assert len(recorder.generated) == 2
        for rec in recorder.generated:
            assert rec["profile_name"] == "default"
            assert rec["operation_kind"] == "t2i"
            assert rec["input_media_ids"] == []
            assert rec["project"].project_id == "flow-project-batch"
            assert rec["project"].title == "gflow-cli image batch"

    @pytest.mark.asyncio
    async def test_run_manifest_image_batch_records_partial_results_before_re_raise(
        self, tmp_path: Path
    ) -> None:
        """Row 0 is recorded before BatchPartialError is re-raised on row 1 download failure."""

        # Make transport return 2 ok results, but download fails on idx 1 (row 1's image)
        recorder = FakeRecorder()
        items = _make_items(2)

        # The batch raises BatchPartialError because download fails mid-way.
        # We need to make the transport itself raise BatchPartialError with partial results.
        # Since our factory raises RuntimeError on download, we need a different approach:
        # patch _download_results to simulate the BatchPartialError path.

        # Actually: the fail_download_on_idx raises RuntimeError inside _download_results,
        # which is NOT caught as BatchPartialError — that path is only for transport failures.
        # For this test, we simulate a transport-level BatchPartialError.

        from gflow_cli.api.dto import BatchSubmissionResult, GeneratedImage
        from gflow_cli.api.transports.ui_automation import UiAutomationTransport

        fake_image = GeneratedImage(
            media_name="m1",
            workflow_id="wf1",
            seed=1,
            prompt="p",
            model_name_type="NARWHAL",
            aspect_ratio="IMAGE_ASPECT_RATIO_PORTRAIT",
            fife_url="https://example.com/img.png",
            dimensions=(64, 64),
        )

        ok_result = BatchSubmissionResult(
            status="ok",
            project_id="flow-project-batch",
            prompt_idx=0,
            prompt_hash="aabbccdd",
            images=(fake_image,),
        )

        class _FakeTransport(UiAutomationTransport):
            def __init__(self) -> None:
                pass

        class _PartialClient:
            def __init__(self, **_: object) -> None:
                transport_instance = _FakeTransport()

                async def _batch_impl(prompts, jitter_range, continue_on_error=False):  # type: ignore[no-untyped-def]
                    raise BatchPartialError(
                        detail="fail-fast",
                        route="test",
                        partial_results=(ok_result,),
                    )

                transport_instance.generate_images_batch = _batch_impl  # type: ignore[method-assign]
                self.transport = transport_instance

            async def __aenter__(self) -> _PartialClient:
                return self

            async def __aexit__(self, *_: object) -> None:
                pass

            async def download_image(self, img: object, target: Path) -> Path:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"PNG")
                return target

        with pytest.raises(BatchPartialError):
            await run_manifest_image_batch(
                profile_dir=tmp_path,
                transport=None,
                prompts=items,
                output_dir=tmp_path / "out",
                continue_on_error=False,
                jitter_range=(0.0, 0.0),
                client_factory=_PartialClient,
                profile_name="default",
                recorder=recorder,
            )

        # Recorder must have captured the salvaged row before re-raise
        assert len(recorder.generated) == 1
        assert recorder.generated[0]["profile_name"] == "default"
        assert recorder.generated[0]["project"].project_id == "flow-project-batch"


# ---------------------------------------------------------------------------
# #281 — pre-download attribution guard + collision escalation
# (run_manifest_image_batch shares the recorder.record_generated_images path
# with cli_image._run_t2i / _run_i2i, so it needs the same two defense layers.)
# ---------------------------------------------------------------------------


class TestRunManifestImageBatchAttributionGuard:
    @pytest.mark.asyncio
    async def test_guard_raises_before_download_when_media_already_recorded(
        self, tmp_path: Path
    ) -> None:
        """continue_on_error=False: the guard must still abort the whole batch."""
        from gflow_cli.errors import MediaAttributionError

        recorder = FakeRecorder()
        recorder.recorded_media_ids = {"m1"}
        factory = _make_recorder_batch_factory(project_id="flow-project-batch", n_rows=1)
        items = _make_items(1)
        out_dir = tmp_path / "out"

        with pytest.raises(MediaAttributionError, match="m1"):
            await run_manifest_image_batch(
                profile_dir=tmp_path,
                transport=None,
                prompts=items,
                output_dir=out_dir,
                continue_on_error=False,
                jitter_range=(0.0, 0.0),
                client_factory=factory,
                profile_name="default",
                recorder=recorder,
            )

        # Nothing should have been downloaded OR recorded for the guarded row.
        assert recorder.generated == []
        assert list(out_dir.rglob("*.png")) == []

    @pytest.mark.asyncio
    async def test_guard_collision_becomes_fail_outcome_when_continue_on_error(
        self, tmp_path: Path
    ) -> None:
        """continue_on_error=True (Fix #281/#282 review): a single-row
        collision must NOT propagate out of run_manifest_image_batch — it
        becomes a 'fail' BatchOutcome, and nothing is downloaded/recorded for
        that row, exactly as when continue_on_error=False."""
        recorder = FakeRecorder()
        recorder.recorded_media_ids = {"m1"}
        factory = _make_recorder_batch_factory(project_id="flow-project-batch", n_rows=1)
        items = _make_items(1)
        out_dir = tmp_path / "out"

        outcomes = await run_manifest_image_batch(
            profile_dir=tmp_path,
            transport=None,
            prompts=items,
            output_dir=out_dir,
            continue_on_error=True,
            jitter_range=(0.0, 0.0),
            client_factory=factory,
            profile_name="default",
            recorder=recorder,
        )

        assert len(outcomes) == 1
        assert outcomes[0].status == "fail"
        assert "m1" in (outcomes[0].error or "")
        assert recorder.generated == []
        assert list(out_dir.rglob("*.png")) == []

    @pytest.mark.asyncio
    async def test_guard_passes_when_nothing_recorded(self, tmp_path: Path) -> None:
        """Regression guard: an unrelated media_name must not trip the check."""
        recorder = FakeRecorder()
        recorder.recorded_media_ids = {"some-other-media"}
        factory = _make_recorder_batch_factory(project_id="flow-project-batch", n_rows=1)
        items = _make_items(1)

        outcomes = await run_manifest_image_batch(
            profile_dir=tmp_path,
            transport=None,
            prompts=items,
            output_dir=tmp_path / "out",
            continue_on_error=True,
            jitter_range=(0.0, 0.0),
            client_factory=factory,
            profile_name="default",
            recorder=recorder,
        )

        assert all(o.status == "ok" for o in outcomes)
        assert len(recorder.generated) == 1

    @pytest.mark.asyncio
    async def test_data_integrity_error_escalates_to_media_attribution_error(
        self, tmp_path: Path
    ) -> None:
        """Layer-3 collision escalation, continue_on_error=False: the row's
        file IS downloaded (record happens after download), but a
        DataIntegrityError on the persistence write must surface as
        MediaAttributionError, not a silent warning — and still abort the
        whole batch when continue_on_error is False."""
        from gflow_cli.errors import DataIntegrityError, MediaAttributionError

        class _RaisingRecorder(FakeRecorder):
            def record_generated_images(self, **kwargs: object) -> None:
                raise DataIntegrityError(
                    detail="UNIQUE constraint failed: assets.profile_name, assets.flow_media_id",
                    route="data.upsert_asset",
                )

        recorder = _RaisingRecorder()
        factory = _make_recorder_batch_factory(project_id="flow-project-batch", n_rows=1)
        items = _make_items(1)
        out_dir = tmp_path / "out"

        with pytest.raises(MediaAttributionError, match="m1"):
            await run_manifest_image_batch(
                profile_dir=tmp_path,
                transport=None,
                prompts=items,
                output_dir=out_dir,
                continue_on_error=False,
                jitter_range=(0.0, 0.0),
                client_factory=factory,
                profile_name="default",
                recorder=recorder,
            )

        # The file was already saved to disk before the persistence write failed.
        assert list(out_dir.rglob("*.png"))

    @pytest.mark.asyncio
    async def test_data_integrity_error_becomes_fail_outcome_when_continue_on_error(
        self, tmp_path: Path
    ) -> None:
        """Same Layer-3 collision escalation as above, but continue_on_error=True
        (Fix #281/#282 review): must NOT propagate — becomes a 'fail' outcome."""
        from gflow_cli.errors import DataIntegrityError

        class _RaisingRecorder(FakeRecorder):
            def record_generated_images(self, **kwargs: object) -> None:
                raise DataIntegrityError(
                    detail="UNIQUE constraint failed: assets.profile_name, assets.flow_media_id",
                    route="data.upsert_asset",
                )

        recorder = _RaisingRecorder()
        factory = _make_recorder_batch_factory(project_id="flow-project-batch", n_rows=1)
        items = _make_items(1)
        out_dir = tmp_path / "out"

        outcomes = await run_manifest_image_batch(
            profile_dir=tmp_path,
            transport=None,
            prompts=items,
            output_dir=out_dir,
            continue_on_error=True,
            jitter_range=(0.0, 0.0),
            client_factory=factory,
            profile_name="default",
            recorder=recorder,
        )

        assert len(outcomes) == 1
        assert outcomes[0].status == "fail"
        assert "m1" in (outcomes[0].error or "")
        # The file was already saved to disk before the persistence write failed.
        assert list(out_dir.rglob("*.png"))


class TestRunManifestImageBatchContinueOnErrorMultiRow:
    """Fix #281/#282 review: under continue_on_error=True, a
    MediaAttributionError collision on ONE row of a multi-row batch must not
    abort the whole batch — the colliding row is marked 'fail' and every
    other row's outcome survives, and the summary still renders."""

    @staticmethod
    def _make_per_row_media_factory(
        *, project_id: str = "flow-project-batch", n_rows: int = 3
    ) -> type:
        """Like ``_make_recorder_batch_factory`` but each row's image gets a
        UNIQUE ``media_name`` (``f"m{idx}"``) instead of sharing one fake
        image — needed so only ONE row of a multi-row batch collides."""
        from gflow_cli.api.dto import BatchSubmissionResult, GeneratedImage
        from gflow_cli.api.transports.ui_automation import UiAutomationTransport

        class _FakeTransport(UiAutomationTransport):
            def __init__(self) -> None:
                pass

        class _FakeClient:
            def __init__(self, **_: object) -> None:
                transport_instance = _FakeTransport()

                async def _batch_impl(prompts, jitter_range, continue_on_error=False):  # type: ignore[no-untyped-def]
                    results = []
                    for idx, _req in enumerate(prompts):
                        img = GeneratedImage(
                            media_name=f"m{idx}",
                            workflow_id=f"wf{idx}",
                            seed=1,
                            prompt="p",
                            model_name_type="NARWHAL",
                            aspect_ratio="IMAGE_ASPECT_RATIO_PORTRAIT",
                            fife_url="https://example.com/img.png",
                            dimensions=(64, 64),
                        )
                        results.append(
                            BatchSubmissionResult(
                                status="ok",
                                project_id=project_id,
                                prompt_idx=idx,
                                prompt_hash="aabbccdd",
                                images=(img,),
                            ),
                        )
                    return results

                transport_instance.generate_images_batch = _batch_impl  # type: ignore[method-assign]
                self.transport = transport_instance

            async def __aenter__(self) -> _FakeClient:
                return self

            async def __aexit__(self, *_: object) -> None:
                pass

            async def download_image(self, img: object, target: Path) -> Path:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"PNG")
                return target

        return _FakeClient

    @pytest.mark.asyncio
    async def test_middle_row_collision_does_not_abort_batch(self, tmp_path: Path) -> None:
        recorder = FakeRecorder()
        recorder.recorded_media_ids = {"m1"}  # only row index 1 collides
        factory = self._make_per_row_media_factory(project_id="flow-project-batch", n_rows=3)
        items = _make_items(3)

        outcomes = await run_manifest_image_batch(
            profile_dir=tmp_path,
            transport=None,
            prompts=items,
            output_dir=tmp_path / "out",
            continue_on_error=True,
            jitter_range=(0.0, 0.0),
            client_factory=factory,
            profile_name="default",
            recorder=recorder,
        )

        assert len(outcomes) == 3
        assert outcomes[0].status == "ok"
        assert outcomes[1].status == "fail"
        assert "m1" in (outcomes[1].error or "")
        assert outcomes[2].status == "ok"
        # Only the non-colliding rows were recorded.
        assert len(recorder.generated) == 2

        # The summary must still render (no exception) with a non-zero exit code.
        exit_code = render_image_batch_summary(outcomes, title="test")
        assert exit_code != 0

    @pytest.mark.asyncio
    async def test_middle_row_collision_still_aborts_when_continue_on_error_false(
        self, tmp_path: Path
    ) -> None:
        from gflow_cli.errors import MediaAttributionError

        recorder = FakeRecorder()
        recorder.recorded_media_ids = {"m1"}
        factory = self._make_per_row_media_factory(project_id="flow-project-batch", n_rows=3)
        items = _make_items(3)

        with pytest.raises(MediaAttributionError, match="m1"):
            await run_manifest_image_batch(
                profile_dir=tmp_path,
                transport=None,
                prompts=items,
                output_dir=tmp_path / "out",
                continue_on_error=False,
                jitter_range=(0.0, 0.0),
                client_factory=factory,
                profile_name="default",
                recorder=recorder,
            )


@pytest.mark.usefixtures("no_retired_models")
def test_a_batch_on_a_retiring_model_warns_once(tmp_path: Path) -> None:
    items = tuple(BatchPromptItem(text=t, model="nano-pro") for t in ("one", "two"))
    with capture_logs() as logs:
        refuse_retired_rows(tmp_path, items, warn=True)
    assert [e["model"] for e in logs if e["event"] == "model.retiring"] == ["GEM_PIX_2"]


class _FailingFirstDownloadClient:
    """Download client whose first image download raises a network error."""

    def __init__(self) -> None:
        self.calls = 0

    async def download_image(self, img: Any, target: Path) -> Path:
        from gflow_cli.errors import MediaDownloadError

        self.calls += 1
        if self.calls == 1:
            raise MediaDownloadError("connection lost")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"png")
        return target


class TestDownloadFailureContinues:
    @pytest.mark.asyncio
    async def test_failed_download_is_recorded_and_next_row_continues(self, tmp_path: Path) -> None:
        from gflow_cli.api.dto import BatchSubmissionResult
        from gflow_cli.image_batch import _download_results

        items = _make_items(2)
        results = [
            BatchSubmissionResult(
                status="ok",
                project_id="proj",
                prompt_idx=i,
                prompt_hash=f"h{i}",
                images=(
                    GeneratedImage(
                        media_name=f"media-{i}",
                        workflow_id=f"wf{i}",
                        dimensions=(64, 64),
                        fife_url=f"https://example.invalid/{i}",
                        seed=i,
                        prompt=f"prompt {i}",
                        model_name_type="NARWHAL",
                        aspect_ratio="IMAGE_ASPECT_RATIO_LANDSCAPE",
                    ),
                ),
            )
            for i in range(2)
        ]
        outcomes = await _download_results(
            client=_FailingFirstDownloadClient(),
            prompts=items,
            results=results,
            output_dir=tmp_path,
            continue_on_error=True,
        )
        assert [o.status for o in outcomes] == ["fail", "ok"]
        assert "MediaDownloadError" in (outcomes[0].error or "")
        assert outcomes[0].exit_code == 6
        assert (tmp_path / "p1_0.png").read_bytes() == b"png"

    @pytest.mark.asyncio
    async def test_failed_download_aborts_without_continue_on_error(self, tmp_path: Path) -> None:
        from gflow_cli.api.dto import BatchSubmissionResult
        from gflow_cli.errors import MediaDownloadError
        from gflow_cli.image_batch import _download_results

        result = BatchSubmissionResult(
            status="ok",
            project_id="proj",
            prompt_idx=0,
            prompt_hash="h0",
            images=(
                GeneratedImage(
                    media_name="media-0",
                    workflow_id="wf0",
                    dimensions=(64, 64),
                    fife_url="https://example.invalid/0",
                    seed=0,
                    prompt="prompt 0",
                    model_name_type="NARWHAL",
                    aspect_ratio="IMAGE_ASPECT_RATIO_LANDSCAPE",
                ),
            ),
        )
        with pytest.raises(MediaDownloadError):
            await _download_results(
                client=_FailingFirstDownloadClient(),
                prompts=_make_items(1),
                results=[result],
                output_dir=tmp_path,
                continue_on_error=False,
            )
