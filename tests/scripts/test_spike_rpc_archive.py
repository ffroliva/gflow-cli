"""Offline checks for the saved RPC inventory report."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

MODULES = ["XRV0Af", "wO1vlb"]


def _record(
    build: str,
    first_seen: str,
    ids: list[str],
    previous: str | None,
    added: list[str] | None = None,
    removed: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "build": build,
        "first_seen": first_seen,
        "modules": MODULES,
        "ids": sorted(ids),
        "catalog_missing": [],
        "previous_build": previous,
        "added": sorted(added or []),
        "removed": sorted(removed or []),
    }


def _write(root: Path, record: dict[str, Any], filename: str | None = None) -> None:
    path = root / (filename or f"{record['build']}.json")
    path.write_text(json.dumps(record), encoding="utf-8")


def _run(root: Path) -> subprocess.CompletedProcess[str]:
    script = Path(__file__).parents[2] / "scripts" / "dev" / "spike_rpc_archive.py"
    return subprocess.run(
        [sys.executable, str(script), str(root)],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def test_report_sorts_first_seen_and_counts_pair_events_separately_from_net_change(
    tmp_path: Path,
) -> None:
    newest = _record(
        "new", "2026-12-03T00:00:00Z", ["aaaa1", "bbbb2", "cccc3"], "mid", ["cccc3"], ["dddd4"]
    )
    newest["modules"] = list(reversed(MODULES))
    _write(tmp_path, newest, "a.json")
    _write(
        tmp_path, _record("old", "2026-12-01T00:00:00+00:00", ["aaaa1", "bbbb2"], None), "z.json"
    )
    _write(
        tmp_path,
        _record("mid", "2026-12-02T00:00:00Z", ["aaaa1", "bbbb2", "dddd4"], "old", ["dddd4"]),
        "m.json",
    )

    result = _run(tmp_path)

    assert result.returncode == 0
    assert "Builds: 3" in result.stdout
    assert "First seen: 2026-12-01T00:00:00+00:00" in result.stdout
    assert "Newest build first seen: 2026-12-03T00:00:00+00:00" in result.stdout
    assert "Comparable pairs: 2" in result.stdout
    assert "Changed pairs: 2" in result.stdout
    assert "Added events: 2" in result.stdout
    assert "Removed events: 1" in result.stdout
    assert "Net change: +1" in result.stdout


@pytest.mark.parametrize(
    "records", [[], [_record("only", "2026-12-01T00:00:00Z", ["aaaa1"], None)]]
)
def test_report_handles_zero_and_one_build(tmp_path: Path, records: list[dict[str, Any]]) -> None:
    for record in records:
        _write(tmp_path, record)

    result = _run(tmp_path)

    assert result.returncode == 0
    assert f"Builds: {len(records)}" in result.stdout
    assert "Comparable pairs: 0" in result.stdout
    assert "Changed pairs: 0" in result.stdout
    assert "Added events: 0" in result.stdout
    assert "Removed events: 0" in result.stdout
    assert "Net change: 0" in result.stdout


@pytest.mark.parametrize(
    ("records", "mutate"),
    [
        (
            [
                _record("a", "2026-12-01T00:00:00Z", ["aaaa1"], None),
                _record("a", "2026-12-02T00:00:00Z", ["aaaa1"], "a"),
            ],
            None,
        ),
        (
            [
                _record("a", "2026-12-01T00:00:00Z", ["aaaa1"], None),
                _record("b", "2026-12-01T00:00:00Z", ["aaaa1"], "a"),
            ],
            None,
        ),
        (
            [
                _record("a", "2026-12-01T00:00:00Z", ["aaaa1"], None),
                _record("b", "2026-12-02T00:00:00Z", ["aaaa1"], None),
            ],
            None,
        ),
        (
            [
                _record("a", "2026-12-01T00:00:00Z", ["aaaa1"], None),
                _record("b", "2026-12-02T00:00:00Z", ["aaaa1"], "a"),
            ],
            "modules",
        ),
        (
            [
                _record("a", "2026-12-01T00:00:00Z", ["aaaa1"], None),
                _record("b", "2026-12-02T00:00:00Z", ["aaaa1", "bbbb2"], "a"),
            ],
            "added",
        ),
        (
            [
                _record("a", "2026-12-01T00:00:00Z", ["aaaa1"], None),
                _record("b", "2026-12-02T00:00:00Z", ["aaaa1"], "a"),
            ],
            "ids",
        ),
    ],
)
def test_ambiguous_or_inconsistent_archives_are_rejected(
    tmp_path: Path, records: list[dict[str, Any]], mutate: str | None
) -> None:
    if mutate:
        if mutate == "modules":
            records[1][mutate] = ["other1"]
        elif mutate == "ids":
            records[1][mutate] = ["aaaa1", "aaaa1"]
        else:
            records[1][mutate] = []
    for index, record in enumerate(records):
        _write(tmp_path, record, f"{index}.json")

    result = _run(tmp_path)

    assert result.returncode != 0
    assert "invalid archive" in result.stderr


@pytest.mark.parametrize("lookup_error", [None, PermissionError], ids=["list", "traverse"])
def test_directory_access_error_does_not_report_an_empty_archive(
    tmp_path: Path, lookup_error: type[PermissionError] | None
) -> None:
    from scripts.dev.spike_rpc_archive import build_report

    _write(tmp_path, _record("one", "2026-12-01T00:00:00Z", ["aaaa1"], None))
    assert build_report(tmp_path).build_count == 1
    # Path.iterdir uses listdir or scandir depending on the Python version.
    with (
        patch.object(Path, "is_dir", return_value=True, side_effect=lookup_error),
        patch("os.scandir", side_effect=PermissionError),
        patch("os.listdir", side_effect=PermissionError),
        pytest.raises(ValueError, match="invalid archive"),
    ):
        build_report(tmp_path)


def test_malformed_json_is_rejected_without_echoing_path_or_contents(tmp_path: Path) -> None:
    path = tmp_path / "private-name.json"
    path.write_text('{"token":"synthetic-secret"', encoding="utf-8")
    result = _run(tmp_path)

    assert result.returncode != 0
    assert "invalid archive" in result.stderr
    assert str(tmp_path) not in result.stderr
    assert "synthetic-secret" not in result.stderr


def test_catalog_missing_keeps_the_writers_catalog_order(tmp_path: Path) -> None:
    from scripts.canary import rpc_drift

    draft = rpc_drift.Drift(
        state=rpc_drift.ID_GONE, build="new", inventory=("aaaa1",), missing=("zzzz9", "bbbb2")
    )
    rpc_drift.archive(draft, tmp_path, "2026-12-01T00:00:00Z")
    result = _run(tmp_path)
    assert result.returncode == 0
    assert "Builds: 1" in result.stdout and "Changed pairs: 0" in result.stdout


@pytest.mark.parametrize(
    "changes",
    [
        {"build": " "},
        {"modules": ["  "]},
        {"catalog_missing": ["aaaa1"]},
        {"first_seen": "0001-01-01T00:00:00+01:00"},
        {"first_seen": "2026-12-03T01:00:00+02:99"},
        {},
    ],
)
def test_invalid_initial_inventory_fails_without_a_traceback(
    tmp_path: Path, changes: dict[str, object]
) -> None:
    record = _record("first", "2026-12-01T00:00:00Z", ["aaaa1"], None)
    if changes:
        record.update(changes)
    else:
        del record["previous_build"]
    _write(tmp_path, record, "input.json")
    result = _run(tmp_path)
    assert result.returncode == 2
    assert result.stderr.strip() == "error: invalid archive"


def test_duplicate_json_fields_are_rejected(tmp_path: Path) -> None:
    record = _record("one", "2026-12-01T00:00:00Z", ["aaaa1"], None)
    duplicate = '{"build":"one",' + json.dumps(record)[1:]
    (tmp_path / "duplicate.json").write_text(duplicate, encoding="utf-8")

    result = _run(tmp_path)

    assert result.returncode != 0
    assert "invalid archive" in result.stderr


def test_cli_accepts_a_non_ascii_directory_path(tmp_path: Path) -> None:
    archive = tmp_path / "inventário-équipe"
    archive.mkdir()
    _write(archive, _record("only", "2026-12-01T00:00:00Z", ["aaaa1"], None))
    result = _run(archive)

    assert result.returncode == 0
    assert "Builds: 1" in result.stdout
    assert "Comparable pairs: 0" in result.stdout
