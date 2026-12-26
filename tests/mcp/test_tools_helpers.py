# SPDX-License-Identifier: MIT
"""Unit tests for the mcp/tools.py validation helpers.

These cover the payload-building / path-validation helpers directly (extracted
to keep the tool functions under the cognitive-complexity threshold), so the
i2v/r2v/mutual-exclusion/path branches are exercised without a worker round-trip.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from gflow_cli.data.models import AssetKind
from gflow_cli.mcp.tools import (
    _bad_param,
    _build_video_media_inputs,
    _resolve_image_path,
    _resolve_image_references,
    _validate_project,
)


def test_validate_project_none_is_ok() -> None:
    assert _validate_project(None) is None


def test_validate_project_valid_id_is_ok() -> None:
    assert _validate_project("PROJ-123abc") is None


def test_validate_project_rejects_bad_id() -> None:
    err = _validate_project("bad/id")
    assert err is not None
    assert err["error"]["title"] == "Invalid Project Id"
    assert err["error"]["status"] == 400


def test_bad_param_envelope_shape() -> None:
    err = _bad_param("Some Title", "some detail")
    assert err["status"] == "error"
    assert err["error"]["type"] == "https://gflow-cli.dev/errors/bad-parameter"
    assert err["error"]["title"] == "Some Title"
    assert err["error"]["status"] == 400
    assert err["error"]["detail"] == "some detail"


def test_resolve_image_path_ok(tmp_path: Path) -> None:
    f = tmp_path / "img.png"
    f.write_bytes(b"x")
    resolved, err = _resolve_image_path(str(f), title="T", label="L")
    assert err is None
    assert resolved == str(f.resolve())


def test_resolve_image_path_missing(tmp_path: Path) -> None:
    resolved, err = _resolve_image_path(str(tmp_path / "nope.png"), title="Bad", label="Path")
    assert resolved is None
    assert err is not None
    assert err["error"]["title"] == "Bad"
    assert "does not exist or is not a file" in err["error"]["detail"]


def test_resolve_image_references_uuid_and_path(tmp_path: Path) -> None:
    f = tmp_path / "ref.png"
    f.write_bytes(b"x")
    uuid = "12345678-1234-1234-1234-123456789abc"
    data, err = _resolve_image_references([uuid, str(f)])
    assert err is None
    assert data == {"refs": [uuid], "ref_paths": [str(f.resolve())]}


def test_resolve_image_references_bad_path(tmp_path: Path) -> None:
    data, err = _resolve_image_references([str(tmp_path / "missing.png")])
    assert data is None
    assert err is not None
    assert err["error"]["title"] == "Invalid Reference Image"


def test_video_media_t2v_empty() -> None:
    media, err = _build_video_media_inputs(
        mode="t2v", initial_frame=None, end_frame=None, reference_images=None
    )
    assert err is None
    assert media == {}


def test_video_media_i2v_requires_initial_frame() -> None:
    media, err = _build_video_media_inputs(
        mode="i2v", initial_frame=None, end_frame=None, reference_images=None
    )
    assert media is None
    assert err is not None
    assert err["error"]["title"] == "Missing Start Image"


def test_video_media_r2v_requires_some_reference() -> None:
    media, err = _build_video_media_inputs(
        mode="r2v", initial_frame=None, end_frame=None, reference_images=None
    )
    assert media is None
    assert err is not None
    assert err["error"]["title"] == "Missing References"


def test_video_media_r2v_is_satisfied_by_an_entity_alone() -> None:
    """The guard must not be stricter than GenerateVideoRequest, which accepts
    "reference_images, ref_names, OR reference_entities" for r2v (#689)."""
    media, err = _build_video_media_inputs(
        mode="r2v",
        initial_frame=None,
        end_frame=None,
        reference_images=None,
        reference_entities=["11111111-2222-3333-4444-555555555555"],
    )
    assert err is None
    assert media is not None


def test_video_media_mutually_exclusive() -> None:
    media, err = _build_video_media_inputs(
        mode="i2v", initial_frame="a.png", end_frame=None, reference_images=["r.png"]
    )
    assert media is None
    assert err is not None
    assert err["error"]["title"] == "Mutually Exclusive Arguments"


def test_video_media_i2v_resolves_frames(tmp_path: Path) -> None:
    start = tmp_path / "start.png"
    end = tmp_path / "end.png"
    start.write_bytes(b"s")
    end.write_bytes(b"e")
    media, err = _build_video_media_inputs(
        mode="i2v", initial_frame=str(start), end_frame=str(end), reference_images=None
    )
    assert err is None
    assert media is not None
    assert media["start_image"] == str(start.resolve())
    assert media["end_image"] == str(end.resolve())


def test_video_media_r2v_resolves_reference_images(tmp_path: Path) -> None:
    r1 = tmp_path / "r1.png"
    r2 = tmp_path / "r2.png"
    r1.write_bytes(b"1")
    r2.write_bytes(b"2")
    media, err = _build_video_media_inputs(
        mode="r2v", initial_frame=None, end_frame=None, reference_images=[str(r1), str(r2)]
    )
    assert err is None
    assert media is not None
    assert media["reference_images"] == [str(r1.resolve()), str(r2.resolve())]


def test_video_media_i2v_bad_frame(tmp_path: Path) -> None:
    media, err = _build_video_media_inputs(
        mode="i2v",
        initial_frame=str(tmp_path / "missing.png"),
        end_frame=None,
        reference_images=None,
    )
    assert media is None
    assert err is not None
    assert err["error"]["title"] == "Invalid Start Image"


class _LocalFile:
    """Stand-in for LocalFileRecord (only the fields the resolver reads)."""

    def __init__(self, path, storage_provider=None):
        self.path = path
        self.storage_provider = storage_provider
        content = path.read_bytes() if path is not None and path.is_file() else None
        self.bytes = len(content) if content is not None else None
        self.sha256 = hashlib.sha256(content).hexdigest() if content is not None else None


class _Asset:
    def __init__(
        self,
        local_files,
        flow_media_id="550e8400-e29b-41d4-a716-446655440000",  # _A_UUID
        metadata_json=None,
        kind: AssetKind = AssetKind.IMAGE,
        flow_project_id=None,
    ):
        self.flow_project_id = flow_project_id
        self.local_files = list(local_files)
        self.flow_media_id = flow_media_id
        self.metadata_json = metadata_json or {}
        self.kind = kind


class _FakeRepo:
    """Minimal stand-in for the single DataRepository method the resolver uses."""

    def __init__(self, asset=None):
        self._asset = asset

    def get_asset_by_any_id(self, profile, ref_id):
        return self._asset

    def get_asset_by_flow_media_id(self, profile, ref_id):
        return self._asset


_A_UUID = "550e8400-e29b-41d4-a716-446655440000"


def test_resolve_ref_local_path_returns_on_disk_file(tmp_path: Path) -> None:
    """v0.25.0 #237 fix: a catalogued UUID resolves to its on-disk local file so
    the video attach reuses the proven local-upload path (generated media do not
    surface in Flow's picker search)."""
    from gflow_cli.mcp.tools import _resolve_ref_local_path

    img = tmp_path / "gen.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n")
    repo = _FakeRepo(asset=_Asset([_LocalFile(img)]))
    path, err = _resolve_ref_local_path(repo, "default", _A_UUID)
    assert err is None
    assert path == str(img)


