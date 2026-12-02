"""Characterization (golden master) of ``gflow movie run`` before its run loop moves (#1459).

The run loop moves out of ``cli_movie.py`` into ``services/movie_run.py`` so the MCP tool can
call it. Pinned before the move, so the move can prove a CLI user sees nothing change:

* what ``movie run`` prints on stdout, its exit code, and the state and handoff files it
  writes, for four runs: every scene delivered, some delivered, none delivered, and a resume
  that fetches a billed scene (#1717);
* the source hash of every function that moves. A move keeps each body byte-identical, so the
  hash holds; an edit to a body or a signature changes it.

The fakes patch the run module wherever it lives (``services.movie_run`` once it exists,
``cli_movie`` before). Expected values live in ``fixtures/movie_run_golden.json``, first
recorded before the move; each later re-record names its reason in the commit. Re-record with:

    RECORD_MOVIE_RUN_GOLDEN=1 uv run pytest tests/cli/test_cli_movie_golden.py
"""

from __future__ import annotations

import hashlib
import importlib
import inspect
import json
import os
import re
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from click.testing import CliRunner

from gflow_cli.api.submit_policy import BrowserVisibility
from gflow_cli.api.transports.migrated_recover import RecoveredClip
from gflow_cli.api.video import VideoResult, VideoStatus
from gflow_cli.cli import main as cli_main
from gflow_cli.errors import UiSelectorDriftError
from gflow_cli.movie_manifest import MovieManifest, MovieState, SceneState

FIXTURE = Path(__file__).parent / "fixtures" / "movie_run_golden.json"
RECORD = os.environ.get("RECORD_MOVIE_RUN_GOLDEN") == "1"

#: Functions of the run loop; each keeps its source byte-identical through the move.
MOVED = (
    "_sync_scene_instructions",
    "_preserve_movie_cap_partials",
    "_on_disk",
    "_needs_fetch",
    "_fetch_billed_clip",
    "_typed_fetch_error",
    "_record_scene_success",
    "_handle_scene_failure",
    "_run_one_scene",
    "_write_handoff",
    "_run_movie",
    "_is_partial",
    "_run_scenes",
    "_fetch_billed_clips",
    "_generate_scenes",
    "_create_movie_characters",
    "_create_character",
    "_resolve_entities",
    "_resolve_entity_names",
    "_scene_request",
    "_plain_movie",
    "_planned_routes",
    "_planned_scene_route",
    "_generate_scene",
    "_ffmpeg_concat",
)

_MANIFEST = """\
title = "Golden"
project = "proj-golden"

[[scenes]]
id = "s1"
action = "A lighthouse at dusk"

[[scenes]]
id = "s2"
action = "Waves against the rocks"
"""


def _run_module() -> ModuleType:
    """Where the run loop lives now: the service once it exists, the CLI module before."""
    try:
        return importlib.import_module("gflow_cli.services.movie_run")
    except ModuleNotFoundError:
        return importlib.import_module("gflow_cli.cli_movie")


