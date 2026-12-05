"""Reading the newest complete incident bundle, refusing links and unsafe ids (#1803)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from gflow_cli.errors import ConfigurationError
from gflow_cli.json_output import exit_code_for
from gflow_cli.services.incident_reader import read_manifest


def _bundle(
    home: Path,
    name: str,
    *,
    day: str = "2026-12-05",
    manifest: dict[str, object] | None = None,
    pending: bool = False,
) -> Path:
    bundle = home / "incidents" / day / name
    bundle.mkdir(parents=True)
    if manifest is not None:
        (bundle / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    if pending:
        (bundle / ".pending").write_bytes(b"\0{}")
    return bundle


def _manifest(incident_id: str) -> dict[str, object]:
    return {"schema": "gflow-incident-v1", "incident_id": incident_id}


def _link(link: Path, target: Path) -> None:
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def test_the_newest_complete_bundle_is_read(tmp_path: Path) -> None:
    _bundle(tmp_path, "20261204T090000Z-old-abc123", day="2026-12-04", manifest=_manifest("old"))
    _bundle(tmp_path, "20261205T090000Z-mid-abc123", manifest=_manifest("mid"))
    _bundle(tmp_path, "20261205T100000Z-staged-abc123", pending=True)

    assert read_manifest(tmp_path)["incident_id"] == "mid"


def test_a_bundle_still_being_finalized_is_skipped(tmp_path: Path) -> None:
    _bundle(tmp_path, "20261205T090000Z-done-abc123", manifest=_manifest("done"))
    _bundle(tmp_path, "20261205T100000Z-busy-abc123", manifest=_manifest("busy"), pending=True)

    assert read_manifest(tmp_path)["incident_id"] == "done"


@pytest.mark.parametrize(
    "bad",
    [
        {"schema": "something-else"},
        ["not", "an", "object"],
    ],
)
def test_a_manifest_that_is_not_ours_is_skipped(tmp_path: Path, bad: object) -> None:
    _bundle(tmp_path, "20261205T090000Z-good-abc123", manifest=_manifest("good"))
    newer = _bundle(tmp_path, "20261205T100000Z-bad-abc123")
    (newer / "manifest.json").write_text(json.dumps(bad), encoding="utf-8")

    assert read_manifest(tmp_path)["incident_id"] == "good"


def test_an_oversized_manifest_is_skipped(tmp_path: Path) -> None:
    _bundle(tmp_path, "20261205T090000Z-good-abc123", manifest=_manifest("good"))
    big = _manifest("big") | {"padding": "x" * 70_000}
    _bundle(tmp_path, "20261205T100000Z-big-abc123", manifest=big)

    assert read_manifest(tmp_path)["incident_id"] == "good"


def test_a_named_incident_is_read(tmp_path: Path) -> None:
    _bundle(tmp_path, "20261205T090000Z-wanted-abc123", manifest=_manifest("wanted"))
    _bundle(tmp_path, "20261205T100000Z-newer-abc123", manifest=_manifest("newer"))

    assert read_manifest(tmp_path, "wanted")["incident_id"] == "wanted"


@pytest.mark.parametrize("unsafe", ["../../.ssh", "a/b", "a\\b", "", "x" * 81, "a b"])
def test_an_unsafe_incident_id_is_refused_before_any_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unsafe: str
) -> None:
    def no_read(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("the filesystem was read")

    monkeypatch.setattr(Path, "iterdir", no_read)
    monkeypatch.setattr(Path, "is_dir", no_read)
    monkeypatch.setattr(os, "lstat", no_read)

    with pytest.raises(ValueError, match="incident id"):
        read_manifest(tmp_path, unsafe)


def test_no_bundle_names_the_capture_setting(tmp_path: Path) -> None:
    _bundle(tmp_path, "20261205T100000Z-staged-abc123", pending=True)

    with pytest.raises(ConfigurationError) as caught:
        read_manifest(tmp_path)

    assert "GFLOW_CLI_INCIDENT_CAPTURE" in caught.value.detail
    assert str(tmp_path) not in str(caught.value)
    assert exit_code_for(caught.value) == 11


def test_no_incidents_folder_names_the_capture_setting(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="GFLOW_CLI_INCIDENT_CAPTURE"):
        read_manifest(tmp_path)
    assert not (tmp_path / "incidents").exists()  # a read-only command creates nothing


def test_an_unknown_named_incident_names_the_capture_setting(tmp_path: Path) -> None:
    _bundle(tmp_path, "20261205T090000Z-other-abc123", manifest=_manifest("other"))

    with pytest.raises(ConfigurationError, match="GFLOW_CLI_INCIDENT_CAPTURE"):
        read_manifest(tmp_path, "missing")


def test_a_linked_incidents_folder_is_not_followed(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    _bundle(elsewhere, "20261205T090000Z-lured-abc123", manifest=_manifest("lured"))
    home = tmp_path / "home"
    home.mkdir()
    _link(home / "incidents", elsewhere / "incidents")

    with pytest.raises(ConfigurationError, match="link"):
        read_manifest(home)


def test_a_linked_day_or_bundle_folder_is_not_followed(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    lured = _bundle(elsewhere, "20261205T110000Z-lured-abc123", manifest=_manifest("lured"))
    home = tmp_path / "home"
    _bundle(home, "20261205T090000Z-real-abc123", manifest=_manifest("real"))
    _link(home / "incidents" / "2026-12-05" / lured.name, lured)
    _link(home / "incidents" / "2026-12-06", elsewhere / "incidents" / "2026-12-05")

    assert read_manifest(home)["incident_id"] == "real"
