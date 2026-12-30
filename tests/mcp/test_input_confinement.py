"""Which local files an MCP caller may name: confined over HTTP, opt-in over stdio."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from gflow_cli.config import Settings, get_settings, reset_settings
from gflow_cli.mcp import generation_params, image_tools, openai_api, tools, video_captions_tools
from gflow_cli.mcp.server import build_app, server
from gflow_cli.mcp.video_assembly import gflow_video_assemble
from tests.mcp.openai_fakes import PNG

SETTING = "GFLOW_CLI_MCP_INPUT_DIRS"
PROJECT = "11111111-2222-3333-4444-555555555555"
MEDIA_ID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"

Args = Callable[[str], dict[str, Any]]

#: Every tool parameter that names a local file to read, with a call that reaches its check.
LOCAL_INPUTS: dict[str, Args] = {
    "gflow_generate_video.initial_frame": lambda p: {
        "prompt": "x",
        "mode": "i2v",
        "initial_frame": p,
    },
    "gflow_generate_video.end_frame": lambda p: {
        "prompt": "x",
        "mode": "i2v",
        "initial_frame": MEDIA_ID,
        "end_frame": p,
    },
    "gflow_generate_video.reference_images": lambda p: {
        "prompt": "x",
        "mode": "r2v",
        "reference_images": [p],
    },
    "gflow_generate_image.reference_images": lambda p: {"prompt": "x", "reference_images": [p]},
    "gflow_decompose_image_layers.source": lambda p: {"source": p},
    "gflow_generate_svg_layers.image": lambda p: {"prompt": "x", "image": p},
    "gflow_generate_svg_layers.reference_images": lambda p: {
        "prompt": "x",
        "reference_images": [p],
    },
    "gflow_character_create.image": lambda p: {"project": PROJECT, "name": "n", "image": p},
    "gflow_character_create.body_image": lambda p: {
        "project": PROJECT,
        "name": "n",
        "image": str(Path(os.environ["GFLOW_CLI_OUTPUT_DIR"]) / "in.png"),
        "body_image": p,
    },
    "gflow_instructions_add.refs": lambda p: {
        "project": PROJECT,
        "title": "t",
        "text": "x",
        "refs": [p],
    },
    "gflow_instructions_apply.cards": lambda p: {
        "project": PROJECT,
        "cards": [{"title": "t", "text": "x", "ref": [p]}],
    },
    "gflow_video_assemble.clips": lambda p: {"clips": [p, p], "out_file": "o.mp4"},
    "gflow_video_assemble.music": lambda p: {
        "clips": [MEDIA_ID],
        "out_file": "o.mp4",
        "music": p,
    },
    "gflow_video_assemble.voiceover": lambda p: {
        "clips": [MEDIA_ID],
        "out_file": "o.mp4",
        "voiceover": p,
    },
    "gflow_svg_to_pptx.svgs": lambda p: {"svgs": [p], "out_file": "o.pptx"},
    "gflow_video_transcribe.file": lambda p: {"file": p},
    "gflow_video_captions.file": lambda p: {"file": p},
    "gflow_video_captions.srt": lambda p: {"file": MEDIA_ID, "srt": p},
    "gflow_video_seam.clip_a": lambda p: {
        "clip_a": p,
        "clip_b": str(get_settings().output_dir / "in.png"),
        "overlap": 1.0,
    },
    "gflow_video_seam.clip_b": lambda p: {
        "clip_a": str(get_settings().output_dir / "in.png"),
        "clip_b": p,
        "overlap": 1.0,
    },
    "gflow_extend_video.source": lambda p: {"source": p, "prompt": "x"},
    "gflow_extend_video.reference_images": lambda p: {
        "source": MEDIA_ID,
        "prompt": "x",
        "project": PROJECT,
        "reference_images": [p],
    },
    "gflow_edit_video.source": lambda p: {"source": p, "prompt": "x"},
    "gflow_edit_video.reference_images": lambda p: {
        "source": MEDIA_ID,
        "prompt": "x",
        "project": PROJECT,
        "reference_images": [p],
    },
    # Always inside the output directory, on every transport: their results land beside them.
    "gflow_generate_audio.plan": lambda p: {"plan": p, "dry_run": True},
    "gflow_movie_run.manifest_path": lambda p: {"manifest_path": p, "max_credits": 0},
    "gflow_upload_image.path": lambda p: {"path": p},
}

#: Text parameters that name no local file to read. ``out_file`` and ``out_dir`` are written.
NOT_A_LOCAL_INPUT = frozenset(
    """aspect body_prompt browser_visibility card_id collection entity_id face_prompt
    idempotency_key incident_id instructions language locale manifest_toml media_id
    media_ids mode model name new_name out_dir out_file parent personality pitch position
    profile project project_id project_name prompt provider rate reference_entities
    reference_entity_names resolution run_id scale task_id text thinking_level title tools
    ui_mode voice""".split()
)


@pytest.fixture
def dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    made = {name: tmp_path / name for name in ("out", "listed", "outside")}
    for folder in made.values():
        folder.mkdir()
        (folder / "in.png").write_bytes(PNG)
    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(made["out"]))
    monkeypatch.delenv(SETTING, raising=False)
    monkeypatch.delenv("GFLOW_MCP_NO_SPEND", raising=False)
    monkeypatch.setattr(tools, "_resolve_and_validate_profile", lambda profile: "p")
    reset_settings()
    return made


@pytest.fixture
def http(dirs: dict[str, Path]) -> None:
    build_app(transport="http")


def _list(monkeypatch: pytest.MonkeyPatch, *folders: Path) -> None:
    monkeypatch.setenv(SETTING, os.pathsep.join(map(str, folders)) + os.pathsep)
    reset_settings()


def _image(path: Path | str) -> tuple[str | None, dict[str, Any] | None]:
    return tools._resolve_image_path(str(path), title="Invalid", label="Image")


def _refused(path: Path | str) -> bool:
    opened, error = _image(path)
    return opened is None and error is not None and SETTING in error["error"]["detail"]


async def _call(key: str, path: str) -> dict[str, Any]:
    result: Any = await server.call_tool(key.split(".")[0], LOCAL_INPUTS[key](path))
    return result.structured_content


async def test_every_text_parameter_is_classified() -> None:
    """A new parameter must be listed as a local input (and so tested below) or as not one."""
    found = {
        f"{tool.name}.{param}"
        for tool in await server.list_tools()
        for param, schema in tool.input_schema["properties"].items()
        if ("string" in str(schema) or "object" in str(schema)) and param not in NOT_A_LOCAL_INPUT
    }
    assert found == set(LOCAL_INPUTS)


@pytest.mark.usefixtures("http")
@pytest.mark.parametrize("key", LOCAL_INPUTS)
async def test_http_refuses_an_outside_file_without_saying_it_exists(
    key: str, dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _reached(**_: Any) -> dict[str, Any]:
        raise AssertionError("the call went past its input check")

    monkeypatch.setattr(tools, "_run_generation_task", _reached)
    monkeypatch.setattr(tools, "_run_instructions_op", _reached)
    target = dirs["outside"] / "in.png"
    existing = await _call(key, str(target))
    target.unlink()
    missing = await _call(key, str(target))
    assert existing == missing
    assert existing["error"]["status"] == 400
    assert "output directory" in existing["error"]["detail"]


@pytest.mark.parametrize("transport", ["http", "sse"])
def test_both_http_transports_confine(transport: Any, dirs: dict[str, Path]) -> None:
    build_app(transport=transport)
    assert _refused(dirs["outside"] / "in.png")
    assert _refused(f"{dirs['out']}/../outside/in.png")


@pytest.mark.usefixtures("http")
def test_http_refuses_a_symlink_leading_out(dirs: dict[str, Path]) -> None:
    link = dirs["out"] / "link.png"
    try:
        link.symlink_to(dirs["outside"] / "in.png")
    except OSError:
        pytest.skip("symlinks are unavailable")
    assert _refused(link)


@pytest.mark.usefixtures("http")
def test_http_accepts_the_output_dir_and_a_listed_dir(
    dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _image(dirs["out"] / "in.png")[1] is None
    assert _refused(dirs["listed"] / "in.png")
    _list(monkeypatch, dirs["listed"])
    assert _image(dirs["listed"] / "in.png")[1] is None
    assert _refused(dirs["outside"] / "in.png")


def test_stdio_is_confined_only_when_the_setting_is_set(
    dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    outside = dirs["outside"] / "in.png"
    assert _image(outside) == (str(outside.resolve()), None)
    _list(monkeypatch, dirs["listed"])
    assert _refused(outside)
    assert _image(dirs["listed"] / "in.png")[1] is None


@pytest.mark.usefixtures("http")
async def test_a_bare_instruction_ref_is_a_name_and_never_a_file_in_the_working_directory(
    dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.cli_instructions import classify_refs
    from gflow_cli.mcp.out_file import checked_refs

    monkeypatch.chdir(dirs["outside"])
    refs = ("in.png", MEDIA_ID)
    checked, refusal = checked_refs(refs)
    assert refusal is None
    client: Any = None  # an upload would fail on it
    assert await classify_refs(client, PROJECT, refs, checked) == ([MEDIA_ID], ["in.png"])


@pytest.mark.usefixtures("http")
async def test_the_checked_path_is_the_one_opened(
    dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """``..`` and links are resolved once, by the check."""
    opened: list[str] = []

    def _transcribe(file: str, **_: Any) -> Any:
        opened.append(file)
        raise ValueError("stop")

    monkeypatch.setattr(video_captions_tools, "transcribe_video", _transcribe)
    await _call("gflow_video_transcribe.file", f"{dirs['out']}/../out/in.png")
    assert opened == [str((dirs["out"] / "in.png").resolve())]


@pytest.mark.usefixtures("http")
async def test_an_openai_edit_reads_the_files_the_server_wrote(
    dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    seen: list[str | None] = []

    async def _tool(*, reference_images: list[str], **_: Any) -> dict[str, Any]:
        seen.extend(_image(ref)[0] for ref in reference_images)
        return {"status": "completed", "files": [str(dirs["out"] / "in.png")]}

    monkeypatch.setattr(image_tools, "gflow_generate_image", _tool)
    app = build_app(transport="http", token="t")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
    ) as client:
        reply = await client.post(
            openai_api.EDITS_PATH,
            headers={"Authorization": "Bearer t"},
            data={"prompt": "x"},
            files={"image": ("a.png", PNG, "image/png")},
        )
    assert reply.status_code == 200
    assert len(seen) == 1
    assert seen[0] is not None


async def test_a_clip_id_never_opens_a_file_of_that_name_in_the_working_directory(
    dirs: dict[str, Path], http: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    clip = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    outside = dirs["outside"]
    (outside / clip).write_bytes(b"private")
    monkeypatch.chdir(outside)
    reply = await gflow_video_assemble(clips=[clip, clip], out_file="o.mp4")
    # Looked up in the catalog, which has no such clip; never opened as a file.
    assert "No local media record" in reply["error"]["detail"]


def test_a_relative_listed_dir_is_refused_and_blank_entries_are_not_the_working_directory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(SETTING, "refs")
    with pytest.raises(ValidationError, match="absolute"):
        Settings(_env_file=None)
    monkeypatch.setenv(SETTING, f" {os.pathsep} ")
    assert Settings(_env_file=None).mcp_input_roots() == ()


#: Each tool that takes prompt tools, with the arguments that reach its file check.
PROMPT_TOOLS: dict[str, dict[str, Any]] = {
    "gflow_generate_image": {},
    "gflow_generate_video": {"mode": "t2v"},
    "gflow_edit_video": {"source": MEDIA_ID, "project": PROJECT},
}


async def _reverse_engineer(tool: str, prompt: str) -> dict[str, Any]:
    arguments = {**PROMPT_TOOLS[tool], "prompt": prompt, "tools": [{"name": "reverse-engineer"}]}
    result: Any = await server.call_tool(tool, arguments)
    return result.structured_content


@pytest.mark.usefixtures("http")
@pytest.mark.parametrize("tool", PROMPT_TOOLS)
async def test_http_refuses_a_prompt_that_names_an_outside_file(
    tool: str, dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reverse-engineer tool reads the file its prompt names."""

    async def _reached(**_: Any) -> dict[str, Any]:
        raise AssertionError("the call went past its input check")

    monkeypatch.setattr(tools, "_run_generation_task", _reached)
    target = dirs["outside"] / "in.png"
    existing = await _reverse_engineer(tool, str(target))
    target.unlink()
    assert existing == await _reverse_engineer(tool, str(target))
    assert existing["error"]["status"] == 400
    assert SETTING in existing["error"]["detail"]


