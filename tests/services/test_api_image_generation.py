"""The API image use case, driven through a fake image provider."""

from __future__ import annotations

import asyncio
import functools
import hashlib
import io
import json
import os
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from gflow_cli import telemetry
from gflow_cli.api.dto import GenerationCheckpoint
from gflow_cli.api.image import (
    AgentInstruction,
    Aspect,
    GenerateImageRequest,
    ImageRef,
    Model,
    ThinkingLevel,
    describe_result_warning,
)
from gflow_cli.config import Settings
from gflow_cli.data.models import AssetKind, AssetRecord, LocalFileRecord
from gflow_cli.data.recorder import OperationRecorder
from gflow_cli.errors import (
    ConfigurationError,
    DataStoreError,
    GFlowError,
    NetworkError,
    RateLimitError,
    TaskCancelledError,
    TransportTimeoutError,
    WireFormatError,
    exit_code_for,
)
from gflow_cli.services import media_recovery
from gflow_cli.services.api_image_generation import generate_api_images
from gflow_cli.services.image_ports import GEMINI_PROFILE, ImageCall, ImageResult


@functools.lru_cache(maxsize=16)
def _encoded_image(fmt: str, width: int, height: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), (10, 20, 30)).save(buf, format=fmt)
    return buf.getvalue()


def _png(width: int = 768, height: int = 1376) -> bytes:
    return _encoded_image("PNG", width, height)


_JPEG = _encoded_image("JPEG", 16, 16)
_WEBP = _encoded_image("WEBP", 16, 16)


def _error(cls: type[GFlowError], charged: str, *, status: int | None = None) -> GFlowError:
    error = cls("refused", status=status)
    error.charged = charged  # type: ignore[assignment]
    error.next_action = "fix_input" if charged == "no" else "reconcile"
    return error


@dataclass
class FakeProvider:
    """Answers each call with the next scripted result or exception."""

    script: list[ImageResult | BaseException] = field(default_factory=list[Any])
    calls: list[ImageCall] = field(default_factory=list[ImageCall])
    events: list[str] | None = None

    async def generate(self, call: ImageCall) -> ImageResult:
        self.calls.append(call)
        if self.events is not None:
            self.events.append("generate")
        item = self.script.pop(0) if self.script else _result()
        if isinstance(item, BaseException):
            raise item
        return item


def _result(data: bytes | None = None, interaction: str | None = "int-1") -> ImageResult:
    return ImageResult(data or _png(), "image/png", interaction, {"total_tokens": 7})


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(  # pyright: ignore[reportCallIssue]
        _env_file=None,
        home=tmp_path / "home",
        output_dir=tmp_path / "out",
        storage_uri=None,
        gemini_store=True,
        history_prompts="store",
    )


def _request(**kw: Any) -> GenerateImageRequest:
    kw.setdefault("prompt", "a red fox")
    kw.setdefault("model", Model.NARWHAL)
    kw.setdefault("aspect", Aspect.PORTRAIT)
    return GenerateImageRequest(**kw)


def _run(
    provider: FakeProvider,
    request: GenerateImageRequest,
    settings: Settings,
    *,
    count: int = 1,
    out: Path | None = None,
    output_file: Path | None = None,
    observe: Any = None,
) -> Any:
    kwargs: dict[str, Any] = {} if observe is None else {"observe": observe}
    return asyncio.run(
        generate_api_images(
            provider,
            request,
            count=count,
            out=out,
            output_file=output_file,
            settings=settings,
            command="image t2i",
            **kwargs,
        )
    )