def test_resolve_ref_local_path_unresolvable_uuid_returns_clear_error() -> None:
    """PR #237 review #7: a UUID not in the catalog fails fast with a clear
    'not found' error (no browser round-trip / picker timeout)."""
    from gflow_cli.mcp.tools import _resolve_ref_local_path

    repo = _FakeRepo(asset=None)
    path, err = _resolve_ref_local_path(repo, "default", _A_UUID)
    assert path is None
    assert err is not None
    assert _A_UUID in str(err)
    assert "catalog" in str(err).lower()


def test_resolve_ref_local_path_asset_without_local_file_errors(tmp_path: Path) -> None:
    """An in-catalog asset whose local file is missing on disk fails fast with a
    clear 'not on disk' error (auto-download-by-id is a planned follow-up)."""
    from gflow_cli.mcp.tools import _resolve_ref_local_path

    missing = tmp_path / "pruned.png"  # never written
    repo = _FakeRepo(asset=_Asset([_LocalFile(missing)]))
    path, err = _resolve_ref_local_path(repo, "default", _A_UUID)
    assert path is None
    assert err is not None
    assert _A_UUID in str(err)
    assert "disk" in str(err).lower()


def test_resolve_ref_local_path_skips_cloud_only_files(tmp_path: Path) -> None:
    """Cloud-only rows (storage_provider set, path None/remote) are not usable as
    a local upload; a real on-disk file later in the list is chosen."""
    from gflow_cli.mcp.tools import _resolve_ref_local_path

    img = tmp_path / "gen.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n")
    repo = _FakeRepo(asset=_Asset([_LocalFile(None, storage_provider="gcs"), _LocalFile(img)]))
    path, err = _resolve_ref_local_path(repo, "default", _A_UUID)
    assert err is None
    assert path == str(img)


