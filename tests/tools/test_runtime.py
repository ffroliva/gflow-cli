from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from gflow_cli.config import reset_settings
from gflow_cli.tools import runtime
from gflow_cli.tools.expander import ExpansionResult, PromptExpander
from gflow_cli.tools.registry import get_tool, reset_registry
from gflow_cli.tools.runtime import (
    _apply_multimodal_reverse_engineering,
    _collect_frames,
    _get_clean_name,
    apply_tool,
    build_instruction,
)


def setup_function() -> None:
    reset_registry()


def test_build_instruction_appends_domain() -> None:
    cfg = get_tool("creative-director").config
    instr = build_instruction(cfg, "cinema")
    assert "cinema" in instr.lower() or "ARRI" in instr  # domain vocab injected
    base = build_instruction(cfg, None)
    assert len(instr) > len(base)


@pytest.mark.parametrize("panels", [1, 6, 20])
def test_build_instruction_requests_exact_panel_count(panels: int) -> None:
    instruction = build_instruction(get_tool("storyboard").config, None, panels=panels)
    assert instruction.endswith(f"Produce exactly {panels} panels.\n\nUser prompt: ")


def test_storyboard_without_panels_keeps_template_default() -> None:
    config = get_tool("storyboard").config
    assert "default is 4" in config.system_template
    assert build_instruction(config, None, panels=None) == config.system_template.rstrip() + (
        "\n\nUser prompt: "
    )


@pytest.mark.parametrize("panels", [0, -1, 21, True, False, "abc", "4.5", 4.5])
def test_build_instruction_rejects_invalid_panels(panels: object) -> None:
    with pytest.raises(ValueError, match=r"panels.*1.*20"):
        build_instruction(get_tool("storyboard").config, None, panels=panels)