@pytest.mark.usefixtures("http")
@pytest.mark.parametrize("tool", PROMPT_TOOLS)
async def test_the_queued_job_names_the_one_prompt_file_it_may_open(
    tool: str, dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    queued: list[dict[str, Any]] = []

    async def _run(**kwargs: Any) -> dict[str, Any]:
        queued.append(kwargs["payload"])
        return {}

    monkeypatch.setattr(tools, "_run_generation_task", _run)
    inside = str((dirs["out"] / "in.png").resolve())
    for prompt in (inside, "a cat", "https://example.com/in.png"):
        await _reverse_engineer(tool, prompt)
    assert [p.get("prompt_files") or {} for p in queued] == [{inside: inside}, {}, {}]


@pytest.mark.usefixtures("http")
async def test_http_refuses_a_prompt_link_to_a_file_without_an_extension(
    dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        generation_params, "checked_input", lambda _value: (str(dirs["out"] / "blob"), None)
    )
    result = await _reverse_engineer("gflow_generate_image", str(dirs["out"] / "in.png"))
    assert result["error"]["status"] == 400
    assert "extension" in result["error"]["detail"]


async def test_stdio_still_reads_any_prompt_file(
    dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    queued: list[dict[str, Any]] = []

    async def _run(**kwargs: Any) -> dict[str, Any]:
        queued.append(kwargs["payload"])
        return {}

    monkeypatch.setattr(tools, "_run_generation_task", _run)
    outside = str(dirs["outside"] / "in.png")
    await _reverse_engineer("gflow_generate_image", outside)
    assert queued[0]["prompt_files"] == {outside: outside}