def test_resolve_payload_refs_i2v_preserves_uuid_name_and_fallback(tmp_path: Path) -> None:
    """MCP I2V preserves UUID identity and adds name/local picker metadata."""
    from gflow_cli.mcp.tools import _resolve_payload_refs

    start = tmp_path / "start.png"
    start.write_bytes(b"\x89PNG\r\n\x1a\n")
    repo = _FakeRepo(asset=_Asset([_LocalFile(start)], metadata_json={"display_name": "Brass key"}))
    payload = {"start_image_ref": _A_UUID, "end_image_ref": _A_UUID}
    err = _resolve_payload_refs(repo, "default", payload, task_type="i2v")
    assert err is None
    assert payload["start_image_ref"] == _A_UUID
    assert payload["start_image_ref_display_name"] == "Brass key"
    assert payload["start_image_ref_local_path"] == str(start)
    assert payload["start_image_ref_local_sha256"] == hashlib.sha256(start.read_bytes()).hexdigest()
    assert payload["end_image_ref"] == _A_UUID
    assert payload["end_image_ref_display_name"] == "Brass key"
    assert payload["end_image_ref_local_path"] == str(start)
    assert payload["end_image_ref_local_sha256"] == hashlib.sha256(start.read_bytes()).hexdigest()
    assert "start_image" not in payload


def test_resolve_payload_refs_i2v_rejects_non_image_asset(tmp_path: Path) -> None:
    from gflow_cli.mcp.tools import _resolve_payload_refs

    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"video")
    repo = _FakeRepo(asset=_Asset([_LocalFile(clip)], kind=AssetKind.VIDEO))
    payload = {"start_image_ref": _A_UUID}

    err = _resolve_payload_refs(repo, "default", payload, task_type="i2v")

    assert err is not None
    assert err["error"]["title"] == "Reference Not Usable"


def test_resolve_payload_refs_r2v_refuses_a_catalogued_video_uuid(tmp_path: Path) -> None:
    """#1540: a clip's media UUID resolves to its .mp4, which the extension-only refusal
    never saw; the catalog kind refuses it with the same 400 naming gflow_edit_video."""
    from gflow_cli.mcp.tools import _resolve_payload_refs

    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"video")
    repo = _FakeRepo(asset=_Asset([_LocalFile(clip)], kind=AssetKind.VIDEO))
    payload: dict[str, object] = {"refs": [_A_UUID]}

    err = _resolve_payload_refs(repo, "default", payload, task_type="r2v")

    assert err is not None
    assert err["error"]["title"] == "Video Clip As Reference"
    assert "gflow_edit_video" in err["error"]["detail"]
    assert "reference_images" not in payload


def test_resolve_payload_refs_i2v_project_alone_is_not_usable() -> None:
    """A catalogued project id is a routing hint, not a frame: still refused (#995)."""
    from gflow_cli.mcp.tools import _resolve_payload_refs

    repo = _FakeRepo(asset=_Asset([], flow_project_id="proj-1"))
    payload = {"start_image_ref": _A_UUID}

    err = _resolve_payload_refs(repo, "default", payload, task_type="i2v")

    assert err is not None
    assert err["error"]["title"] == "Reference Not Usable"
    assert err["error"]["detail"] == (
        f"'{_A_UUID}' has neither a catalog display name nor a verified local image fallback."
    )


