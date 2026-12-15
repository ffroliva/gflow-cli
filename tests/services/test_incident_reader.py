"""Reading the newest complete incident bundle, refusing links and unsafe ids (#1803)."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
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
    def no_read(real: Callable[..., object]) -> Callable[..., object]:
        # Only under this test's home: coverage and pytest call os.lstat while it runs.
        def read(path: object, *args: object, **kwargs: object) -> object:
            if str(path).startswith(str(tmp_path)):
                raise AssertionError("the filesystem was read")
            return real(path, *args, **kwargs)

        return read

    monkeypatch.setattr(Path, "iterdir", no_read(Path.iterdir))
    monkeypatch.setattr(Path, "is_dir", no_read(Path.is_dir))
    monkeypatch.setattr(os, "lstat", no_read(os.lstat))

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


def test_an_unreadable_day_folder_does_not_hide_the_other_days(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _bundle(tmp_path, "20261204T090000Z-old-abc123", day="2026-12-04", manifest=_manifest("old"))
    unreadable = _bundle(tmp_path, "20261205T090000Z-new-abc123", manifest=_manifest("new")).parent
    real_iterdir = Path.iterdir

    def iterdir(self: Path):  # type: ignore[no-untyped-def]
        if self == unreadable:
            raise PermissionError(13, "denied")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", iterdir)

    assert read_manifest(tmp_path)["incident_id"] == "old"


def test_the_manifest_is_read_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _bundle(tmp_path, "20261205T090000Z-only-abc123", manifest=_manifest("only"))
    reads: list[Path] = []
    real_read_text = Path.read_text

    def read_text(self: Path, *args: object, **kwargs: object) -> str:
        reads.append(self)
        return real_read_text(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "read_text", read_text)

    assert read_manifest(tmp_path)["incident_id"] == "only"
    assert [path.name for path in reads] == ["manifest.json"]


@pytest.mark.parametrize("incident_id", ["\u00e9t\u00e9", "\u0663\u0664", "id\u0660"])
def test_a_non_ascii_incident_id_is_refused_before_any_read(
    tmp_path: Path, incident_id: str
) -> None:
    with pytest.raises(ValueError, match="letters, digits"):
        read_manifest(tmp_path, incident_id)


@pytest.mark.parametrize(
    "incident_id",
    [
        "0f1e2d3c-4b5a-4968-8776-655443322110-a1b2c3d4e5",
        "0f1e2d3c4b5a-a1b2c3d4e5",
        "wk-0f1e2d3c-4b5a-4968-8776-655443322110-a1b2c3d4e5",
    ],
)
def test_every_incident_id_the_recorder_mints_is_still_safe(incident_id: str) -> None:
    from gflow_cli.diagnostics import _SAFE_INCIDENT_ID_RE  # pyright: ignore[reportPrivateUsage]

    assert _SAFE_INCIDENT_ID_RE.fullmatch(incident_id)
