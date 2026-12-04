"""The #1195 catalog names are alternate spellings of the data commands."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock

import click
import pytest
from click.testing import CliRunner

from gflow_cli.cli import main
from gflow_cli.config import get_settings
from gflow_cli.data.models import AssetKind
from gflow_cli.services.media_recovery import DownloadedMedia
from gflow_cli.telemetry import leaf_and_flags
from tests.cli.test_cli_data import _seed_db, _seed_extra_profile

ALIASES = [
    ("download", "data download"),
    ("generations list", "data list"),
    ("generations show", "data media"),
    ("generations purge", "data prune"),
    *[
        (f"generations list {kind}", f"data list {kind}")
        for kind in ("projects", "images", "videos", "errors", "profiles")
    ],
]


def _command(path: str) -> click.Command:
    cmd: click.Command = main
    for name in path.split():
        assert isinstance(cmd, click.Group)
        cmd = cmd.commands[name]
    return cmd


@pytest.mark.parametrize(("alias", "canonical"), ALIASES)
def test_alias_shares_callback_and_params_and_names_its_target(alias: str, canonical: str) -> None:
    original = _command(canonical)
    cmd = _command(alias)
    assert cmd.callback is original.callback
    assert cmd.params == original.params
    assert leaf_and_flags(main, alias.split()) == leaf_and_flags(main, canonical.split())
    runner = CliRunner()
    result = runner.invoke(main, [*alias.split(), "--help"])
    assert result.exit_code == 0
    assert f"gflow {canonical}" in result.output
    assert "Alias for" not in runner.invoke(main, [*canonical.split(), "--help"]).output
    discovery = runner.invoke(main, [*alias.split(), "--help", "--json"])
    assert discovery.exit_code == 0
    paths = [entry["path"] for entry in json.loads(discovery.stdout)["commands"]]
    assert paths and all(path[: len(alias.split())] == alias.split() for path in paths)


def test_bare_groups_describe_their_canonical_commands() -> None:
    runner = CliRunner()
    result = runner.invoke(main, ["generations", "--help"])
    assert result.exit_code == 0
    assert "gflow data" in result.output
    original = runner.invoke(main, ["data", "list"])
    alias = runner.invoke(main, ["generations", "list"])
    assert alias.exit_code == original.exit_code == 2
    assert original.output.split("Commands:")[1].strip() in alias.output


@pytest.mark.parametrize(
    ("alias", "canonical", "args", "expected"),
    [
        ("generations list images", "data list images", "--json --limit 1", "image-id"),
        ("generations list videos", "data list videos", "--json --all-copies", "video-id"),
        ("generations show", "data media", "image-id --profile default", "image-id"),
        ("generations purge", "data prune", "--dry-run --profile default", "1 dead row"),
    ],
)
def test_catalog_output_matches(alias: str, canonical: str, args: str, expected: str) -> None:
    db = get_settings().resolved_db_path()
    _seed_db(db, media_id="image-id")
    _seed_extra_profile(
        db, profile="video", asset_id="asset-v", media_id="video-id", kind=AssetKind.VIDEO
    )
    (db.parent / "image.png").unlink()
    runner = CliRunner()
    original = runner.invoke(main, [*canonical.split(), *args.split()])
    result = runner.invoke(main, [*alias.split(), *args.split()])
    assert result.exit_code == original.exit_code == 0
    assert result.stdout == original.stdout
    assert expected in result.stdout


def test_download_json_matches_with_the_same_backend_arguments(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    clip = DownloadedMedia("media-id", "workflow", "test", "project", tmp_path / "clip.mp4", 123)
    recover = AsyncMock(return_value=clip)
    monkeypatch.setattr("gflow_cli.cli_data.download_media", recover)
    runner = CliRunner()
    args = ["media-id", "--out", str(tmp_path), "--profile", "test", "--json"]
    original = runner.invoke(main, ["data", "download", *args])
    result = runner.invoke(main, ["download", *args])
    assert result.exit_code == original.exit_code == 0
    assert result.stdout == original.stdout
    assert json.loads(result.stdout)["media_id"] == clip.media_id
    assert recover.await_count == 2
    recover.assert_awaited_with(media_id="media-id", out_dir=tmp_path, profile="test")