def test_resolve_payload_refs_i2v_same_project_uncaptioned_without_file_is_usable() -> None:
    """#2280: matching payload project_id allows an uncaptioned asset without a local copy."""
    from gflow_cli.mcp.tools import _resolve_payload_refs

    repo = _FakeRepo(asset=_Asset([], flow_project_id="proj-1"))
    payload = {"start_image_ref": _A_UUID, "project_id": "proj-1"}

    err = _resolve_payload_refs(repo, "default", payload, task_type="i2v")

    assert err is None
    assert payload["start_image_ref_flow_project_id"] == "proj-1"
    assert "start_image_ref_display_name" not in payload
    assert "start_image_ref_local_path" not in payload


def test_resolve_payload_refs_i2v_uncaptioned_is_refused_when_labs_is_forced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#2280: the labs editor finds a frame by its caption, so the queue could only fail."""
    from gflow_cli.config import reset_settings
    from gflow_cli.mcp.tools import _resolve_payload_refs

    monkeypatch.setenv("GFLOW_CLI_FLOW_HOST", "labs.google")
    reset_settings()
    repo = _FakeRepo(asset=_Asset([], flow_project_id="proj-1"))
    payload = {"start_image_ref": _A_UUID, "project_id": "proj-1"}

    err = _resolve_payload_refs(repo, "default", payload, task_type="i2v")

    assert err is not None
    assert err["error"]["title"] == "Reference Not Usable"


def test_resolve_payload_refs_i2v_cross_project_uncaptioned_without_file_is_refused() -> None:
    """#2280: non-matching project_id still refuses an asset with no caption or local copy."""
    from gflow_cli.mcp.tools import _resolve_payload_refs

    repo = _FakeRepo(asset=_Asset([], flow_project_id="proj-1"))
    payload = {"start_image_ref": _A_UUID, "project_id": "proj-2"}

    err = _resolve_payload_refs(repo, "default", payload, task_type="i2v")

    assert err is not None
    assert err["error"]["title"] == "Reference Not Usable"
    assert err["error"]["detail"] == (
        f"'{_A_UUID}' has neither a catalog display name nor a verified local image fallback."
    )


def test_resolve_payload_refs_i2v_start_and_end_uncaptioned_mixed_and_same_uuid() -> None:
    """#2280: same-project uncaptioned Start+End, mixed caption, and same-UUID pairs succeed."""
    from gflow_cli.mcp.tools import _resolve_payload_refs

    second_uuid = "22222222-2222-4222-8222-222222222222"

    class _ByIdRepo:
        def __init__(self, assets: dict[str, _Asset]) -> None:
            self._assets = assets

        def get_asset_by_flow_media_id(self, _profile: str, media_id: str) -> _Asset | None:
            return self._assets.get(media_id)

    repo = _ByIdRepo(
        {
            _A_UUID: _Asset([], metadata_json={}, flow_project_id="proj-1"),
            second_uuid: _Asset(
                [], metadata_json={"display_name": "Warm lamp"}, flow_project_id="proj-1"
            ),
        }
    )

    # Same uncaptioned UUID in both Start and End
    same_both: dict[str, object] = {
        "start_image_ref": _A_UUID,
        "end_image_ref": _A_UUID,
        "project_id": "proj-1",
    }
    assert _resolve_payload_refs(repo, "default", same_both, task_type="i2v") is None  # type: ignore[arg-type]
    assert same_both["start_image_ref_flow_project_id"] == "proj-1"
    assert same_both["end_image_ref_flow_project_id"] == "proj-1"
    assert "start_image_ref_display_name" not in same_both
    assert "end_image_ref_display_name" not in same_both

    # Uncaptioned Start + captioned End
    mixed: dict[str, object] = {
        "start_image_ref": _A_UUID,
        "end_image_ref": second_uuid,
        "project_id": "proj-1",
    }
    assert _resolve_payload_refs(repo, "default", mixed, task_type="i2v") is None  # type: ignore[arg-type]
    assert "start_image_ref_display_name" not in mixed
    assert mixed["end_image_ref_display_name"] == "Warm lamp"

    # Captioned Start + uncaptioned End
    mixed_rev: dict[str, object] = {
        "start_image_ref": second_uuid,
        "end_image_ref": _A_UUID,
        "project_id": "proj-1",
    }
    assert _resolve_payload_refs(repo, "default", mixed_rev, task_type="i2v") is None  # type: ignore[arg-type]
    assert mixed_rev["start_image_ref_display_name"] == "Warm lamp"
    assert "end_image_ref_display_name" not in mixed_rev


