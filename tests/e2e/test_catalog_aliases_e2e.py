"""Exercise the installed CLI against an isolated catalog. No Flow account required."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from gflow_cli.config import get_settings
from tests.cli.test_cli_data import _seed_db

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_data]


def test_catalog_aliases_through_console_script() -> None:
    exe = shutil.which("gflow", path=str(Path(sys.executable).parent))
    assert exe is not None

    def run(*args: str, code: int = 0) -> str:
        result = subprocess.run([exe, *args], capture_output=True, encoding="utf-8", timeout=60)
        assert result.returncode == code, result.stderr
        return result.stdout

    db = get_settings().resolved_db_path()
    _seed_db(db, media_id="catalog-image")
    assert json.loads(run("generations", "list", "images", "--json"))["media_id"] == "catalog-image"
    assert run("generations", "list", "videos", "--json") == ""
    assert "catalog-image" in run("generations", "show", "catalog-image")
    # An image hits the real recovery service's video-only guard before any network call.
    run("download", "catalog-image", "--json", code=11)
    (db.parent / "image.png").unlink()
    assert "Pruned 1" in run("generations", "purge")
    assert json.loads(run("data", "list", "images", "--json"))["copy_count"] == 0
