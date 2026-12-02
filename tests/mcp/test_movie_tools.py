"""gflow_movie_run (#1459): stdout stays protocol-only, and the queued payload round-trips."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import structlog

from gflow_cli.observability import configure_logging
from gflow_cli.worker import codec


def test_a_movie_run_writes_nothing_to_stdout(
    world: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    """Scenario 19: the whole MCP -> queue -> worker -> service path is silent on stdout, which
    the stdio transport reserves for JSON-RPC, once logging is set up as the server sets it."""
    from tests.features.test_movie_run_mcp_steps import _call, _manifest

    configure_logging()
    try:
        result = _call(world, manifest_toml=_manifest(), run_id="quiet", max_credits=100)
    finally:
        structlog.reset_defaults()

    assert result["status"] == "ok", result
    assert capsys.readouterr().out == ""


def test_movie_payload_round_trips_through_the_codec(tmp_path: Path) -> None:
    """Scenario 27: every key the tool queues is read back by the worker unchanged."""
    payload = {
        "manifest_path": str(tmp_path / "movies" / "r1" / "movie.toml"),
        "out_dir": str(tmp_path / "movies" / "r1"),
        "max_credits": 40,
        "fail_fast": True,
        "run_id": "r1",
        "browser_visibility": "headless",
        "schema_version": codec.CURRENT_SCHEMA_VERSION,
    }

    decoded = codec.decode_payload("movie", payload)

    assert decoded.request == codec.MovieTaskRequest(
        manifest_path=Path(payload["manifest_path"]),
        out_dir=Path(payload["out_dir"]),
        max_credits=40,
        fail_fast=True,
        run_id="r1",
    )
    assert codec.encode_payload("movie", decoded) == payload


@pytest.mark.parametrize("bad", [{"max_credits": -1}, {"max_credits": True}, {"out_dir": "rel"}])
def test_a_malformed_movie_payload_is_refused_before_a_browser(
    tmp_path: Path, bad: dict[str, Any]
) -> None:
    from gflow_cli.errors import QueueSchemaError

    payload = {
        "manifest_path": str(tmp_path / "movie.toml"),
        "out_dir": str(tmp_path),
        "max_credits": 10,
    } | bad

    with pytest.raises(QueueSchemaError):
        codec.decode_payload("movie", payload)


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The same world the BDD steps use: an output directory and a run-wide cap."""
    from gflow_cli.config import reset_settings

    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(out))
    monkeypatch.setenv("GFLOW_CLI_MAX_CREDITS", "100")
    reset_settings()
    return {"out": out, "submits": [], "fail": set(), "fetched": [], "results": []}
