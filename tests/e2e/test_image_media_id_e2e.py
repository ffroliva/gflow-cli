"""E2E for #1988: the ``media_name`` a UI image run reports is the one Flow's grid resolves.

``image upscale`` finds its tile by that id, so an id that is not the media id fails with
exit 23. **Cost: zero** (one image, one 2K upscale).

    GFLOW_CLI_E2E_PROFILE=<profile> uv run pytest -m e2e_image \
        tests/e2e/test_image_media_id_e2e.py -v
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner, Result

from gflow_cli.api.transports import _mc_submit_observe
from gflow_cli.cli import main
from gflow_cli.config import reset_settings

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_image]


def _payload(result: Result) -> dict[str, object]:
    """The pretty-printed JSON envelope; log lines around it are single-line."""
    assert result.exit_code == 0, result.output
    lines = result.output.splitlines(keepends=True)
    start = next(i for i, line in enumerate(lines) if line.strip() == "{")
    return json.JSONDecoder().raw_decode("".join(lines[start:]))[0]


def test_an_image_from_the_flow_ui_upscales_by_its_reported_id(
    e2e_profile_dir: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = e2e_profile_dir.name.removeprefix("profile_")
    monkeypatch.delenv("GFLOW_CLI_DB_PATH", raising=False)  # upscale reads the catalog row
    monkeypatch.setenv("GFLOW_CLI_TRANSPORT", "ui_automation")
    reset_settings()
    runner = CliRunner()
    # ``--json`` carries no log lines, so record whether the status parser read an image.
    parsed: list[object] = []
    parse = _mc_submit_observe._status_records

    def spy(*args: Any) -> Any:
        records = parse(*args)
        parsed.extend(records)
        return records

    monkeypatch.setattr(_mc_submit_observe, "_status_records", spy)

    generated = runner.invoke(
        main,
        ["image", "t2i", "a red kite over a grey sea", "--profile", profile]
        + ["--out", str(tmp_path), "--json"],
    )
    made = _payload(generated)
    if not parsed:
        pytest.skip("this account is not served the iFxMud image wire")
    image = made["images"][0]  # type: ignore[index]

    upscaled = runner.invoke(
        main,
        ["image", "upscale", image["media_name"], "--project", str(made["project_id"])]
        + ["--scale", "2k", "--profile", profile, "--out", str(tmp_path / "2k")],
    )

    assert upscaled.exit_code == 0, upscaled.output
    assert list((tmp_path / "2k").rglob("*_2k.*")), upscaled.output