def _operations(settings: Settings) -> list[dict[str, Any]]:
    recorder = OperationRecorder.open(settings)
    try:
        rows = recorder.repository.store.conn.execute(
            "SELECT * FROM operations ORDER BY started_at"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        recorder.close()


def _no_operation(settings: Settings) -> bool:
    return not settings.resolved_db_path().exists() or _operations(settings) == []


def _catalog_asset(
    settings: Settings,
    tmp_path: Path,
    *,
    media_id: str,
    kind: AssetKind = AssetKind.IMAGE,
    profile: str = "default",
    data: bytes | None = None,
    metadata: dict[str, Any] | None = None,
    model: str | None = None,
    with_file: bool = True,
) -> str:
    recorder = OperationRecorder.open(settings)
    try:
        repo = recorder.repository
        repo.upsert_profile(profile, tmp_path / f"profile_{profile}")
        asset_id = f"asset-{media_id}"
        repo.upsert_asset(
            AssetRecord(
                id=asset_id,
                profile_name=profile,
                flow_project_id=None,
                flow_media_id=media_id,
                flow_workflow_id=None,
                flow_media_generation_id=None,
                kind=kind,
                status="ready",
                model=model,
                aspect_ratio=None,
                width=None,
                height=None,
                duration_seconds=None,
                seed=None,
                metadata_json=metadata or {},
            )
        )
        if with_file:
            body = data or _png(10, 10)
            path = tmp_path / f"{media_id}.png"
            path.write_bytes(body)
            repo.upsert_local_file(
                LocalFileRecord(
                    id=f"file-{media_id}",
                    profile_name=profile,
                    asset_id=asset_id,
                    path=path.resolve(),
                    media_type="image/png",
                    bytes=len(body),
                    sha256=hashlib.sha256(body).hexdigest(),
                    storage_provider=None,
                    cloud_uri=None,
                )
            )
        return asset_id
    finally:
        recorder.close()


def _gemini_asset(
    settings: Settings,
    tmp_path: Path,
    *,
    stored: bool = True,
    model: str = Model.NARWHAL.value,
    with_file: bool = True,
) -> str:
    _catalog_asset(
        settings,
        tmp_path,
        media_id="gem-1",
        profile=GEMINI_PROFILE,
        metadata={"provider": "gemini", "interaction_id": "int-old", "stored": stored},
        model=model,
        with_file=with_file,
    )
    return "gem-1"


# --- refusals before any call -------------------------------------------------------------


@pytest.mark.parametrize(
    "fields",
    [
        {"reference_entities": ("ent-1",)},
        {"reference_entities": ("ent-1",), "reference_entity_names": ("Ada",)},
        {"instructions": (AgentInstruction(text="be bold"),)},
        {"ui_mode": "agentic"},
        {"thinking_level": ThinkingLevel.HIGH},
        {"prompt": "a portrait of @Ada"},
    ],
)
def test_flow_only_fields_refused_before_any_call(
    settings: Settings, fields: dict[str, Any]
) -> None:
    provider = FakeProvider()
    with pytest.raises(ConfigurationError) as info:
        _run(provider, _request(**fields), settings)
    assert exit_code_for(info.value) == 11
    assert info.value.charged == "no"
    assert provider.calls == []
    assert _no_operation(settings)


def test_refusal_names_each_flow_feature_once(settings: Settings) -> None:
    fields = {"reference_entities": ("id",), "reference_entity_names": ("Ada",)}
    with pytest.raises(ConfigurationError) as info:
        _run(FakeProvider(), _request(**fields), settings)
    assert str(info.value).count("a character reference") == 1


def test_tool_rewrite_refused_before_any_call(settings: Settings) -> None:
    from gflow_cli.tools.invocation import AppliedTool

    tool = AppliedTool.__new__(AppliedTool)  # only its presence matters here
    provider = FakeProvider()
    with pytest.raises(ConfigurationError, match="a prompt tool"):
        _run(provider, _request(tool=tool), settings)
    assert provider.calls == []


def test_imagen4_refused_before_any_record_or_checkpoint(settings: Settings) -> None:
    provider = FakeProvider()
    seen: list[GenerationCheckpoint] = []
    with pytest.raises(ConfigurationError) as info:
        _run(provider, _request(model=Model.IMAGEN_3_5), settings, observe=seen.append)
    assert exit_code_for(info.value) == 11
    assert provider.calls == [] and seen == []
    assert _no_operation(settings)


@pytest.mark.parametrize(
    ("model", "api_name"),
    [
        (Model.NARWHAL, "nano2"),
        (Model.BELUGA_THINKING_MED, "nano3"),
        (Model.GEM_PIX_2, "nano-pro"),
        (Model.HARBOR_SEAL, "nano2-lite"),
    ],
)
def test_models_map_to_the_port_names(settings: Settings, model: Model, api_name: str) -> None:
    provider = FakeProvider()
    _run(provider, _request(model=model, aspect=Aspect.LANDSCAPE), settings)
    assert provider.calls[0].model == api_name
    assert provider.calls[0].aspect == "16:9"
    assert provider.calls[0].prompt == "a red fox"


def test_flows_retirement_never_refuses_the_gemini_api(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2068: every profile's catalog shows Nano Banana Pro gone; the API keeps its own schedule."""
    from datetime import UTC, datetime

    from gflow_cli.api.model_catalog import CatalogSnapshot, FamilySnapshot
    from gflow_cli.services import model_catalog
    from tests._catalog_costs import LIVE_KEYS

    gone = CatalogSnapshot(
        observed_at=datetime.now(UTC),
        families=(FamilySnapshot("beluga_display", None),),
        listed=frozenset(LIVE_KEYS),
    )
    monkeypatch.setattr(model_catalog, "load_snapshot", lambda *_a, **_k: gone)
    provider = FakeProvider()
    _run(provider, _request(model=Model.GEM_PIX_2), settings)  # today is past 2026-12-22
    assert provider.calls[0].model == "nano-pro"


# --- local references ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "mime"), [(_png(), "image/png"), (_JPEG, "image/jpeg"), (_WEBP, "image/webp")]
)
def test_reference_formats_accepted(
    settings: Settings, tmp_path: Path, body: bytes, mime: str
) -> None:
    ref = tmp_path / "ref.img"
    ref.write_bytes(body)
    provider = FakeProvider()
    _run(provider, _request(ref_paths=(ref,)), settings)
    [sent] = provider.calls[0].references
    assert (sent.data, sent.mime_type) == (body, mime)
    assert provider.calls[0].previous_interaction_id is None


def test_reference_checks(settings: Settings, tmp_path: Path) -> None:
    big = tmp_path / "big.png"
    with big.open("wb") as fh:
        fh.write(_png())
        fh.truncate(14 * 1024 * 1024 + 1)
    gif = tmp_path / "anim.png"
    gif.write_bytes(b"GIF89a" + b"\x00" * 64)
    text = tmp_path / "notes.png"
    text.write_bytes(b"hello world, not an image")
    missing = tmp_path / "gone.png"
    for refs in ((big,), (gif,), (text,), (missing,)):
        provider = FakeProvider()
        with pytest.raises(ConfigurationError) as info:
            _run(provider, _request(ref_paths=refs), settings)
        assert exit_code_for(info.value) == 11, refs
        assert info.value.charged == "no"
        assert provider.calls == []
    assert _no_operation(settings)
    # The model cap: the request itself refuses a fourth reference for nano2-lite.
    with pytest.raises(ValueError, match="at most 3"):
        _request(model=Model.HARBOR_SEAL, ref_paths=(gif, gif, gif, gif))


def test_unreadable_reference_is_an_uncharged_typed_refusal(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ref = tmp_path / "private.png"
    ref.write_bytes(_png())
    real_open = Path.open

    def unreadable(path: Path, *args: Any, **kwargs: Any):
        if path == ref:
            raise PermissionError("denied")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", unreadable)
    provider = FakeProvider()
    with pytest.raises(ConfigurationError) as caught:
        _run(provider, _request(ref_paths=(ref,)), settings)
    assert caught.value.charged == "no"
    assert provider.calls == []


def test_total_reference_size_is_checked_before_any_read(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    halves = []
    for name in ("a.png", "b.png"):
        path = tmp_path / name
        with path.open("wb") as fh:
            fh.write(_png())
            fh.truncate(8 * 1024 * 1024)
        halves.append(path)
    read_all = Path.read_bytes

    def refuse(self: Path) -> bytes:
        if self in halves:
            raise AssertionError("read in full before the size check")
        return read_all(self)

    monkeypatch.setattr(Path, "read_bytes", refuse)
    provider = FakeProvider()
    with pytest.raises(ConfigurationError, match="14 MB"):
        _run(provider, _request(ref_paths=tuple(halves)), settings)
    assert provider.calls == []


def test_reference_at_total_size_limit_is_accepted(settings: Settings, tmp_path: Path) -> None:
    path = tmp_path / "at-limit.png"
    with path.open("wb") as fh:
        fh.write(_png())
        fh.truncate(14 * 1024 * 1024)
    provider = FakeProvider()
    outcome = _run(provider, _request(ref_paths=(path,)), settings)
    assert len(outcome.saved_paths) == 1
    assert len(provider.calls[0].references[0].data) == 14 * 1024 * 1024


# --- catalog references --------------------------------------------------------------------


def test_catalog_reference(settings: Settings, tmp_path: Path) -> None:
    # A Flow image: its local copy's bytes are sent.
    flow_asset = _catalog_asset(settings, tmp_path, media_id="flow-1", data=_png(10, 10))
    provider = FakeProvider()
    _run(provider, _request(refs=(ImageRef(name="flow-1"),)), settings)
    [sent] = provider.calls[0].references
    assert sent.data == _png(10, 10)
    assert provider.calls[0].previous_interaction_id is None
    op = _operations(settings)[-1]
    recorder = OperationRecorder.open(settings)
    try:
        links = recorder.repository.store.conn.execute(
            "SELECT asset_id FROM operation_assets WHERE operation_id = ? AND role = 'input'",
            (op["id"],),
        ).fetchall()
    finally:
        recorder.close()
    assert [r["asset_id"] for r in links] == [flow_asset]
    assert op["mode"] == "i2i"


def test_catalog_reference_continues_a_stored_interaction(
    settings: Settings, tmp_path: Path
) -> None:
    media = _gemini_asset(settings, tmp_path)
    provider = FakeProvider()
    _run(provider, _request(refs=(ImageRef(name=media),)), settings)
    assert provider.calls[0].previous_interaction_id == "int-old"
    assert provider.calls[0].references == ()


def test_catalog_reference_resends_bytes_once_when_the_interaction_is_gone(
    settings: Settings, tmp_path: Path
) -> None:
    media = _gemini_asset(settings, tmp_path)
    gone = _error(ConfigurationError, "no", status=404)
    provider = FakeProvider(script=[gone, _result(), _result()])
    seen: list[GenerationCheckpoint] = []
    outcome = _run(
        provider, _request(refs=(ImageRef(name=media),)), settings, count=2, observe=seen.append
    )
    assert len(outcome.saved_paths) == 2
    first, resend, second = provider.calls
    assert first.previous_interaction_id == "int-old"
    assert resend.previous_interaction_id is None and resend.references[0].data == _png(10, 10)
    assert second.previous_interaction_id is None and second.references
    assert [cp.phase for cp in seen][:3] == [
        "submit_attempted",
        "submit_refused",
        "submit_attempted",
    ]


def test_catalog_reference_404_without_a_local_copy_raises(
    settings: Settings, tmp_path: Path
) -> None:
    media = _gemini_asset(settings, tmp_path, with_file=False)
    gone = _error(ConfigurationError, "no", status=404)
    provider = FakeProvider(script=[gone])
    with pytest.raises(ConfigurationError) as info:
        _run(provider, _request(refs=(ImageRef(name=media),)), settings)
    assert info.value is gone
    assert len(provider.calls) == 1


def test_gone_interaction_then_uncharged_fallback_refusal_is_pre_submit_failure(
    settings: Settings, tmp_path: Path
) -> None:
    media = _gemini_asset(settings, tmp_path)
    gone = _error(ConfigurationError, "no", status=404)
    refused = _error(RateLimitError, "no", status=429)
    seen: list[GenerationCheckpoint] = []
    with pytest.raises(RateLimitError) as caught:
        _run(
            FakeProvider(script=[gone, refused]),
            _request(refs=(ImageRef(name=media),)),
            settings,
            observe=seen.append,
        )
    assert caught.value is refused
    assert [cp.phase for cp in seen] == [
        "submit_attempted",
        "submit_refused",
        "submit_attempted",
        "submit_refused",
    ]


def test_catalog_reference_refusals(settings: Settings, tmp_path: Path) -> None:
    _catalog_asset(settings, tmp_path, media_id="flow-nofile", with_file=False)
    _catalog_asset(settings, tmp_path, media_id="vid-1", kind=AssetKind.VIDEO)
    _gemini_asset(settings, tmp_path, stored=False, with_file=False)
    for media in ("flow-nofile", "vid-1", "gem-1", "unknown-id"):
        provider = FakeProvider()
        with pytest.raises(ConfigurationError) as info:
            _run(provider, _request(refs=(ImageRef(name=media),)), settings)
        assert exit_code_for(info.value) == 11, media
        assert info.value.charged == "no"
        assert provider.calls == []


@pytest.mark.parametrize("case", ["store_off_now", "asset_not_stored", "other_model", "two_refs"])
def test_continuation_only_when_safe(settings: Settings, tmp_path: Path, case: str) -> None:
    media = _gemini_asset(
        settings,
        tmp_path,
        stored=case != "asset_not_stored",
        model=Model.GEM_PIX_2.value if case == "other_model" else Model.NARWHAL.value,
    )
    if case == "store_off_now":
        settings = settings.model_copy(update={"gemini_store": False})
    extra = tmp_path / "extra.png"
    extra.write_bytes(_png(5, 5))
    request = _request(
        refs=(ImageRef(name=media),), ref_paths=(extra,) if case == "two_refs" else ()
    )
    provider = FakeProvider()
    _run(provider, request, settings)
    call = provider.calls[0]
    assert call.previous_interaction_id is None
    assert _png(10, 10) in [r.data for r in call.references]


# --- saving and recording ------------------------------------------------------------------


def test_saves_records_and_reports(settings: Settings, tmp_path: Path) -> None:
    provider = FakeProvider(script=[_result(_JPEG, "int-9")])
    seen: list[GenerationCheckpoint] = []
    outcome = _run(provider, _request(), settings, observe=seen.append)
    [image] = outcome.images
    [path] = outcome.saved_paths
    assert path.suffix == ".jpg" and path.read_bytes() == _JPEG
    assert path.parent.parent.parent == settings.output_dir
    assert image.transport == "gemini_api" and image.route == "api"
    assert image.workflow_id == "" and image.seed == 0 and image.fife_url == ""
    assert image.model_name_type == "NARWHAL"
    assert image.aspect_ratio == Aspect.PORTRAIT.value
    assert outcome.requested == 1 and outcome.error is None
    [op] = _operations(settings)
    assert op["status"] == "succeeded" and op["profile_name"] == GEMINI_PROFILE
    recorder = OperationRecorder.open(settings)
    try:
        asset = recorder.repository.get_asset_by_flow_media_id(GEMINI_PROFILE, image.media_name)
    finally:
        recorder.close()
    assert asset is not None
    assert asset.metadata_json["interaction_id"] == "int-9"
    assert asset.metadata_json["stored"] is True
    assert seen[-1] == GenerationCheckpoint(phase="remote_started", media_ids=(image.media_name,))
    # Shared result checks: a tiny file is flagged, as on Flow.
    assert any(w["type"] == "tiny_file" for w in outcome.warnings)


def test_output_file_and_out_paths(settings: Settings, tmp_path: Path) -> None:
    outcome = _run(FakeProvider(), _request(), settings, output_file=tmp_path / "hero.png")
    assert outcome.saved_paths == [tmp_path / "hero.png"]
    outcome = _run(FakeProvider(), _request(), settings, count=2, output_file=tmp_path / "x.png")
    assert outcome.saved_paths == [tmp_path / "x_1.png", tmp_path / "x_2.png"]
    outcome = _run(FakeProvider(), _request(), settings, out=tmp_path / "dir")
    [path] = outcome.saved_paths
    assert path == tmp_path / "dir" / f"{outcome.images[0].media_name}_1.png"


def test_catalog_open_failure_is_refused_before_provider_call(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        OperationRecorder,
        "open",
        classmethod(lambda _cls, _settings: (_ for _ in ()).throw(OSError("catalog failed"))),
    )
    provider = FakeProvider()
    with pytest.raises(ConfigurationError) as caught:
        _run(provider, _request(), settings)
    assert caught.value.charged == "no"
    assert provider.calls == []


def test_redacted_history_keeps_no_prompt(settings: Settings) -> None:
    settings = settings.model_copy(update={"history_prompts": "redacted"})
    _run(FakeProvider(), _request(prompt="a secret plan"), settings)
    [op] = _operations(settings)
    assert op["prompt"] != "a secret plan"
    assert "a secret plan" not in json.dumps(op)


def test_catalog_write_failure_keeps_files(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    prompt = "private prompt included by storage"

    def broken(self: OperationRecorder, **_: Any) -> None:
        raise RuntimeError(f"disk I/O error: {prompt}")

    monkeypatch.setattr(OperationRecorder, "add_api_image", broken)
    outcome = _run(FakeProvider(), _request(prompt=prompt), settings)
    [path] = outcome.saved_paths
    assert path.exists()
    assert outcome.error is None
    [warning] = [w for w in outcome.warnings if w["type"] == "catalog_not_updated"]
    assert warning["path"] == str(path)
    assert warning["media_name"] == outcome.images[0].media_name
    assert str(path) in describe_result_warning(warning)
    assert prompt not in capsys.readouterr().out


def test_catalog_finish_failure_keeps_the_outcome(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(self: OperationRecorder, **_: Any) -> None:
        raise RuntimeError("database is locked")

    monkeypatch.setattr(OperationRecorder, "finish_api_image", broken)
    outcome = _run(FakeProvider(), _request(), settings)
    assert len(outcome.saved_paths) == 1
    assert any(w["type"] == "catalog_not_updated" for w in outcome.warnings)


def test_empty_prompt_catalog_failure_is_logged_without_a_redaction_marker(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def broken() -> None:
        raise RuntimeError("database is locked")

    import gflow_cli.services.api_image_generation as use_case

    use_case._record([], None, None, broken, prompt="")
    output = capsys.readouterr().out
    assert "database is locked" in output
    assert "<redacted:prompt>" not in output


@pytest.mark.parametrize(
    "prompt", ["a private prompt " + "x" * 700, "visit https://example.com/private"]
)
def test_catalog_failure_redacts_the_prompt_before_scrubbing(
    prompt: str, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken() -> None:
        raise RuntimeError(f"catalog failed: {prompt}")

    import gflow_cli.services.api_image_generation as use_case

    use_case._record([], None, None, broken, prompt=prompt)
    output = capsys.readouterr().out
    assert prompt not in output
    assert "<redacted:prompt>" in output


def test_start_record_failure_redacts_echoed_prompt_before_persisting(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompt = "private https://example.com/scene"

    def broken(*_: Any, **__: Any) -> dict[str, object]:
        raise ConfigurationError(f"catalog failed for {prompt}")

    monkeypatch.setattr(OperationRecorder, "_generation_metadata", broken)
    with pytest.raises(ConfigurationError):
        _run(FakeProvider(), _request(prompt=prompt), settings)
    [operation] = _operations(settings)
    assert operation["status"] == "failed"
    assert prompt not in str(operation["error_detail"])


def test_failure_record_error_does_not_mask_original_error(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    original = NetworkError("provider failed", charged="no")

    def broken(self: OperationRecorder, **_: Any) -> None:
        raise RuntimeError("database is locked")

    monkeypatch.setattr(OperationRecorder, "finish_api_image", broken)
    with pytest.raises(NetworkError) as info:
        _run(FakeProvider(script=[original]), _request(), settings)
    assert info.value is original
    assert "failure_record_skipped" in capsys.readouterr().out


def test_output_dir_unwritable_fails_before_call(settings: Settings, tmp_path: Path) -> None:
    blocker = tmp_path / "a-file"
    blocker.write_text("not a directory")
    provider = FakeProvider()
    seen: list[GenerationCheckpoint] = []
    with pytest.raises(ConfigurationError) as info:
        _run(provider, _request(), settings, out=blocker / "sub", observe=seen.append)
    assert info.value.charged == "no"
    assert provider.calls == [] and seen == []
    assert _no_operation(settings)


def test_save_failure_is_charged_yes(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    import gflow_cli.services.api_image_generation as use_case

    async def broken(*_: Any, **__: Any) -> None:
        raise ConfigurationError("Could not write the output file (No space left)")

    monkeypatch.setattr(use_case, "write_asset_async", broken)
    provider = FakeProvider(script=[_result(interaction="int-77")])
    with pytest.raises(ConfigurationError) as info:
        _run(provider, _request(), settings)
    assert info.value.charged == "yes"
    assert info.value.next_action == "reconcile"
    assert "int-77" in info.value.detail
    assert "Flow project" not in (info.value.remediation_hint or "")
    [op] = _operations(settings)
    assert op["status"] == "failed"


# --- checkpoints and failures --------------------------------------------------------------


def test_checkpoints(settings: Settings) -> None:
    events: list[str] = []
    provider = FakeProvider(events=events)

    def observe(cp: GenerationCheckpoint) -> None:
        events.append(cp.phase)

    outcome = _run(provider, _request(), settings, count=2, observe=observe)
    assert events == [
        "submit_attempted",
        "generate",
        "remote_started",
        "submit_attempted",
        "generate",
        "remote_started",
    ]
    assert len(outcome.saved_paths) == 2


def test_remote_started_carries_every_saved_media_id(settings: Settings) -> None:
    seen: list[GenerationCheckpoint] = []
    outcome = _run(FakeProvider(), _request(), settings, count=2, observe=seen.append)
    started = [cp for cp in seen if cp.phase == "remote_started"]
    ids = tuple(image.media_name for image in outcome.images)
    assert [cp.media_ids for cp in started] == [ids[:1], ids]


def test_unbilled_first_failure_is_refused(settings: Settings) -> None:
    refused = _error(RateLimitError, "no")
    seen: list[GenerationCheckpoint] = []
    with pytest.raises(RateLimitError):
        _run(FakeProvider(script=[refused]), _request(), settings, observe=seen.append)
    assert [cp.phase for cp in seen] == ["submit_attempted", "submit_refused"]
    [op] = _operations(settings)
    assert op["status"] == "failed"


def test_unbilled_failure_after_a_saved_image_is_not_refused(settings: Settings) -> None:
    # Scenario 3: `submit_refused` would reset the job to "nothing spent".
    refused = _error(NetworkError, "no")
    seen: list[GenerationCheckpoint] = []
    outcome = _run(
        FakeProvider(script=[_result(), refused]),
        _request(),
        settings,
        count=2,
        observe=seen.append,
    )
    assert "submit_refused" not in [cp.phase for cp in seen]
    assert outcome.error is refused


def test_partial_result_turns_retry_advice_into_reconcile(settings: Settings) -> None:
    # Retrying a partial run would pay for the saved image again.
    limited = RateLimitError("rate limited")
    limited.charged, limited.next_action = "no", "retry"
    outcome = _run(FakeProvider(script=[_result(), limited]), _request(), settings, count=2)
    assert outcome.error is limited
    assert (limited.charged, limited.next_action, limited.retryable) == ("yes", "reconcile", False)
    assert limited.remediation_hint == (
        "1 of 2 images were billed and saved; ask only for the missing ones."
    )


def test_partial_result_keeps_fix_input_advice_and_reports_charged(settings: Settings) -> None:
    refused = _error(ConfigurationError, "no")
    hint = refused.remediation_hint
    outcome = _run(FakeProvider(script=[_result(), refused]), _request(), settings, count=2)
    assert outcome.error is refused
    assert (refused.charged, refused.next_action) == ("yes", "fix_input")
    assert refused.remediation_hint == hint


def test_maybe_charged_failure_is_not_refused(settings: Settings) -> None:
    dropped = _error(TransportTimeoutError, "maybe")
    seen: list[GenerationCheckpoint] = []
    with pytest.raises(TransportTimeoutError):
        _run(FakeProvider(script=[dropped]), _request(), settings, observe=seen.append)
    assert [cp.phase for cp in seen] == ["submit_attempted"]


def test_partial(settings: Settings) -> None:
    refused = _error(NetworkError, "no")
    outcome = _run(FakeProvider(script=[_result(), refused]), _request(), settings, count=2)
    assert len(outcome.saved_paths) == 1 and len(outcome.images) == 1
    assert outcome.requested == 2
    assert outcome.error is refused
    [op] = _operations(settings)
    assert op["status"] == "succeeded"  # as Flow records a partial run
    assert op["error_type"] is None and op["error_detail"] is None
    recorder = OperationRecorder.open(settings)
    try:
        assert recorder.is_media_recorded(
            profile_name=GEMINI_PROFILE, flow_media_id=outcome.images[0].media_name
        )
    finally:
        recorder.close()


@pytest.mark.parametrize("failure", [_error(TransportTimeoutError, "maybe"), RuntimeError("boom")])
def test_partial_run_is_succeeded_and_its_image_stays_usable(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    outcome = _run(FakeProvider(script=[_result(), failure]), _request(), settings, count=2)
    [op] = _operations(settings)
    assert op["status"] == "succeeded" and op["error_type"] is None
    media = outcome.images[0].media_name
    provider = FakeProvider()
    _run(provider, _request(refs=(ImageRef(name=media),)), settings)
    assert provider.calls[0].previous_interaction_id == "int-1"
    monkeypatch.setattr(media_recovery, "get_settings", lambda: settings)
    copy = asyncio.run(
        media_recovery.download_media(media_id=media, profile=None, out_dir=tmp_path / "dl")
    )
    assert copy.path.read_bytes() == outcome.saved_paths[0].read_bytes()


def test_first_call_failure_raises_and_fails_the_operation(settings: Settings) -> None:
    refused = _error(NetworkError, "no")
    with pytest.raises(NetworkError):
        _run(FakeProvider(script=[refused]), _request(), settings, count=2)
    [op] = _operations(settings)
    assert op["status"] == "failed"


def test_cancel_at_the_submit_gate_reads_nothing_sent(settings: Settings) -> None:
    def gate(cp: GenerationCheckpoint) -> None:
        if cp.phase == "submit_attempted":
            raise TaskCancelledError(detail="Aborted by gflow before it was submitted.")

    provider = FakeProvider()
    with pytest.raises(TaskCancelledError):
        _run(provider, _request(), settings, observe=gate)
    assert provider.calls == []
    [op] = _operations(settings)
    assert op["status"] == "failed"
    assert "may have been charged" not in (op["error_detail"] or "")


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt(), asyncio.CancelledError()])
@pytest.mark.parametrize("saved_first", [False, True])
def test_cancel_during_a_call_records_failed_and_maybe_charged(
    settings: Settings, interrupt: BaseException, saved_first: bool
) -> None:
    script: list[ImageResult | BaseException] = [_result()] if saved_first else []
    seen: list[GenerationCheckpoint] = []
    with pytest.raises(type(interrupt)):
        _run(
            FakeProvider(script=[*script, interrupt]),
            _request(),
            settings,
            count=2,
            observe=seen.append,
        )
    assert "submit_refused" not in [cp.phase for cp in seen]
    [op] = _operations(settings)
    assert op["status"] == "failed"
    assert "may have been charged" in op["error_detail"]


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt(), asyncio.CancelledError()])
@pytest.mark.parametrize("saved_first", [False, True])
def test_cancel_during_save_records_charged_with_interaction_id(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    interrupt: BaseException,
    saved_first: bool,
) -> None:
    import gflow_cli.services.api_image_generation as use_case

    real_write = use_case.write_asset_async
    writes: list[int] = []

    async def interrupted(*args: Any, **kwargs: Any) -> Any:
        writes.append(1)
        if len(writes) == (2 if saved_first else 1):
            raise interrupt
        return await real_write(*args, **kwargs)

    monkeypatch.setattr(use_case, "write_asset_async", interrupted)
    script = [_result(interaction="int-save-1")] if saved_first else []
    script.append(_result(interaction="int-save-5"))
    with pytest.raises(type(interrupt)):
        _run(FakeProvider(script=script), _request(), settings, count=len(script))

    [op] = _operations(settings)
    assert op["status"] == "failed"
    assert "int-save-5" in op["error_detail"]
    assert "may have been charged" not in op["error_detail"]


def test_an_api_image_reports_the_api_route() -> None:
    from gflow_cli.api.dto import GeneratedImage

    image = GeneratedImage("m", "", 0, "p", None, "A", "", (1, 1), transport="gemini_api")
    assert image.route == "api"
    assert replace(image, transport="direct_http").route == "direct"
    assert replace(image, transport=None).route == "ui"


def test_cloud_output_follows_the_storage_uri(settings: Settings) -> None:
    pytest.importorskip("upath")  # the optional cloud extra
    settings = settings.model_copy(update={"storage_uri": "memory://gemini-t4/gflow/"})
    outcome = _run(FakeProvider(script=[_result(_JPEG)]), _request(), settings)
    [path] = outcome.saved_paths
    assert str(path).startswith("memory://")
    assert path.name == f"{outcome.images[0].media_name}_1.jpg"
    assert path.read_bytes() == _JPEG
    assert not settings.output_dir.exists()  # no local probe or file


def test_unusable_storage_uri_is_refused_before_any_call(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    import gflow_cli.services.api_image_generation as use_case

    def missing_extra(*_: Any) -> Path:
        raise ImportError("Cloud storage requires universal_pathlib.")

    monkeypatch.setattr(use_case._flow_session, "storage_path", missing_extra)
    settings = settings.model_copy(update={"storage_uri": "gs://bucket/gflow/"})
    provider = FakeProvider()
    with pytest.raises(ConfigurationError) as info:
        _run(provider, _request(), settings)
    assert info.value.charged == "no"
    assert provider.calls == []
    assert _no_operation(settings)


def test_cloud_key_mirrors_the_output_dir(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import gflow_cli.services.api_image_generation as use_case

    keys: list[str] = []

    def fake_storage(uri: str, output_dir: Path, key: str) -> Path:
        keys.append(key)
        return tmp_path / "bucket" / key

    monkeypatch.setattr(use_case._flow_session, "storage_path", fake_storage)
    settings = settings.model_copy(update={"storage_uri": "gs://bucket/gflow/"})
    outcome = _run(FakeProvider(), _request(), settings, out=tmp_path / "elsewhere")
    media = outcome.images[0].media_name
    _run(FakeProvider(), _request(), settings)
    assert keys[-3] == f"{media}_1.png"  # outside the output dir: the name only
    assert keys[-1].startswith("images/") and keys[-1].endswith("_1.png")


def test_a_failure_after_the_call_is_charged_yes(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    import gflow_cli.services.api_image_generation as use_case

    async def broken(*_: Any, **__: Any) -> None:
        raise RuntimeError("backend unreachable")

    monkeypatch.setattr(use_case, "write_asset_async", broken)
    with pytest.raises(ConfigurationError) as info:
        _run(FakeProvider(script=[_result(interaction="int-5")]), _request(), settings)
    assert info.value.charged == "yes"
    assert "int-5" in info.value.detail


def test_a_failing_observer_still_records_the_saved_image(settings: Settings) -> None:
    def observe(cp: GenerationCheckpoint) -> None:
        if cp.phase == "remote_started":
            raise RuntimeError("checkpoint store down")

    outcome = _run(FakeProvider(), _request(), settings, observe=observe)
    assert outcome.error is not None and outcome.error.charged == "yes"
    recorder = OperationRecorder.open(settings)
    try:
        count = recorder.repository.store.conn.execute("SELECT COUNT(*) FROM assets").fetchone()
    finally:
        recorder.close()
    assert count[0] == 1


def test_cancel_at_the_gate_after_a_saved_image_is_a_partial_result(settings: Settings) -> None:
    calls = 0

    def gate(cp: GenerationCheckpoint) -> None:
        nonlocal calls
        if cp.phase == "submit_attempted":
            calls += 1
            if calls == 2:
                raise TaskCancelledError(detail="Aborted by gflow before it was submitted.")

    provider = FakeProvider()
    outcome = _run(provider, _request(), settings, count=2, observe=gate)
    assert len(provider.calls) == 1 and len(outcome.saved_paths) == 1
    assert isinstance(outcome.error, TaskCancelledError)


def test_api_image_failure_before_save_does_not_note_api_transport(settings: Settings) -> None:
    provider = FakeProvider(script=[NetworkError("refused", charged="no")])
    with pytest.raises(NetworkError):
        _run(provider, _request(), settings)
    assert ("transport", "api") not in telemetry._take_run_facts()  # pyright: ignore[reportPrivateUsage]


def test_api_image_partial_result_notes_api_transport(settings: Settings) -> None:
    provider = FakeProvider(script=[_result(), NetworkError("failed", charged="maybe")])
    outcome = _run(provider, _request(), settings, count=2)
    assert len(outcome.saved_paths) == 1
    assert isinstance(outcome.error, NetworkError)
    assert ("transport", "api") in telemetry._take_run_facts()  # pyright: ignore[reportPrivateUsage]


def test_untyped_failure_after_a_saved_image_is_a_billed_partial_result(
    settings: Settings,
) -> None:
    secret = "AIza-not-a-real-key"
    provider = FakeProvider(script=[_result(), RuntimeError(f"socket reset {secret}")])
    try:
        outcome = _run(provider, _request(), settings, count=2)
    except RuntimeError:
        outcome = None
    assert outcome is not None, "an untyped error discarded the saved image's result"
    assert len(outcome.saved_paths) == 1 and outcome.requested == 2
    error = outcome.error
    assert isinstance(error, GFlowError)
    assert (error.charged, error.next_action) == ("yes", "reconcile")
    assert secret not in str(error) and "RuntimeError" in error.detail


def test_untyped_failure_after_a_saved_image_stays_on_the_outcome(settings: Settings) -> None:
    provider = FakeProvider(script=[_result(), RuntimeError("socket reset")])
    outcome = _run(provider, _request(), settings, count=2)
    [op] = _operations(settings)
    assert op["status"] == "succeeded" and op["error_type"] is None
    assert outcome.error is not None and "RuntimeError" in outcome.error.detail
    recorder = OperationRecorder.open(settings)
    try:  # the billed image stays in the catalog
        assert recorder.is_media_recorded(
            profile_name=GEMINI_PROFILE, flow_media_id=outcome.images[0].media_name
        )
    finally:
        recorder.close()


def test_maybe_charged_retry_advice_after_a_saved_image_never_says_ask_for_the_missing_ones(
    settings: Settings,
) -> None:
    # The failed call itself may have been billed: asking again for it could pay twice.
    dropped = TransportTimeoutError("dropped")
    dropped.charged, dropped.next_action = "maybe", "retry"
    outcome = _run(FakeProvider(script=[_result(), dropped]), _request(), settings, count=2)
    assert outcome.error is dropped
    assert (dropped.charged, dropped.next_action) == ("yes", "reconcile")
    assert "missing ones" not in (dropped.remediation_hint or "")


def test_an_escaped_at_sign_reaches_the_provider_as_one_at_sign(settings: Settings) -> None:
    provider = FakeProvider()
    _run(provider, _request(prompt="badge for @@nasa"), settings)
    assert provider.calls[0].prompt == "badge for @nasa"


def test_an_output_file_without_write_access_is_refused_before_call(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file another user owns has write bits and still cannot be overwritten."""
    output_file = tmp_path / "theirs.png"
    output_file.write_bytes(b"existing")
    real_access = os.access
    monkeypatch.setattr(
        os, "access", lambda p, mode: False if Path(p) == output_file else real_access(p, mode)
    )
    provider = FakeProvider()
    with pytest.raises(ConfigurationError) as caught:
        _run(provider, _request(), settings, output_file=output_file)
    assert caught.value.charged == "no"
    assert provider.calls == []


@pytest.mark.parametrize(
    ("blocker", "count"), [("hero_2.png", 2), ("hero.jpg", 1), ("hero.png", 1)]
)
def test_a_directory_where_an_image_would_be_saved_is_refused_before_call(
    settings: Settings, tmp_path: Path, blocker: str, count: int
) -> None:
    """A numbered name, or the name after the extension is corrected, must take a file."""
    (tmp_path / blocker).mkdir()
    provider = FakeProvider()
    with pytest.raises(ConfigurationError) as caught:
        _run(provider, _request(), settings, count=count, output_file=tmp_path / "hero.png")
    assert caught.value.charged == "no"
    assert blocker in caught.value.detail
    assert provider.calls == []


def test_a_run_the_catalog_cannot_start_is_refused_before_call(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def locked(*_a: Any, **_k: Any) -> str:
        raise DataStoreError(detail="database is locked")

    monkeypatch.setattr(OperationRecorder, "start_api_image", locked)
    provider = FakeProvider()
    with pytest.raises(ConfigurationError) as caught:
        _run(provider, _request(), settings)
    assert caught.value.charged == "no"
    assert provider.calls == []


@pytest.mark.parametrize(
    ("mime", "suffix"),
    [("image/avif", ".avif"), ("image/x-unheard-of", ".png"), ("text/html", ".png")],
)
def test_an_unrecognised_image_takes_the_declared_suffix(
    settings: Settings, tmp_path: Path, mime: str, suffix: str
) -> None:
    provider = FakeProvider([ImageResult(b"not-a-known-magic", mime, "int-1", {})])
    _run(provider, _request(), settings, output_file=tmp_path / "hero.png")
    assert [p.name for p in tmp_path.glob("hero*")] == [f"hero{suffix}"]


def test_a_name_the_writer_cannot_select_does_not_block_the_run(
    settings: Settings, tmp_path: Path
) -> None:
    (tmp_path / "hero.jpg").mkdir()  # a .jpeg request never becomes .jpg
    _run(FakeProvider(), _request(), settings, output_file=tmp_path / "hero.jpeg")


def test_a_symlinked_destination_is_refused_before_the_call(
    settings: Settings, tmp_path: Path
) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"keep")
    work = tmp_path / "work"
    work.mkdir()
    try:
        (work / "hero.jpg").symlink_to(outside)
    except OSError:
        pytest.skip("symlinks are not permitted here")
    provider = FakeProvider()
    with pytest.raises(GFlowError) as caught:
        _run(provider, _request(), settings, output_file=work / "hero.png")
    assert (caught.value.charged, provider.calls, outside.read_bytes()) == ("no", [], b"keep")


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="named pipes are POSIX")
def test_a_named_pipe_destination_is_refused_before_the_call(
    settings: Settings, tmp_path: Path
) -> None:
    os.mkfifo(tmp_path / "hero.png")  # pyright: ignore[reportAttributeAccessIssue]
    provider = FakeProvider()
    with pytest.raises(GFlowError) as caught:
        _run(provider, _request(), settings, output_file=tmp_path / "hero.png")
    assert (caught.value.charged, provider.calls) == ("no", [])


def test_a_declared_suffix_never_writes_through_a_symlink(
    settings: Settings, tmp_path: Path
) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"keep")
    work = tmp_path / "work"
    work.mkdir()
    try:
        (work / "hero.bmp").symlink_to(outside)
    except OSError:
        pytest.skip("symlinks are not permitted here")
    provider = FakeProvider([ImageResult(b"not-a-known-magic", "image/bmp", "int-1", {})])
    outcome = _run(provider, _request(), settings, output_file=work / "hero.png")
    assert outside.read_bytes() == b"keep"
    assert (outcome.error, (work / "hero.png").read_bytes()) == (None, b"not-a-known-magic")


def test_a_declared_suffix_never_replaces_an_existing_file(
    settings: Settings, tmp_path: Path
) -> None:
    (tmp_path / "hero.bmp").write_bytes(b"mine")
    provider = FakeProvider([ImageResult(b"not-a-known-magic", "image/bmp", "int-1", {})])
    outcome = _run(provider, _request(), settings, output_file=tmp_path / "hero.png")
    assert (outcome.error, (tmp_path / "hero.bmp").read_bytes()) == (None, b"mine")
    assert (tmp_path / "hero.png").read_bytes() == b"not-a-known-magic"


def test_a_name_that_already_fits_the_declared_type_is_kept(
    settings: Settings, tmp_path: Path
) -> None:
    provider = FakeProvider([ImageResult(b"not-a-known-magic", "image/jpeg", "int-1", {})])
    _run(provider, _request(), settings, output_file=tmp_path / "hero.jpeg")
    assert [p.name for p in tmp_path.glob("hero.*")] == ["hero.jpeg"]


def _dangling_link_unseen_by_is_symlink(
    link: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A link to nothing that ``is_symlink`` does not report: on Windows, a junction."""
    gone = tmp_path / "gone"
    gone.mkdir()
    try:
        if sys.platform == "win32":
            import _winapi

            _winapi.CreateJunction(str(gone), str(link))
        else:
            link.symlink_to(gone)
            monkeypatch.setattr(Path, "is_symlink", lambda _self: False)
    except OSError:
        pytest.skip("links are not permitted here")
    gone.rmdir()


def test_a_dangling_junction_destination_is_refused_before_the_call(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dangling_link_unseen_by_is_symlink(tmp_path / "hero.png", tmp_path, monkeypatch)
    provider = FakeProvider()
    with pytest.raises(GFlowError) as caught:
        _run(provider, _request(), settings, output_file=tmp_path / "hero.png")
    assert (caught.value.charged, provider.calls) == ("no", [])


def test_a_declared_suffix_never_takes_a_dangling_junction(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    _dangling_link_unseen_by_is_symlink(work / "hero.bmp", tmp_path, monkeypatch)
    provider = FakeProvider([ImageResult(b"not-a-known-magic", "image/bmp", "int-1", {})])
    outcome = _run(provider, _request(), settings, output_file=work / "hero.png")
    assert (outcome.error, (work / "hero.png").read_bytes()) == (None, b"not-a-known-magic")


def test_cloud_declared_suffix_checks_existing_object(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cloud destinations with unknown bytes check declared-suffix existence first (#2073)."""
    import gflow_cli.services.api_image_generation as use_case
    from gflow_cli.api.image import describe_result_warning

    class _FakeCloudPath:
        def __init__(
            self, uri: str, backing: Path, *, boom_on_exists: BaseException | None = None
        ) -> None:
            self._uri = uri
            self._backing = backing
            self._boom_on_exists = boom_on_exists

        def __str__(self) -> str:
            return self._uri

        @property
        def name(self) -> str:
            return self._backing.name

        @property
        def suffix(self) -> str:
            return self._backing.suffix

        def with_suffix(self, suffix: str) -> _FakeCloudPath:
            stem_uri = (
                self._uri[: -len(self.suffix)]
                if self.suffix and self._uri.endswith(self.suffix)
                else self._uri
            )
            return _FakeCloudPath(
                stem_uri + suffix,
                self._backing.with_suffix(suffix),
                boom_on_exists=self._boom_on_exists,
            )

        def exists(self) -> bool:
            if self._boom_on_exists is not None:
                raise self._boom_on_exists
            return self._backing.exists()

        def write_bytes(self, data: bytes) -> int:
            self._backing.parent.mkdir(parents=True, exist_ok=True)
            return self._backing.write_bytes(data)

    bucket_exists = tmp_path / "bucket_exists"
    bucket_exists.mkdir()
    (bucket_exists / "hero.bmp").write_bytes(b"existing-bmp")
    cloud_settings = settings.model_copy(update={"storage_uri": "gs://bucket/gflow/"})

    def _use_bucket(root: Path, *, boom: BaseException | None = None) -> None:
        def fake_storage(uri: str, _output_dir: Path, key: str) -> Path:
            return _FakeCloudPath(f"{uri}{key}", root / key, boom_on_exists=boom)  # type: ignore[return-value]

        monkeypatch.setattr(use_case._flow_session, "storage_path", fake_storage)

    # 1. Existing declared-suffix object is kept; new image writes to requested suffix + warns.
    _use_bucket(bucket_exists)
    outcome = _run(
        FakeProvider([ImageResult(b"not-a-known-magic", "image/bmp", "int-1", {})]),
        _request(),
        cloud_settings,
        output_file=Path("hero.png"),
    )
    assert (bucket_exists / "hero.bmp").read_bytes() == b"existing-bmp"
    assert (bucket_exists / "hero.png").read_bytes() == b"not-a-known-magic"
    [warning] = [w for w in outcome.warnings if w["type"] == "declared_suffix_kept_existing"]
    assert warning["mime_type"] == "image/bmp"
    assert "already exists and was kept" in describe_result_warning(warning)

    # 2. Absent declared-suffix object takes the declared suffix cleanly without warning.
    bucket_empty = tmp_path / "bucket_empty"
    bucket_empty.mkdir()
    _use_bucket(bucket_empty)
    outcome_clean = _run(
        FakeProvider([ImageResult(b"not-a-known-magic", "image/bmp", "int-2", {})]),
        _request(),
        cloud_settings,
        output_file=Path("hero.png"),
    )
    assert (bucket_empty / "hero.bmp").read_bytes() == b"not-a-known-magic"
    assert not [w for w in outcome_clean.warnings if w["type"] == "declared_suffix_kept_existing"]

    # 3. Cloud exists() failures (OSError and non-OSError like gcsfs HttpError) fall back
    # safely without aborting saving the billed image or claiming existence was confirmed.
    for tag, err in (("oserror", OSError("stat failed")), ("http500", RuntimeError("HTTP 500"))):
        bucket_err = tmp_path / f"bucket_err_{tag}"
        bucket_err.mkdir()
        _use_bucket(bucket_err, boom=err)
        outcome_err = _run(
            FakeProvider([ImageResult(b"not-a-known-magic", "image/bmp", f"int-3-{tag}", {})]),
            _request(),
            cloud_settings,
            output_file=Path("hero.png"),
        )
        assert (bucket_err / "hero.png").read_bytes() == b"not-a-known-magic"
        [err_warning] = [
            w for w in outcome_err.warnings if w["type"] == "declared_suffix_unverified"
        ]
        assert "Could not verify whether" in describe_result_warning(err_warning)
        assert not [w for w in outcome_err.warnings if w["type"] == "declared_suffix_kept_existing"]


def test_repeated_out_file_with_unknown_magic_warns_when_keeping_declared_suffix(
    settings: Settings, tmp_path: Path
) -> None:
    """Re-running `--out-file hero.png` with unknown bytes keeps `hero.bmp` and warns (#2073)."""
    from gflow_cli.api.image import describe_result_warning

    target = tmp_path / "hero.png"
    first = _run(
        FakeProvider([ImageResult(b"first-unknown", "image/bmp", "int-1", {})]),
        _request(),
        settings,
        output_file=target,
    )
    assert (tmp_path / "hero.bmp").read_bytes() == b"first-unknown"
    assert not [w for w in first.warnings if w["type"] == "declared_suffix_kept_existing"]

    second = _run(
        FakeProvider([ImageResult(b"second-unknown", "image/bmp", "int-2", {})]),
        _request(),
        settings,
        output_file=target,
    )
    assert (tmp_path / "hero.bmp").read_bytes() == b"first-unknown"
    assert target.read_bytes() == b"second-unknown"
    [warning] = [w for w in second.warnings if w["type"] == "declared_suffix_kept_existing"]
    assert warning["path"] == str(target)
    assert warning["existing_path"] == str(tmp_path / "hero.bmp")
    assert "already exists and was kept" in describe_result_warning(warning)
    assert "already exists and was kept" in describe_result_warning(warning)


def test_save_failure_and_cancel_still_catalog_paid_gemini_image(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2074: a billed Gemini image is catalogued with its interaction id even if save fails."""
    import gflow_cli.services.api_image_generation as use_case

    async def broken_save(*_: Any, **__: Any) -> None:
        raise ConfigurationError("disk full")

    monkeypatch.setattr(use_case, "write_asset_async", broken_save)
    with pytest.raises(ConfigurationError):
        _run(FakeProvider(script=[_result(interaction="int-paid-err")]), _request(), settings)

    recorder = OperationRecorder.open(settings)
    try:
        assets = recorder.repository.store.conn.execute(
            "SELECT flow_media_id, metadata_json FROM assets"
        ).fetchall()
        files = recorder.repository.store.conn.execute(
            "SELECT COUNT(*) FROM local_files"
        ).fetchone()
    finally:
        recorder.close()
    assert len(assets) == 1
    assert json.loads(assets[0]["metadata_json"])["interaction_id"] == "int-paid-err"
    assert files[0] == 0


def test_cancel_during_save_still_catalogs_paid_gemini_image(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2074: cancelling while writing to disk still keeps the paid image in assets."""
    import gflow_cli.services.api_image_generation as use_case

    async def cancelled_save(*_: Any, **__: Any) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(use_case, "write_asset_async", cancelled_save)
    with pytest.raises(asyncio.CancelledError):
        _run(FakeProvider(script=[_result(interaction="int-paid-cancel")]), _request(), settings)

    recorder = OperationRecorder.open(settings)
    try:
        assets = recorder.repository.store.conn.execute(
            "SELECT metadata_json FROM assets"
        ).fetchall()
    finally:
        recorder.close()
    assert len(assets) == 1
    assert json.loads(assets[0]["metadata_json"])["interaction_id"] == "int-paid-cancel"


def test_stored_oversized_gemini_image_edits_via_interaction(
    settings: Settings, tmp_path: Path
) -> None:
    """#2074: editing a stored Gemini image with >14 MiB local file uses interaction id."""
    big_data = _png(10, 10) + b"\x00" * (14 * 1024 * 1024 + 32)
    _catalog_asset(
        settings,
        tmp_path,
        media_id="gem-big",
        profile=GEMINI_PROFILE,
        metadata={"provider": "gemini", "interaction_id": "int-big", "stored": True},
        model=Model.NARWHAL.value,
        data=big_data,
    )
    provider = FakeProvider()
    outcome = _run(provider, _request(refs=(ImageRef(name="gem-big"),)), settings)
    assert len(outcome.saved_paths) == 1
    assert provider.calls[0].previous_interaction_id == "int-big"
    assert provider.calls[0].references == ()

    # If the interaction is gone (404), it refuses cleanly without trying to resend >14 MiB.
    gone = _error(ConfigurationError, "no", status=404)
    gone_provider = FakeProvider(script=[gone])
    with pytest.raises(ConfigurationError) as info:
        _run(gone_provider, _request(refs=(ImageRef(name="gem-big"),)), settings)
    assert info.value is gone
    assert len(gone_provider.calls) == 1

    # Control: an unstored Gemini image > 14 MiB is still refused before calling the API.
    _catalog_asset(
        settings,
        tmp_path,
        media_id="gem-big-unstored",
        profile=GEMINI_PROFILE,
        metadata={"provider": "gemini", "interaction_id": "int-u", "stored": False},
        model=Model.NARWHAL.value,
        data=big_data,
    )
    unstored_provider = FakeProvider()
    with pytest.raises(ConfigurationError, match="14 MB"):
        _run(unstored_provider, _request(refs=(ImageRef(name="gem-big-unstored"),)), settings)
    assert unstored_provider.calls == []


def test_an_oversized_optional_copy_is_not_read_again_after_the_save(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2074: a copy too large to resend is left out of the post-save check too."""
    from gflow_cli.services import api_image_generation as service

    _catalog_asset(
        settings,
        tmp_path,
        media_id="gem-huge",
        profile=GEMINI_PROFILE,
        metadata={"provider": "gemini", "interaction_id": "int-huge", "stored": True},
        model=Model.NARWHAL.value,
        data=_png(10, 10) + b"\x00" * (14 * 1024 * 1024 + 32),
    )
    checked: list[tuple[Path, ...]] = []

    def spy(*_args: object, reference_files: tuple[Path, ...] = ()) -> list[dict[str, object]]:
        checked.append(tuple(reference_files))
        return []

    monkeypatch.setattr(service, "saved_images_warnings", spy)
    _run(FakeProvider(), _request(refs=(ImageRef(name="gem-huge"),)), settings)

    assert checked == [()]


def test_the_post_save_check_uses_a_reference_digest_without_reading_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2074: a catalogued reference brings its digest, so its file is not read again."""
    from gflow_cli.api.image import saved_images_warnings

    local = tmp_path / "reference.png"
    local.write_bytes(b"reference")
    ref = ImageRef(name="ref", local_path=str(local), local_sha256="0" * 64)
    read: list[Path] = []
    real_read = Path.read_bytes

    def spy(path: Path) -> bytes:
        read.append(path)
        return real_read(path)

    monkeypatch.setattr(Path, "read_bytes", spy)

    saved_images_warnings(_request(refs=(ref,)), [], [])

    assert local not in read


def _real_image(fmt: str, size: tuple[int, int] = (16, 16)) -> bytes:
    return _encoded_image(fmt, size[0], size[1])


@pytest.mark.parametrize(
    ("fmt", "mime", "suffix"),
    [("PNG", "image/png", ".png"), ("JPEG", "image/jpeg", ".jpg"), ("WEBP", "image/webp", ".webp")],
)
def test_valid_png_jpeg_and_webp_responses_are_accepted(
    settings: Settings, tmp_path: Path, fmt: str, mime: str, suffix: str
) -> None:
    raw = _real_image(fmt)
    provider = FakeProvider(script=[ImageResult(raw, mime, "int-ok", {"total_tokens": 5})])
    outcome = _run(provider, _request(), settings, output_file=tmp_path / "hero.png")
    assert outcome.error is None
    assert len(provider.calls) == 1
    [saved] = outcome.saved_paths
    assert saved.suffix == suffix
    assert saved.read_bytes() == raw


@pytest.mark.parametrize(
    ("fmt", "mime", "suffix"),
    [("PNG", "image/png", ".png"), ("JPEG", "image/jpeg", ".jpg"), ("WEBP", "image/webp", ".webp")],
)
def test_truncated_payload_with_valid_signature_fails_and_preserves_bytes(
    settings: Settings, tmp_path: Path, fmt: str, mime: str, suffix: str
) -> None:
    raw = _real_image(fmt)
    truncated = raw[: len(raw) // 2]
    provider = FakeProvider(script=[ImageResult(truncated, mime, "int-trunc", {"total_tokens": 5})])
    target = tmp_path / "hero.png"
    with pytest.raises(WireFormatError) as caught:
        _run(provider, _request(), settings, count=2, output_file=target)
    error = caught.value
    assert exit_code_for(error) == 7
    assert (error.charged, error.next_action, error.retryable) == ("yes", "reconcile", False)
    assert len(provider.calls) == 1  # paid failure stops immediately; no second request
    expected_path = tmp_path / f"hero_1{suffix}"
    assert expected_path.read_bytes() == truncated
    assert str(expected_path) in error.detail
    assert "int-trunc" in error.detail
    [op] = _operations(settings)
    assert op["status"] == "failed"
    recorder = OperationRecorder.open(settings)
    try:
        assets = recorder.repository.store.conn.execute(
            "SELECT metadata_json FROM assets"
        ).fetchall()
        files = recorder.repository.store.conn.execute("SELECT path FROM local_files").fetchall()
    finally:
        recorder.close()
    assert len(assets) == 1
    assert json.loads(assets[0]["metadata_json"])["interaction_id"] == "int-trunc"
    assert [Path(r["path"]) for r in files] == [expected_path.resolve()]


def test_several_images_with_one_corrupt_delivers_good_ones_as_partial_result(
    settings: Settings, tmp_path: Path
) -> None:
    good = _real_image("PNG")
    truncated = good[: len(good) // 2]
    provider = FakeProvider(
        script=[
            ImageResult(good, "image/png", "int-1", {"total_tokens": 5}),
            ImageResult(truncated, "image/png", "int-2", {"total_tokens": 5}),
            ImageResult(good, "image/png", "int-3", {"total_tokens": 5}),
        ]
    )
    outcome = _run(provider, _request(), settings, count=3, output_file=tmp_path / "hero.png")
    assert len(provider.calls) == 2  # stops on the corrupt payload; no third request or retry
    assert outcome.requested == 3
    assert len(outcome.images) == 1
    assert outcome.saved_paths == [tmp_path / "hero_1.png"]
    assert (tmp_path / "hero_1.png").read_bytes() == good
    assert (tmp_path / "hero_2.png").read_bytes() == truncated
    assert not (tmp_path / "hero_3.png").exists()
    assert isinstance(outcome.error, WireFormatError)
    assert (outcome.error.charged, outcome.error.next_action, outcome.error.retryable) == (
        "yes",
        "reconcile",
        False,
    )
    assert str(tmp_path / "hero_2.png") in outcome.error.detail
    assert "int-2" in outcome.error.detail


@pytest.mark.parametrize(
    ("fmt", "mime"), [("PNG", "image/png"), ("JPEG", "image/jpeg"), ("WEBP", "image/webp")]
)
def test_decode_check_without_pillow_uses_stdlib_fallback(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fmt: str, mime: str
) -> None:
    import builtins

    raw = _real_image(fmt)
    truncated = raw[: len(raw) // 2]
    real_import = builtins.__import__

    def no_pil(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "PIL" or name.startswith("PIL."):
            raise ImportError("Pillow not installed")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_pil)

    ok_outcome = _run(
        FakeProvider(script=[ImageResult(raw, mime, "int-ok", {})]),
        _request(),
        settings,
        output_file=tmp_path / "ok.png",
    )
    assert ok_outcome.error is None
    assert ok_outcome.saved_paths[0].read_bytes() == raw

    bad_provider = FakeProvider(script=[ImageResult(truncated, mime, "int-bad", {})])
    with pytest.raises(WireFormatError) as caught:
        _run(bad_provider, _request(), settings, output_file=tmp_path / "bad.png")
    assert len(bad_provider.calls) == 1
    assert (caught.value.charged, caught.value.next_action) == ("yes", "reconcile")
    assert any(p.read_bytes() == truncated for p in tmp_path.glob("bad.*"))


def test_decode_check_runs_off_the_event_loop_thread(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from gflow_cli.services import image_decode

    raw = _real_image("PNG")
    threads: list[int] = []
    real_check = image_decode.image_decode_error

    def record_thread(data: bytes) -> str | None:
        threads.append(threading.get_ident())
        return real_check(data)

    monkeypatch.setattr(image_decode, "image_decode_error", record_thread)

    async def run_and_measure() -> int:
        loop_thread = threading.get_ident()
        await generate_api_images(
            FakeProvider(script=[ImageResult(raw, "image/png", "int-t", {})]),
            _request(),
            count=1,
            out=None,
            output_file=tmp_path / "threaded.png",
            settings=settings,
            command="image t2i",
        )
        return loop_thread

    loop_thread = asyncio.run(run_and_measure())
    assert threads and all(tid != loop_thread for tid in threads)


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt(), asyncio.CancelledError()])
def test_cancel_during_decode_check_records_saved_path_and_charged_yes(
    settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    interrupt: BaseException,
) -> None:
    """#2074 F8: cancel during decode await notes the image was saved and names its path."""
    import gflow_cli.services.api_image_generation as use_case

    async def cancelled_decode(_data: bytes) -> str | None:
        raise interrupt

    recorded_errors: list[BaseException | None] = []
    real_finish = OperationRecorder.finish_api_image

    def spy_finish(self: OperationRecorder, *, op_id: str, error: BaseException | None) -> None:
        recorded_errors.append(error)
        real_finish(self, op_id=op_id, error=error)

    monkeypatch.setattr(use_case, "check_image_decodes", cancelled_decode)
    monkeypatch.setattr(OperationRecorder, "finish_api_image", spy_finish)
    target = tmp_path / "hero.png"
    with pytest.raises(type(interrupt)):
        _run(
            FakeProvider(script=[_result(interaction="int-decode-cancel")]),
            _request(),
            settings,
            output_file=target,
        )

    assert target.exists()
    [op] = _operations(settings)
    assert op["status"] == "failed"
    detail = str(op["error_detail"])
    assert "int-decode-cancel" in detail
    assert "saving was interrupted" not in detail
    assert "saved" in detail.lower()
    assert str(target) in detail
    assert len(recorded_errors) == 1
    assert isinstance(recorded_errors[0], GFlowError)
    assert recorded_errors[0].charged == "yes"
