"""#2068: a retired model is refused before a browser, a project, an upload or a submit.

Every route runs for real up to a recording ``FlowApiClient``. The client itself only warns, so a
route that forgets the check submits, and ``CALLS`` shows it.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Self
from unittest.mock import AsyncMock, MagicMock

import pytest
from click.testing import CliRunner

from gflow_cli import _cli_helpers, cli_image, cli_video, cli_video_edit, image_batch
from gflow_cli.api import model_catalog as catalog
from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.dto import ProjectInfo
from gflow_cli.api.image import Aspect as ImageAspect
from gflow_cli.api.image import GenerateImageRequest, ImageRef
from gflow_cli.api.image import Model as ImageModel
from gflow_cli.api.model_catalog import ModelFamily
from gflow_cli.api.video import EditVideoRequest, VideoModel
from gflow_cli.cli import main
from gflow_cli.cli_image_params import I2IParams
from gflow_cli.composition import Character, Scene, StyleSpec, compose_prompt, resume_hash
from gflow_cli.config import get_settings
from gflow_cli.data.store import DataStore
from gflow_cli.errors import BrowserSandboxUnavailableError, ConfigurationError
from gflow_cli.image_batch import BatchPromptItem, refuse_retired_rows
from gflow_cli.movie_manifest import MovieManifest, MovieState, SceneState
from gflow_cli.services import model_catalog as svc
from gflow_cli.services import movie_run
from gflow_cli.worker import daemon
from gflow_cli.worker.queue import QueueRepository
from tests._catalog_costs import LIVE_KEYS
from tests.worker.queue_helpers import claim_and_release_task

#: These dated models stand for one that is still leaving (#2068).
pytestmark = pytest.mark.usefixtures("no_retired_models")

CALLS: list[str] = []
#: Flow after both retirements.
_GONE = LIVE_KEYS
_DATED = dict.fromkeys(("abra", "veo_3_1_fast", "nano_banana_pro"), date(2026, 12, 7))
_STILL_LISTED = (*_GONE, "veo_3_1_fast", "nano_banana_pro")


class _Transport:
    def uses_page_owned_image_recaptcha(self) -> bool:
        return True

    async def _submit(self, **_: Any) -> Any:
        CALLS.append("submit")
        raise ConfigurationError("the double submits nothing")

    generate_video = generate_images = edit_video = _submit


class _Client(FlowApiClient):
    async def __aenter__(self) -> Self:
        CALLS.append("browser")
        self.transport = _Transport()  # type: ignore[assignment]
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def create_project(self, *_: Any, **__: Any) -> Any:
        CALLS.append("project")
        return ProjectInfo("p1", "T")

    async def upload_reference_in_place(self, *_: Any, **__: Any) -> Any:
        CALLS.append("upload")
        return ImageRef(name="m1", display_name="ref")

    upload_reference = upload_reference_in_place

    async def create_entity(self, *_: Any, **__: Any) -> Any:
        CALLS.append("entity")
        return "e1"


@pytest.fixture(autouse=True)
def _recording_client(monkeypatch: pytest.MonkeyPatch) -> None:
    CALLS.clear()
    for module in (cli_image, cli_video, cli_video_edit, image_batch, daemon, movie_run):
        monkeypatch.setattr(module, "FlowApiClient", _Client)


def _profile(*listed: str) -> Path:
    pdir = get_settings().profile_subdir("default")
    pdir.mkdir(parents=True, exist_ok=True)
    families = [ModelFamily(key, key, True, _DATED.get(key)) for key in listed]
    assert svc.record_families(
        pdir, families, observed_at=datetime.now(UTC), listed=frozenset(listed)
    )
    return pdir


@pytest.fixture
def ref(tmp_path: Path) -> Path:
    path = tmp_path / "ref.png"
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    return path


def _t2i(pdir: Path, tmp_path: Path, _ref: Path) -> Awaitable[Any]:
    return cli_image._run_t2i(
        profile_name="default",
        profile_dir=pdir,
        req=GenerateImageRequest(prompt="x", model=ImageModel.GEM_PIX_2),
        count=1,
        out=None,
        output_root=tmp_path,
    )


def _i2i(pdir: Path, tmp_path: Path, ref: Path) -> Awaitable[Any]:
    return cli_image._run_i2i(
        profile_name="default",
        profile_dir=pdir,
        params=I2IParams("x", [ref], ImageAspect.SQUARE, ImageModel.GEM_PIX_2, (), ()),
        count=1,
        out=None,
        output_root=tmp_path,
    )


def _video(pdir: Path, tmp_path: Path, _ref: Path) -> Awaitable[Any]:
    return cli_video._run_t2v(
        profile_name="default",
        profile_dir=pdir,
        prompt="x",
        aspect="16:9",
        model="veo-fast",
        out_dir=tmp_path,
        project_name="A new project",
    )


def _edit(pdir: Path, tmp_path: Path, _ref: Path) -> Awaitable[Any]:
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32)
    return cli_video_edit._edit_and_report(
        EditVideoRequest(prompt="x", source_video=clip, model=VideoModel.OMNI_FLASH),
        profile_name="default",
        profile_dir=pdir,
        out_dir=tmp_path,
        output_file=None,
        as_json=False,
        output_format="table",
        project_id=None,
        project_name=None,
    )


@pytest.mark.parametrize("route", [_t2i, _i2i, _video])
async def test_a_retired_model_is_refused_before_any_side_effect(
    tmp_path: Path, ref: Path, route: Callable[[Path, Path, Path], Awaitable[Any]]
) -> None:
    with pytest.raises(ConfigurationError, match="no longer lists"):
        await route(_profile(*_GONE), tmp_path, ref)
    assert CALLS == []


@pytest.mark.parametrize("route", [_t2i, _i2i, _video, _edit])
async def test_a_model_flow_still_lists_is_warned_about_once_and_submitted(
    tmp_path: Path,
    ref: Path,
    monkeypatch: pytest.MonkeyPatch,
    route: Callable[[Path, Path, Path], Awaitable[Any]],
) -> None:
    log = MagicMock()
    monkeypatch.setattr(catalog, "log", log)
    with contextlib.suppress(ConfigurationError):
        await route(_profile(*_STILL_LISTED, "abra"), tmp_path, ref)
    assert "submit" in CALLS
    assert [call.args for call in log.warning.call_args_list] == [("model.retiring",)]


def test_a_resumed_row_on_a_retired_model_does_not_refuse_the_batch() -> None:
    pdir = _profile(*_GONE)
    rows = tuple(
        BatchPromptItem(index=i, text="a", model=m) for i, m in enumerate(("nano2", "nano-pro"))
    )
    refuse_retired_rows(pdir, rows, {1})
    with pytest.raises(ConfigurationError, match="no longer lists"):
        refuse_retired_rows(pdir, rows, {0})


@pytest.mark.parametrize(
    ("task_type", "payload"),
    [
        ("t2v", {"aspect": "16:9", "model": "veo-quality", "project_name": "New"}),
        ("t2i", {"aspect": "1:1", "count": 1, "model": "nano-pro"}),
        ("i2i", {"aspect": "1:1", "count": 1, "model": "nano-pro", "ref_paths": ["REF"]}),
        ("edit", {"model": "omni-flash", "source_video": "CLIP"}),
    ],
)
async def test_the_worker_refuses_before_any_side_effect(
    tmp_path: Path, ref: Path, task_type: str, payload: dict[str, Any]
) -> None:
    _profile(*_GONE)
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32)
    if "ref_paths" in payload:
        payload = {**payload, "ref_paths": [str(ref)]}
    if "source_video" in payload:
        payload = {**payload, "source_video": str(clip)}
    store = DataStore.open(tmp_path / "q.db")
    store.conn.execute(
        "INSERT INTO profiles(name, first_seen_at) VALUES ('default', '2026-12-22T00:00:00Z')"
    )
    repo = QueueRepository(store)
    repo.enqueue_task("t1", "default", task_type, {"prompt": "x", **payload})
    task = claim_and_release_task(repo, "t1", "worker")
    assert task is not None
    worker = daemon.FlowWorker("default", str(store.path))
    await worker.process_task(task)
    worker.close()
    row = repo.get_task("t1")
    store.close()
    assert row is not None and row.error is not None
    assert (row.status, row.error["exit_code"], row.error["charged"]) == ("failed", 11, "no")
    assert "no longer lists" in row.error["detail"]
    assert CALLS == []


# --- through the command line -------------------------------------------------------------


_TOOL = ["--tool", "creative-director"]
_CLI: dict[str, list[str]] = {
    "run": ["run", "--config", "ROWS"],
    "t2i": ["image", "t2i", "a", "b", "--model", "nano-pro", *_TOOL],
    "batch": ["image", "batch", "MANIFEST", *_TOOL],
    "i2v": ["video", "i2v", "REF", "x", "--model", "veo-fast", *_TOOL],
    "i2v-json": ["video", "i2v", "REF", "x", "--model", "veo-fast", "--json", *_TOOL],
    "r2v": ["video", "r2v", "x", "--ref", "REF", "--model", "veo-fast", *_TOOL],
    "edit": ["video", "edit", "CLIP", "x", "--model", "omni-flash", *_TOOL],
    "edit-json": ["video", "edit", "CLIP", "x", "--model", "omni-flash", "--json"] + _TOOL,
}


@pytest.mark.parametrize("name", _CLI)
def test_the_command_refuses_with_exit_11_before_a_prompt_tool_runs(
    tmp_path: Path, ref: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    _profile(*_GONE)
    rows, clip = tmp_path / "rows.json", tmp_path / "clip.mp4"
    prompts = [{"text": "a", "model": "nano-pro"}]
    rows.write_text(json.dumps({"prompts": prompts}), "utf-8")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(prompts), "utf-8")
    clip.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32)

    def tool(_spec: Any, prompt: str, *_: Any, **__: Any) -> Any:
        CALLS.append("llm")
        return MagicMock(was_expanded=True, expanded=prompt)

    monkeypatch.setattr(_cli_helpers, "apply_tool", tool)
    paths = {"ROWS": str(rows), "MANIFEST": str(manifest), "REF": str(ref), "CLIP": str(clip)}
    argv = [paths.get(arg, arg) for arg in _CLI[name]]
    result = CliRunner().invoke(main, [*argv, "--profile", "default"])
    assert (result.exit_code, CALLS) == (11, []), result.output
    if name.endswith("json"):
        error = json.loads(result.stdout)["error"]
        assert error["charged"] == "no", error
    assert "no longer lists" in " ".join(result.output.split())


# --- video chain --------------------------------------------------------------------------


async def _chain(pdir: Path, tmp_path: Path, second: str) -> None:
    manifest = tmp_path / "chain.jsonl"
    manifest.write_text(f'{{"prompt": "a"}}\n{{"prompt": "b", "model": "{second}"}}\n', "utf-8")
    await cli_video._run_chain(
        profile_name="default",
        profile_dir=pdir,
        manifest=str(manifest),
        model="veo-lite",
        aspect="9:16",
        out_dir=tmp_path / "out",
        max_links=None,
        resume_from=None,
        jitter=0.0,
        seed_offset=0,
        yes=True,
        dry_run=False,
        as_json=True,
    )


async def test_a_later_link_on_a_retired_model_refuses_the_chain(tmp_path: Path) -> None:
    pytest.importorskip("av")
    with pytest.raises(ConfigurationError, match="no longer lists"):
        await _chain(_profile(*_GONE), tmp_path, "veo-fast")
    assert CALLS == []


# --- movie run ----------------------------------------------------------------------------


def _movie(*scenes: Scene, character: str | None = None) -> MovieManifest:
    characters = (
        {
            "Ana": Character(
                name="Ana", appearance="d", identity="entity", face_prompt="f", model=character
            )
        }
        if character
        else {}
    )
    return MovieManifest(
        title="T", project="p", style=StyleSpec(), characters=characters, scenes=scenes
    )


async def _run_movie(
    pdir: Path, tmp_path: Path, manifest: MovieManifest, state: MovieState | None = None
) -> Any:
    return await movie_run.run_movie(
        manifest=manifest,
        state=state or MovieState(title="T", project="p"),
        state_path=tmp_path / "m-state.json",
        profile_name="default",
        profile_dir=pdir,
        out_dir=tmp_path / "out",
        continue_on_error=True,
    )


_LITE = Scene(id="s1", action="a", model="veo-lite")
_FAST = Scene(id="s2", action="b", model="veo-fast")


@pytest.mark.parametrize(
    "manifest",
    [
        _movie(_LITE, _FAST),
        _movie(_LITE, _FAST, character="nano2"),
        _movie(_LITE, character="nano-pro"),
    ],
    ids=["later-scene", "later-scene-with-character", "character"],
)
async def test_a_movie_with_a_retired_model_ahead_creates_nothing(
    tmp_path: Path, manifest: MovieManifest
) -> None:
    with pytest.raises(ConfigurationError, match="no longer lists"):
        await _run_movie(_profile(*_GONE), tmp_path, manifest)
    assert CALLS == []


async def test_a_settled_scene_on_a_retired_model_does_not_refuse_the_movie(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    manifest = _movie(_FAST, _LITE)
    prompt = compose_prompt(manifest.style, _FAST, {})
    clip = tmp_path / "s2.mp4"
    clip.write_bytes(b"clip")
    state = MovieState(title="T", project="p")
    state.scenes["s2"] = SceneState(
        media_id="m2",
        flow_operation_id=None,
        local_path=str(clip),
        status="completed",
        prompt=prompt,
        consistency_method="text",
        style_hash=resume_hash(prompt),
    )
    result = await _run_movie(_profile(*_GONE), tmp_path, manifest, state)
    assert result.partial
    assert CALLS.count("submit") == 1  # s1 reached Flow


async def test_a_character_whose_images_exist_does_not_refuse_the_movie(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its face was generated by a run that stopped before the entity was named."""
    recorder = MagicMock()
    recorder.repository.find_incomplete_character.return_value = {"workflow_ids": ["w1"]}
    monkeypatch.setattr(movie_run.OperationRecorder, "open", lambda *_a: recorder)
    created = AsyncMock(side_effect=ConfigurationError("reached the character"))
    monkeypatch.setattr(movie_run, "character_create", created)
    with pytest.raises(ConfigurationError, match="reached the character"):
        await _run_movie(_profile(*_GONE), tmp_path, _movie(_LITE, character="nano-pro"))