def test_apply_tool_sends_panel_count_in_model_message(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GFLOW_CLI_LLM_API_KEY", "test-key")
    reset_settings()
    reply = {"choices": [{"message": {"content": "A chase in six shots."}}]}
    with patch("gflow_cli.tools.expander._default_transport", return_value=reply) as transport:
        result = apply_tool(get_tool("storyboard"), "chase", {"panels": "6"}, category="video")

    assert result.was_expanded
    system, user = transport.call_args.args[1]["messages"]
    assert system["role"] == "system"
    assert "Produce exactly 6 panels." in system["content"]
    assert user == {"role": "user", "content": "chase"}


def test_apply_tool_unwraps_secret_llm_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """The default-expander path must hand PromptExpander the RAW key string,
    not the SecretStr wrapper (issue #474) — otherwise the gateway would get
    'Authorization: Bearer **********'."""
    monkeypatch.setenv("GFLOW_CLI_LLM_API_KEY", "sk-raw-unwrapped")
    monkeypatch.setenv("GFLOW_CLI_LLM_TIMEOUT", "45")
    monkeypatch.setenv("GFLOW_CLI_LLM_MAX_TOTAL_SECONDS", "120")
    reset_settings()
    captured: dict[str, object] = {}

    def fake_expander(api_key: object, **kwargs: object) -> MagicMock:
        captured["api_key"] = api_key
        captured.update(kwargs)
        mock = MagicMock()
        mock.expand.return_value = ExpansionResult(
            original="cat", expanded="cat", was_expanded=False
        )
        return mock

    with patch("gflow_cli.tools.runtime.PromptExpander", side_effect=fake_expander):
        apply_tool(get_tool("creative-director"), "cat", {})

    assert captured["api_key"] == "sk-raw-unwrapped"
    assert captured["timeout"] == 45.0
    assert captured["max_total_seconds"] == 120.0


def test_tool_timeout_overrides_global_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GFLOW_CLI_LLM_TIMEOUT", "45")
    reset_settings()
    spec = get_tool("creative-director").model_copy(
        update={"config": get_tool("creative-director").config.model_copy(update={"timeout": 90})}
    )
    captured: dict[str, object] = {}

    def fake_expander(_api_key: object, **kwargs: object) -> MagicMock:
        captured.update(kwargs)
        mock = MagicMock()
        mock.expand.return_value = ExpansionResult("cat", "cat", False)
        return mock

    with patch("gflow_cli.tools.runtime.PromptExpander", side_effect=fake_expander):
        apply_tool(spec, "cat", {})

    assert captured["timeout"] == 90


def test_apply_tool_strips_banned_from_output() -> None:
    spec = get_tool("creative-director")

    def transport(url, payload, timeout):  # noqa: ANN001
        return {"choices": [{"message": {"content": "a hyperrealistic 8k cat scene"}}]}

    instruction = build_instruction(spec.config, None)
    expander = PromptExpander("key", transport=transport, system_instruction=instruction)
    result = apply_tool(spec, "cat", {}, expander=expander)
    assert isinstance(result, ExpansionResult)
    assert result.was_expanded
    assert "hyperrealistic" not in result.expanded.lower()
    assert "8k" not in result.expanded.lower()


def test_apply_tool_uses_per_tool_banned_keywords() -> None:
    """apply_tool must strip from spec.config.banned_keywords, not the global list.

    A spec that only bans "photorealism" must strip "photorealism" but leave
    "8k" intact (8k is in the global BANNED_KEYWORDS but not in this spec).
    """
    from gflow_cli.tools.spec import ToolConfig, ToolSpec

    spec = ToolSpec(
        name="test-tool",
        title="Test Tool",
        description="d",
        category="both",
        version="1",
        config=ToolConfig(
            system_template="expand: ",
            banned_keywords=("photorealism",),
        ),
    )

    def transport(url, payload, timeout):  # noqa: ANN001
        return {"choices": [{"message": {"content": "a photorealism 8k landscape"}}]}

    expander = PromptExpander("key", transport=transport, system_instruction="expand: ")
    result = apply_tool(spec, "landscape", {}, expander=expander)
    assert result.was_expanded
    # "photorealism" is in spec.config.banned_keywords → must be stripped
    assert "photorealism" not in result.expanded.lower()
    # "8k" is NOT in spec.config.banned_keywords → must survive
    assert "8k" in result.expanded.lower()


# ---------------------------------------------------------------------------
# _collect_frames
# ---------------------------------------------------------------------------


def test_collect_frames_returns_empty_when_watch_py_missing() -> None:
    with patch("gflow_cli.tools.runtime.DEFAULT_CLAUDE_VIDEO_DIR", "/nonexistent/dir"):
        frames = _collect_frames("http://example.com/video.mp4")
    assert frames == []


def test_collect_frames_returns_empty_on_subprocess_failure(tmp_path: object) -> None:
    from pathlib import Path

    fake_dir = Path(str(tmp_path)) / "claude-video"
    scripts = fake_dir / "scripts"
    scripts.mkdir(parents=True)
    watch_py = scripts / "watch.py"
    watch_py.write_text("import sys; sys.exit(1)")

    with patch("gflow_cli.tools.runtime.DEFAULT_CLAUDE_VIDEO_DIR", str(fake_dir)):
        frames = _collect_frames("http://example.com/video.mp4")

    assert frames == []


def test_collect_frames_selects_up_to_five_frames(tmp_path: object) -> None:
    from pathlib import Path

    fake_dir = Path(str(tmp_path)) / "claude-video"
    scripts = fake_dir / "scripts"
    scripts.mkdir(parents=True)
    watch_py = scripts / "watch.py"

    # watch.py that creates 10 fake frames under out_dir/frames/
    watch_py.write_text(
        "import sys, pathlib, os\n"
        "out_dir = pathlib.Path(sys.argv[sys.argv.index('--out-dir') + 1])\n"
        "frames_dir = out_dir / 'frames'\n"
        "frames_dir.mkdir(parents=True, exist_ok=True)\n"
        "for i in range(10):\n"
        "    (frames_dir / f'frame_{i:02d}.jpg').write_bytes(b'JPEG')\n"
    )

    with patch("gflow_cli.tools.runtime.DEFAULT_CLAUDE_VIDEO_DIR", str(fake_dir)):
        frames = _collect_frames("http://example.com/video.mp4")

    assert len(frames) == 5


# ---------------------------------------------------------------------------
# _apply_multimodal_reverse_engineering
# ---------------------------------------------------------------------------


def _make_spec(banned: tuple[str, ...] = ()) -> object:
    from gflow_cli.tools.spec import ToolConfig, ToolSpec

    return ToolSpec(
        name="reverse-engineer",
        title="Reverse Engineer",
        description="d",
        category="both",
        version="1",
        config=ToolConfig(system_template="analyse: ", banned_keywords=banned),
    )


def test_apply_multimodal_image_path_success(tmp_path: object) -> None:
    from pathlib import Path

    img = Path(str(tmp_path)) / "ref.jpg"
    img.write_bytes(b"JPEG")

    def transport(url, payload, timeout):  # noqa: ANN001
        return {"choices": [{"message": {"content": "cinematic wide shot"}}]}

    spec = _make_spec()
    expander = PromptExpander("key", transport=transport)
    result = _apply_multimodal_reverse_engineering(spec, str(img), expander)  # type: ignore[arg-type]

    assert result is not None
    assert result.was_expanded is True
    assert "cinematic" in result.expanded


def test_apply_multimodal_reports_the_failure_when_expansion_fails(tmp_path: object) -> None:
    from pathlib import Path

    img = Path(str(tmp_path)) / "ref.jpg"
    img.write_bytes(b"JPEG")

    # Transport raises → expand_multimodal returns was_expanded=False
    def transport(url, payload, timeout):  # noqa: ANN001
        raise OSError("network down")

    spec = _make_spec()
    expander = PromptExpander("key", transport=transport, sleep=lambda _: None)
    result = _apply_multimodal_reverse_engineering(spec, str(img), expander)  # type: ignore[arg-type]

    assert result is not None
    assert result.was_expanded is False
    assert result.failure_reason == "prompt-tool LLM request failed"


def test_apply_multimodal_returns_none_when_no_frames() -> None:
    """For a URL with no watch.py available, _collect_frames returns [] → None."""
    spec = _make_spec()
    expander = PromptExpander("key", transport=MagicMock())

    with patch("gflow_cli.tools.runtime.DEFAULT_CLAUDE_VIDEO_DIR", "/nonexistent"):
        result = _apply_multimodal_reverse_engineering(
            spec,  # type: ignore[arg-type]
            "http://example.com/video.mp4",
            expander,
        )

    assert result is None


def test_apply_multimodal_strips_banned_keywords(tmp_path: object) -> None:
    from pathlib import Path

    img = Path(str(tmp_path)) / "ref.jpg"
    img.write_bytes(b"JPEG")

    def transport(url, payload, timeout):  # noqa: ANN001
        return {"choices": [{"message": {"content": "hyperrealistic cinematic shot"}}]}

    spec = _make_spec(banned=("hyperrealistic",))
    expander = PromptExpander("key", transport=transport)
    result = _apply_multimodal_reverse_engineering(spec, str(img), expander)  # type: ignore[arg-type]

    assert result is not None
    assert "hyperrealistic" not in result.expanded


def test_apply_multimodal_exception_returns_none(tmp_path: object) -> None:
    """An unexpected exception inside _apply_multimodal must return None, not raise."""
    spec = _make_spec()
    expander = MagicMock()
    expander.expand_multimodal.side_effect = RuntimeError("unexpected!")

    from pathlib import Path

    img = Path(str(tmp_path)) / "ref.jpg"
    img.write_bytes(b"JPEG")

    result = _apply_multimodal_reverse_engineering(spec, str(img), expander)  # type: ignore[arg-type]

    assert result is None


def test_reverse_engineer_frame_failure_says_frame_extraction_failed() -> None:
    expander = PromptExpander("key", transport=MagicMock())

    with patch("gflow_cli.tools.runtime.DEFAULT_CLAUDE_VIDEO_DIR", "/nonexistent"):
        result = apply_tool(
            get_tool("reverse-engineer"), "http://example.com/video.mp4", {}, expander=expander
        )

    assert result.was_expanded is False
    assert "frame extraction failed" in (result.failure_reason or "")
    assert result.not_configured is False


def test_reverse_engineer_unconfigured_llm_is_reported_before_frame_extraction() -> None:
    with patch("gflow_cli.tools.runtime.DEFAULT_CLAUDE_VIDEO_DIR", "/nonexistent"):
        result = apply_tool(
            get_tool("reverse-engineer"),
            "http://example.com/video.mp4",
            {},
            expander=PromptExpander(None),
        )

    assert result.not_configured is True


def test_reverse_engineer_image_reports_an_unconfigured_llm(tmp_path: object) -> None:
    from pathlib import Path

    img = Path(str(tmp_path)) / "shot.png"
    img.write_bytes(b"PNG")

    result = apply_tool(get_tool("reverse-engineer"), str(img), {}, expander=PromptExpander(None))

    assert result.was_expanded is False
    assert result.not_configured is True


def test_apply_tool_does_not_return_truncated_reply() -> None:
    def transport(url, payload, timeout):  # noqa: ANN001
        return {
            "choices": [
                {"message": {"content": "Panel 1: half a sentence"}, "finish_reason": "length"}
            ]
        }

    expander = PromptExpander("key", transport=transport)
    result = apply_tool(get_tool("storyboard"), "chase premise", {"panels": "6"}, expander=expander)

    assert result.was_expanded is False
    assert result.was_truncated is True
    assert result.expanded == "chase premise"


def test_get_clean_name_rejects_traversal() -> None:
    assert _get_clean_name("https://example.com/reel/..").endswith("-video")
    assert _get_clean_name("https://example.com/..").endswith("-video")
    assert _get_clean_name("..").endswith("-video")
    reel = "https://example.com/reel/Dag0kcwMrX0/"
    assert _get_clean_name(reel).endswith("-Dag0kcwMrX0")
    assert _get_clean_name(reel) == _get_clean_name(reel)


def test_collect_frames_uses_end_of_options_separator(tmp_path: Path) -> None:
    fake_dir = tmp_path / "claude-video"
    scripts = fake_dir / "scripts"
    scripts.mkdir(parents=True)
    watch_py = scripts / "watch.py"
    watch_py.write_text("import sys\n")

    captured: list[str] = []

    def fake_run(cmd, **kwargs):  # noqa: ANN001
        captured.extend(cmd)
        return MagicMock(returncode=1, stderr="")

    with (
        patch("gflow_cli.tools.runtime.DEFAULT_CLAUDE_VIDEO_DIR", str(fake_dir)),
        patch("gflow_cli.tools.runtime.subprocess.run", side_effect=fake_run),
    ):
        _collect_frames("-flag.mp4")

    assert captured[-2:] == ["--", "-flag.mp4"]


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("https://www.youtube.com/watch?v=aaa", "https://www.youtube.com/watch?v=bbb"),
        ("クリップ.mp4", "映画.mp4"),
        ("one/clip.mp4", "two/clip.mp4"),
        ("a b.mp4", "a!b.mp4"),
        ("dir158708/clip!.mp4", "dir171093/clip .mp4"),  # share the first 8 hash digits
    ],
)
def test_two_videos_never_share_a_directory(first: str, second: str) -> None:
    """The watcher keeps a download it finds there, so the second would be read as the first."""
    assert _get_clean_name(first) != _get_clean_name(second)