class _FakeClient:
    """A FlowApiClient double: each generate_video call takes the next outcome."""

    def __init__(self, outcomes: list[str | Exception]) -> None:
        self.outcomes = outcomes
        self.page = MagicMock()

    async def __aenter__(self) -> _FakeClient:
        return self

    async def __aexit__(self, *exc: object) -> bool:
        return False

    async def generate_video(self, *, out_dir: Path, **kwargs: Any) -> VideoResult:
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        path = out_dir / f"{outcome}.mp4"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"clip")
        return VideoResult(
            status=VideoStatus(media_id=outcome, status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
            local_path=path,
            flow_operation_id=f"op-{outcome}",
        )


def _normalize(text: str, tmp_path: Path) -> str:
    """Whitespace-free, with the temp dir replaced, so console wrapping cannot move it."""
    flat = re.sub(r"\s+", "", text)
    for form in {str(tmp_path), str(tmp_path).replace("\\", "/"), json.dumps(str(tmp_path))[1:-1]}:
        flat = flat.replace(re.sub(r"\s+", "", form), "<TMP>")
    # One fixture for every OS: Windows paths print with "\" (and "\\" inside JSON).
    return flat.replace("\\\\", "/").replace("\\", "/")


@pytest.fixture
def movie_dir(tmp_path: Path) -> Iterator[Path]:
    (tmp_path / "movie.toml").write_text(_MANIFEST, encoding="utf-8")
    yield tmp_path


def _run(tmp_path: Path, outcomes: list[str | Exception]) -> dict[str, Any]:
    module = _run_module()
    fetched = tmp_path / "out" / "m-billed.mp4"

    async def recover(page: object, **kwargs: Any) -> RecoveredClip:
        fetched.parent.mkdir(parents=True, exist_ok=True)
        fetched.write_bytes(b"clip")
        return RecoveredClip(
            media_id=str(kwargs["media_id"]), workflow_id="wf", path=fetched, bytes=4
        )

    manifest = tmp_path / "movie.toml"
    with (
        patch("gflow_cli.cli_movie._resolve_profile", return_value="golden"),
        patch("gflow_cli.cli_movie._make_provider_dir", return_value=tmp_path / "profile"),
        patch.object(module, "FlowApiClient", return_value=_FakeClient(outcomes)),
        patch.object(module, "OperationRecorder") as recorder,
        patch.object(
            module,
            "video_client_visibility",
            new=AsyncMock(return_value=BrowserVisibility.HEADLESS),
        ),
        patch.object(module, "ui_surface_visibility", return_value=BrowserVisibility.HEADLESS),
        patch.object(module, "recover_clip", new=AsyncMock(side_effect=recover)),
        patch("asyncio.sleep", new=AsyncMock()),
    ):
        recorder.open.return_value = MagicMock()
        result = CliRunner().invoke(
            cli_main, ["movie", "run", str(manifest), "--out-dir", str(tmp_path / "out")]
        )
    state = json.loads((tmp_path / "movie-state.json").read_text(encoding="utf-8"))
    handoff = json.loads((tmp_path / "movie-handoff.json").read_text(encoding="utf-8"))
    for doc in (state, handoff):
        doc.pop("updated_at", None)
        doc.pop("generated_at", None)
    handoff.get("generator", {}).pop("version", None)  # moves with every release
    return {
        "exit_code": result.exit_code,
        "stdout": _normalize(result.stdout, tmp_path),
        "state": _normalize(json.dumps(state, sort_keys=True), tmp_path),
        "handoff": _normalize(json.dumps(handoff, sort_keys=True), tmp_path),
    }


def _drift() -> UiSelectorDriftError:
    return UiSelectorDriftError(detail="composer drift", charged="no")


def _observed(movie_dir: Path) -> dict[str, Any]:
    observed: dict[str, Any] = {}
    for case, outcomes in {
        "all_ok": ["m1", "m2"],
        "partial": ["m1", _drift()],
        "none_delivered": [_drift(), _drift()],
    }.items():
        case_dir = movie_dir / case
        case_dir.mkdir()
        (case_dir / "movie.toml").write_text(_MANIFEST, encoding="utf-8")
        observed[case] = _run(case_dir, outcomes)

    resume = movie_dir / "resume_fetch"
    resume.mkdir()
    (resume / "movie.toml").write_text(_MANIFEST, encoding="utf-8")
    manifest = MovieManifest.from_toml_path(resume / "movie.toml")
    from gflow_cli.composition import compose_prompt, resume_hash

    state = MovieState(title=manifest.title, project=manifest.project)
    for scene, media_id in zip(manifest.scenes, ("m-disk", "m-billed"), strict=True):
        prompt = compose_prompt(manifest.style, scene, manifest.characters)
        local = resume / "out" / f"{media_id}.mp4"
        if media_id == "m-disk":
            local.parent.mkdir(parents=True, exist_ok=True)
            local.write_bytes(b"clip")
        state.scenes[scene.id] = SceneState(
            media_id=media_id,
            flow_operation_id=None,
            local_path=str(local) if media_id == "m-disk" else None,
            status="completed",
            prompt=prompt,
            style_hash=resume_hash(prompt),
        )
    state.save(MovieState.state_path_for(resume / "movie.toml"))
    observed["resume_fetch"] = _run(resume, [])
    return observed


#: Names made public by the move; hashed under their old names so a rename is not a body change.
RENAMED = {"_run_movie": "run_movie", "_needs_fetch": "needs_fetch"}


def _source_hashes() -> dict[str, str]:
    module = _run_module()
    hashes: dict[str, str] = {}
    for name in MOVED:
        source = inspect.getsource(
            getattr(module, RENAMED.get(name, name), None) or getattr(module, name)
        )
        for old, new in RENAMED.items():
            source = re.sub(rf"\b{new}\b", old, source)
        hashes[name] = hashlib.sha256(source.encode()).hexdigest()[:16]
    return hashes


@pytest.mark.skipif(not RECORD, reason="set RECORD_MOVIE_RUN_GOLDEN=1 to re-record")
def test_record(movie_dir: Path) -> None:
    FIXTURE.parent.mkdir(parents=True, exist_ok=True)
    FIXTURE.write_text(
        json.dumps({"runs": _observed(movie_dir), "sources": _source_hashes()}, indent=2) + "\n",
        encoding="utf-8",
    )


def test_cli_behaviour_is_unchanged(movie_dir: Path) -> None:
    expected = json.loads(FIXTURE.read_text(encoding="utf-8"))["runs"]
    observed = _observed(movie_dir)
    for case in expected:
        assert observed[case] == expected[case], case
    assert {c: r["exit_code"] for c, r in observed.items()} == {
        "all_ok": 0,
        "partial": 80,
        "none_delivered": 23,
        "resume_fetch": 0,
    }


def test_moved_functions_keep_their_source() -> None:
    expected = json.loads(FIXTURE.read_text(encoding="utf-8"))["sources"]
    assert _source_hashes() == expected