def test_resolve_payload_refs_i2v_records_flow_project() -> None:
    """#1542: catalog flow_project_id rides in the i2v payload for same-project binding."""
    from gflow_cli.mcp.tools import _resolve_payload_refs

    repo = _FakeRepo(
        asset=_Asset([], metadata_json={"display_name": "Stone corridor"}, flow_project_id="proj-1")
    )
    payload = {"start_image_ref": _A_UUID, "end_image_ref": _A_UUID, "project_id": "proj-1"}
    err = _resolve_payload_refs(repo, "default", payload, task_type="i2v")
    assert err is None
    assert payload["start_image_ref_display_name"] == "Stone corridor"
    assert payload["start_image_ref_flow_project_id"] == "proj-1"
    assert payload["end_image_ref_display_name"] == "Stone corridor"
    assert payload["end_image_ref_flow_project_id"] == "proj-1"


def test_resolve_payload_refs_i2v_missing_asset_returns_not_found() -> None:
    """An uncatalogued i2v frame UUID fails pre-queue with Reference Not Found."""
    from gflow_cli.mcp.tools import _resolve_payload_refs

    repo = _FakeRepo(asset=None)
    payload = {"start_image_ref": _A_UUID, "project_id": "proj-1"}

    err = _resolve_payload_refs(repo, "work", payload, task_type="i2v")

    assert err is not None
    assert err["error"]["title"] == "Reference Not Found"
    assert _A_UUID in err["error"]["detail"]
    assert "'work'" in err["error"]["detail"]
    assert "start_image_ref_display_name" not in payload
    assert "start_image_ref_local_path" not in payload
    assert "start_image_ref_flow_project_id" not in payload


