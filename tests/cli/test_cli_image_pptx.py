"""`gflow image pptx` CLI surface."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

pytest.importorskip("pptx")

from gflow_cli.cli import main  # noqa: E402

_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1600 900">'
    '<rect x="0" y="0" width="1600" height="900" fill="#0b1f3a"/>'
    '<text x="80" y="120" font-size="64" fill="#ffffff">Quarterly review</text></svg>'
)


def test_cli_pptx_json_reports_counts_and_charged_no(tmp_path: Path) -> None:
    src = tmp_path / "slide.svg"
    src.write_text(_SVG, encoding="utf-8")
    out = tmp_path / "deck.pptx"

    res = CliRunner().invoke(main, ["image", "pptx", str(src), "--out-file", str(out), "--json"])

    assert res.exit_code == 0, res.output
    payload = json.loads(res.stdout)
    assert payload["status"] == "ok"
    assert payload["slides"] == 1
    assert payload["text_boxes"] == 1
    assert payload["shapes"] == 1
    assert payload["charged"] == "no"
    assert out.is_file()


def test_cli_pptx_refuses_existing_output(tmp_path: Path) -> None:
    src = tmp_path / "slide.svg"
    src.write_text(_SVG, encoding="utf-8")
    out = tmp_path / "deck.pptx"
    out.write_bytes(b"keep")

    res = CliRunner().invoke(main, ["image", "pptx", str(src), "--out-file", str(out), "--json"])

    assert res.exit_code == 1
    error = json.loads(res.stdout)["error"]
    assert error["type"] == "https://gflow-cli.dev/errors/svg-conversion"
    assert error["charged"] == "no"
    assert out.read_bytes() == b"keep"


def test_cli_pptx_requires_existing_inputs_and_out_file(tmp_path: Path) -> None:
    runner = CliRunner()
    missing = runner.invoke(
        main, ["image", "pptx", str(tmp_path / "nope.svg"), "--out-file", "x.pptx"]
    )
    assert missing.exit_code == 2
    src = tmp_path / "slide.svg"
    src.write_text(_SVG, encoding="utf-8")
    no_out = runner.invoke(main, ["image", "pptx", str(src)])
    assert no_out.exit_code == 2


def test_cli_pptx_prints_a_path_with_markup_brackets(tmp_path: Path) -> None:
    src = tmp_path / "slide.svg"
    src.write_text(_SVG, encoding="utf-8")
    folder = tmp_path / "["
    folder.mkdir()
    out = folder / "red].pptx"

    res = CliRunner().invoke(main, ["image", "pptx", str(src), "--out-file", str(out)])

    assert res.exit_code == 0, res.output
    assert "[/red].pptx" in res.output.replace("\n", "")
    assert out.is_file()