def test_the_directory_name_fits_a_255_byte_limit() -> None:
    assert len(_get_clean_name("\U00020000" * 60 + ".mp4").encode()) <= 255


@pytest.mark.parametrize("prompt", ["nul", ".NUL.part.mp4", "x" * 300 + ".mp4", "clip\udcff.mp4"])
def test_the_directory_can_be_created(prompt: str, tmp_path: Path) -> None:
    (tmp_path / _get_clean_name(prompt) / "frames").mkdir(parents=True)


def test_a_prompt_that_only_looks_like_an_address_is_text() -> None:
    assert not runtime._is_url("http://[draft")  # pyright: ignore[reportPrivateUsage]
    assert not runtime.names_media_file("http://[draft")


def test_a_queued_job_opens_only_the_prompt_file_it_was_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A prompt that becomes a path only in the worker opens nothing."""
    opened: list[str] = []
    monkeypatch.setattr(
        runtime,
        "_apply_multimodal_reverse_engineering",
        lambda _spec, prompt, _expander: opened.append(prompt),
    )
    image = tmp_path / "in.png"
    image.write_bytes(b"x")
    expander = PromptExpander("key", transport=lambda *_: {})
    for allowed in ({}, {"other.png": str(image)}, {str(image): str(image)}, None):
        token = runtime.prompt_files.set(allowed)
        try:
            runtime.apply_tool(_make_spec(), str(image), {}, expander=expander)  # type: ignore[arg-type]
        finally:
            runtime.prompt_files.reset(token)
    assert opened == [str(image)] * 2