def test_resolve_payload_refs_i2v_uncaptioned_local_fallback_succeeds_without_matching_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An uncaptioned asset with a verified local copy succeeds even on project mismatch or labs."""
    from gflow_cli.config import reset_settings
    from gflow_cli.mcp.tools import _resolve_payload_refs

    monkeypatch.setenv("GFLOW_CLI_FLOW_HOST", "labs.google")
    reset_settings()
    img = tmp_path / "fallback.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n")
    digest = hashlib.sha256(img.read_bytes()).hexdigest()
    repo = _FakeRepo(asset=_Asset([_LocalFile(img)], metadata_json={}, flow_project_id=None))
    payload = {"start_image_ref": _A_UUID, "project_id": "proj-2"}

    err = _resolve_payload_refs(repo, "default", payload, task_type="i2v")

    assert err is None
    assert payload["start_image_ref_local_path"] == str(img)
    assert payload["start_image_ref_local_sha256"] == digest
    assert "start_image_ref_display_name" not in payload
    assert "start_image_ref_flow_project_id" not in payload

    # A missing/unverified local file does not count as a fallback.
    pruned = tmp_path / "pruned.png"
    pruned_repo = _FakeRepo(asset=_Asset([_LocalFile(pruned)], metadata_json={}))
    pruned_err = _resolve_payload_refs(
        pruned_repo,
        "default",
        {"start_image_ref": _A_UUID, "project_id": "proj-2"},
        task_type="i2v",
    )
    assert pruned_err is not None
    assert pruned_err["error"]["title"] == "Reference Not Usable"


def test_resolve_payload_refs_i2v_no_refs_and_end_ref_only_and_end_ref_failure() -> None:
    """No-ref payloads are a no-op; end_image_ref alone resolves; end_image_ref errors abort."""
    from gflow_cli.mcp.tools import _resolve_payload_refs

    end_uuid = "22222222-2222-4222-8222-222222222222"

    class _ByIdRepo:
        def __init__(self, assets: dict[str, _Asset]) -> None:
            self._assets = assets
            self.calls: list[str] = []

        def get_asset_by_flow_media_id(self, _profile: str, media_id: str) -> _Asset | None:
            self.calls.append(media_id)
            return self._assets.get(media_id)

    repo = _ByIdRepo(
        {
            _A_UUID: _Asset([], metadata_json={"display_name": "Start"}, flow_project_id="proj-1"),
            end_uuid: _Asset([], metadata_json={}, flow_project_id=None),
        }
    )

    # Local-file i2v payload without UUID refs makes no catalog lookups.
    local_only: dict[str, object] = {"start_image": "local.png", "project_id": "proj-1"}
    assert _resolve_payload_refs(repo, "default", local_only, task_type="i2v") is None  # type: ignore[arg-type]
    assert repo.calls == []

    # end_image_ref alone resolves without touching start_image_ref_*.
    end_only: dict[str, object] = {"end_image_ref": _A_UUID, "project_id": "proj-1"}
    assert _resolve_payload_refs(repo, "default", end_only, task_type="i2v") is None  # type: ignore[arg-type]
    assert end_only["end_image_ref_display_name"] == "Start"
    assert end_only["end_image_ref_flow_project_id"] == "proj-1"
    assert "start_image_ref_display_name" not in end_only

    # Valid start + unusable end (no project id, no caption, no local file) fails naming end_uuid.
    bad_end: dict[str, object] = {
        "start_image_ref": _A_UUID,
        "end_image_ref": end_uuid,
        "project_id": "proj-1",
    }
    err = _resolve_payload_refs(repo, "default", bad_end, task_type="i2v")  # type: ignore[arg-type]
    assert err is not None
    assert err["error"]["title"] == "Reference Not Usable"
    assert end_uuid in err["error"]["detail"]

    # Valid start + missing end returns Reference Not Found naming the missing end UUID.
    missing_uuid = "33333333-3333-4333-8333-333333333333"
    missing_end: dict[str, object] = {
        "start_image_ref": _A_UUID,
        "end_image_ref": missing_uuid,
        "project_id": "proj-1",
    }
    err_missing = _resolve_payload_refs(repo, "default", missing_end, task_type="i2v")  # type: ignore[arg-type]
    assert err_missing is not None
    assert err_missing["error"]["title"] == "Reference Not Found"
    assert missing_uuid in err_missing["error"]["detail"]


def test_resolve_payload_refs_r2v_refs_merge_into_reference_images(tmp_path: Path) -> None:
    """r2v: UUID refs resolve to local paths appended to reference_images; the raw
    'refs' key is consumed and no 'ref_names' is produced."""
    from gflow_cli.mcp.tools import _resolve_payload_refs

    ref = tmp_path / "ref.png"
    ref.write_bytes(b"\x89PNG\r\n\x1a\n")
    existing = tmp_path / "already_local.png"
    existing.write_bytes(b"\x89PNG\r\n\x1a\n")
    repo = _FakeRepo(asset=_Asset([_LocalFile(ref)]))
    payload = {"refs": [_A_UUID], "reference_images": [str(existing)]}
    err = _resolve_payload_refs(repo, "default", payload, task_type="r2v")
    assert err is None
    assert payload["reference_images"] == [str(existing), str(ref)]
    assert "refs" not in payload
    assert "ref_names" not in payload


def test_resolve_payload_refs_image_uncatalogued_uuid_passes_through() -> None:
    """PR #245: an image 'refs' UUID not in the local catalog must pass through
    without error (still a valid media id to attach in place); video errors."""
    from gflow_cli.mcp.tools import _resolve_payload_refs

    repo = _FakeRepo(asset=None)  # UUID not in local catalog
    payload = {"refs": [_A_UUID]}
    # video task type: resolves (and would error on the missing UUID)
    err_video = _resolve_payload_refs(repo, "default", dict(payload), task_type="r2v")
    assert err_video is not None
    # image task type: passes through, no error, no ref_meta (nothing to enrich)
    p_image = dict(payload)
    err_image = _resolve_payload_refs(repo, "default", p_image, task_type="i2i")
    assert err_image is None
    assert p_image["refs"] == [_A_UUID]
    assert "reference_images" not in p_image
    assert "ref_meta" not in p_image


def test_resolve_payload_refs_image_enriches_found_ref(tmp_path: Path) -> None:
    """An image 'refs' UUID that IS in the catalog is enriched with its
    display_name and on-disk local_path (ref_meta) so the transport can select
    the existing asset in the picker (prefer-existing), refs left in place."""
    from gflow_cli.mcp.tools import _resolve_payload_refs

    img = tmp_path / "gen.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n")
    repo = _FakeRepo(asset=_Asset([_LocalFile(img)], metadata_json={"display_name": "Cozy cabin"}))
    payload = {"refs": [_A_UUID]}
    err = _resolve_payload_refs(repo, "default", payload, task_type="i2i")
    assert err is None
    assert payload["refs"] == [_A_UUID]  # not rewritten
    assert payload["ref_meta"] == {
        _A_UUID: {
            "display_name": "Cozy cabin",
            "local_path": str(img),
            "local_sha256": hashlib.sha256(img.read_bytes()).hexdigest(),
        }
    }


def test_resolve_payload_refs_image_enrich_partial_meta_only() -> None:
    """Enrichment records only what's available — a catalogued asset with no
    on-disk file contributes just its display_name (picker-select still works;
    no local-upload fallback for that ref)."""
    from gflow_cli.mcp.tools import _resolve_payload_refs

    repo = _FakeRepo(asset=_Asset([], metadata_json={"display_name": "Named but pruned"}))
    payload = {"refs": [_A_UUID]}
    err = _resolve_payload_refs(repo, "default", payload, task_type="i2i")
    assert err is None
    assert payload["ref_meta"] == {_A_UUID: {"display_name": "Named but pruned"}}


def test_resolve_payload_refs_image_records_flow_project() -> None:
    """#995: the catalog's project rides in ref_meta so the worker can mark a ref of the
    target project ``in_project`` (referenced in place on flow.google.com)."""
    from gflow_cli.mcp.tools import _resolve_payload_refs

    repo = _FakeRepo(
        asset=_Asset([], metadata_json={"display_name": "Clay sun"}, flow_project_id="proj-1")
    )
    payload = {"refs": [_A_UUID], "project_id": "proj-1"}
    err = _resolve_payload_refs(repo, "default", payload, task_type="i2i")
    assert err is None
    assert payload["ref_meta"] == {
        _A_UUID: {"display_name": "Clay sun", "flow_project_id": "proj-1"}
    }


def test_resolve_payload_refs_image_refuses_a_catalogued_video() -> None:
    """#933: a clip's UUID left in ``refs`` would go direct as an out-of-project image
    reference, a billed submit; it is a 400 before the queue."""
    from gflow_cli.mcp.tools import _resolve_payload_refs

    repo = _FakeRepo(asset=_Asset([], flow_media_id=_A_UUID, kind=AssetKind.VIDEO))
    err = _resolve_payload_refs(repo, "default", {"refs": [_A_UUID]}, task_type="i2i")
    assert err is not None
    assert err["error"]["title"] == "Video Clip As Reference"


def test_resolve_payload_refs_image_sends_the_assets_media_id() -> None:
    """#933: a ref matched by workflow id or local id is sent as the asset's media id."""
    from gflow_cli.mcp.tools import _resolve_payload_refs

    repo = _FakeRepo(asset=_Asset([], flow_media_id=_A_UUID, flow_project_id="proj-2"))
    payload = {"refs": ["11111111-2222-4333-8444-555555555555"]}
    assert _resolve_payload_refs(repo, "default", payload, task_type="i2i") is None
    assert payload["refs"] == [_A_UUID]
    assert payload["ref_meta"] == {_A_UUID: {"flow_project_id": "proj-2"}}