async def test_a_catalog_refreshed_during_the_run_does_not_refuse_a_later_scene(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scene 1 may be billed by then: the run was admitted once, at its start."""
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    pdir = _profile(*_STILL_LISTED)

    async def submit(_self: _Transport, **_: Any) -> Any:
        CALLS.append("submit")
        _profile(*_GONE)
        raise ConfigurationError("the double submits nothing")

    monkeypatch.setattr(_Transport, "generate_video", submit)
    with pytest.raises(ConfigurationError, match="the double submits nothing"):
        await _run_movie(pdir, tmp_path, _movie(_LITE, _FAST))
    assert CALLS.count("submit") == 2


async def test_a_refused_movie_still_fetches_the_clip_flow_already_billed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = _movie(_LITE, _FAST)
    prompt = compose_prompt(manifest.style, _LITE, {})
    state = MovieState(title="T", project="p")
    state.scenes["s1"] = SceneState(
        media_id="m1",
        flow_operation_id=None,
        local_path=None,
        status="completed",
        prompt=prompt,
        consistency_method="text",
        style_hash=resume_hash(prompt),
    )
    fetch = AsyncMock()
    monkeypatch.setattr(movie_run, "_fetch_billed_clip", fetch)
    with pytest.raises(ConfigurationError, match="no longer lists"):
        await _run_movie(_profile(*_GONE), tmp_path, manifest, state)
    assert [call.args[1].id for call in fetch.await_args_list] == ["s1"]
    assert CALLS == ["browser"]


async def test_a_recovery_that_cannot_start_does_not_hide_the_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def no_browser(_self: _Client) -> Any:
        raise BrowserSandboxUnavailableError(detail="no display")

    monkeypatch.setattr(_Client, "__aenter__", no_browser)
    monkeypatch.setattr(movie_run, "_billed_clips_to_fetch", lambda _c: [_LITE])
    with pytest.raises(ConfigurationError, match="no longer lists"):
        await _run_movie(_profile(*_GONE), tmp_path, _movie(_FAST))