def test_format_mcp_error_with_detail_and_remediation() -> None:
    from gflow_cli.errors import ContentPolicyError
    from gflow_cli.mcp.tools import _format_mcp_error, _gflow_error_dict

    exc = ContentPolicyError("Prompt violates policy")
    formatted = _format_mcp_error(exc)
    expected = f"[ContentPolicyError] Prompt violates policy (Remediation: {exc.remediation_hint})"
    assert formatted == expected

    err_dict = _gflow_error_dict(exc)
    assert err_dict["message"] == formatted
    assert err_dict["remediation_hint"] == exc.remediation_hint


def test_format_mcp_error_fallback_to_title_when_detail_empty() -> None:
    from gflow_cli.errors import WireFormatError
    from gflow_cli.mcp.tools import _format_mcp_error

    exc = WireFormatError("")
    formatted = _format_mcp_error(exc)
    expected = f"[WireFormatError] {exc.title} (Remediation: {exc.remediation_hint})"
    assert formatted == expected


def test_format_mcp_error_without_remediation_hint() -> None:
    from gflow_cli.errors import GFlowError
    from gflow_cli.mcp.tools import _format_mcp_error

    exc = GFlowError("Something failed", remediation_hint="")
    formatted = _format_mcp_error(exc)
    assert formatted == "[GFlowError] Something failed"
    assert "(Remediation:" not in formatted


def test_adapt_tools_returns_structured_bad_param_without_echoing_input() -> None:
    """#1478: invalid_tools returns structured problem details and logs only error type/loc."""
    import structlog.testing

    from gflow_cli.mcp.tools import _adapt_tools

    with structlog.testing.capture_logs() as logs:
        res = _adapt_tools(
            [
                {"name": "creative-director", "options": {}},
                {"name": "BAD!TOKEN", "options": {"secret_option_key": 123}},
            ],
            category="image",
            prompt="x",
        )

    assert isinstance(res, dict)
    assert res["status"] == "invalid_tools"
    err = res["error"]
    assert isinstance(err, dict)
    assert err["type"] == "https://gflow-cli.dev/errors/bad-parameter"
    assert err["status"] == 400
    assert (err["charged"], err["next_action"], err["retryable"]) == ("no", "fix_input", False)
    assert "Item 1" in err["detail"]
    assert "BAD!TOKEN" not in str(res)
    assert "secret_option_key" not in str(res)
    assert "123" not in str(res)

    warn = [entry for entry in logs if entry.get("event") == "mcp.tool.invalid_tools"]
    assert len(warn) == 1
    assert warn[0]["index"] == 1
    assert warn[0]["errors"] == [
        {"type": "string_pattern_mismatch", "loc": ["name"]},
        {"type": "string_type", "loc": ["options"]},
    ]
    assert "BAD!TOKEN" not in str(warn[0])
    assert "secret_option_key" not in str(warn[0])
    assert "123" not in str(warn[0])


def test_adapt_tools_refuses_an_option_value_with_a_comma_and_says_why() -> None:
    """#1841: the spec would split it into an option that does not exist; say so instead."""
    from gflow_cli.mcp.tools import _adapt_tools

    res = _adapt_tools(
        [{"name": "creative-director", "options": {"style": "cinema", "mood": "dark, rainy"}}],
        category="image",
        prompt="x",
    )

    assert isinstance(res, dict) and res["status"] == "invalid_tools"
    assert "cannot contain ','" in res["error"]["detail"]
    assert res["error"]["errors"] == [{"field": "tools", "rule": "schema", "limit": None}]
    assert "rainy" not in str(res)


def test_adapt_tools_keeps_the_items_in_order_and_maps_none_to_no_specs() -> None:
    from gflow_cli.mcp.tools import _adapt_tools

    assert _adapt_tools(None, category="image", prompt="x") == ()
    assert _adapt_tools([], category="image", prompt="x") == ()
    items = [{"name": "creative-director", "options": {"style": "cinema"}}, {"name": "storyboard"}]
    assert _adapt_tools(items, category="image", prompt="x") == (
        "creative-director:style=cinema",
        "storyboard",
    )


def test_task_payload_missing_row_returns_indeterminate_problem_details(tmp_path: Path) -> None:
    """#1478: missing task row returns structured indeterminate error + task_id."""
    from gflow_cli.data.store import DataStore
    from gflow_cli.mcp import openai_errors
    from gflow_cli.mcp.tools import task_payload

    db = tmp_path / "empty_queue.db"
    with DataStore.open(db):
        pass

    payload = task_payload("default", "task-missing-42", db)
    assert payload["status"] == "error"
    assert payload["task_id"] == "task-missing-42"
    err = payload["error"]
    assert isinstance(err, dict)
    assert err["type"] == "https://gflow-cli.dev/errors/indeterminate-outcome"
    assert (err["charged"], err["next_action"], err["retryable"]) == ("maybe", "reconcile", False)
    assert "task-missing-42" in err["detail"]

    resp = openai_errors.tool_failure(payload)
    assert resp.status_code == 500
    assert resp.headers["x-should-retry"] == "false"
