"""Apply a resolved tool to a prompt (build instruction → expand → de-ban)."""

from __future__ import annotations

import hashlib
import re
import subprocess
import sys
from collections.abc import Mapping
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlparse

import structlog

from gflow_cli.config import get_settings
from gflow_cli.tools.banned import strip_banned_keywords
from gflow_cli.tools.expander import (
    FRAME_FAILURE,
    ExpansionResult,
    PromptExpander,
    resolve_model,
)

if TYPE_CHECKING:
    from gflow_cli.tools.spec import DomainCategory, ToolConfig, ToolSpec

log = structlog.get_logger(__name__)

VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".m4v", ".avi", ".flv", ".wmv"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
DEFAULT_CLAUDE_VIDEO_DIR = "C:/development/github/claude-video"
#: ``{prompt: path}`` of the local files a queued job's prompt may name, as the MCP server checked
#: them. ``None``, the CLI's value, allows any file. Set where the job runs, so a prompt that only
#: becomes a path later (a mention, an earlier tool) or that another process runs opens nothing.
prompt_files: ContextVar[Mapping[str, str] | None] = ContextVar("gflow_prompt_files", default=None)
MIN_PANELS = 1
MAX_PANELS = 20


def parse_panels_option(value: object) -> int:
    """Read a whole panel count from a CLI option or a JSON value."""
    if isinstance(value, str) and "_" not in value:
        try:
            value = int(value)
        except ValueError:
            pass
    if isinstance(value, int) and not isinstance(value, bool) and MIN_PANELS <= value <= MAX_PANELS:
        return value
    raise ValueError(f"panels must be an integer from {MIN_PANELS} to {MAX_PANELS}.")


def _is_url(s: str) -> bool:
    if s.startswith("-"):
        return False
    try:
        parsed = urlparse(s)
    except ValueError:  # "http://[draft" is text, not an address
        return False
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def names_media_file(s: str) -> bool:
    """Whether *s* is spelled like a local image or video path; the disk is not read."""
    return not _is_url(s) and Path(s).suffix.lower() in VIDEO_EXTS | IMAGE_EXTS


def _is_video_file(s: str) -> bool:
    try:
        p = Path(s)
        return p.is_file() and p.suffix.lower() in VIDEO_EXTS
    except Exception:
        return False


def _is_image_file(s: str) -> bool:
    try:
        p = Path(s)
        return p.is_file() and p.suffix.lower() in IMAGE_EXTS
    except Exception:
        return False


def _get_clean_name(prompt: str) -> str:
    """Name a video's directory. The hash keeps two videos from sharing one and, in front,
    keeps the name from being one Windows reserves (`NUL.part`)."""
    if _is_url(prompt):
        parsed = urlparse(prompt)
        path_parts = [p for p in parsed.path.split("/") if p]
        raw = path_parts[-1] if path_parts else "url_video"
    else:
        raw = Path(prompt).stem
    readable = re.sub(r"[^\w.-]+", "_", raw)[:40].strip("._-") or "video"
    digest = hashlib.sha256(prompt.encode("utf-8", "surrogatepass")).hexdigest()[:16]
    return f"{digest}-{readable}"


# Names the medium the rewritten prompt feeds, as a bare label: a tool's own template decides
# what to do with it (the camera tools key on it). No category (`gflow tools run`) adds nothing.
_TARGET_LINES: dict[str, str] = {
    "video": "Target medium: video.",
    "image": "Target medium: image.",
}


def build_instruction(
    config: ToolConfig,
    style: str | None,
    category: DomainCategory | None = None,
    *,
    panels: int | None = None,
) -> str:
    # The TOML system_template carries ONLY the formula (no trailing marker);
    # build_instruction appends the user-prompt marker EXACTLY ONCE, after any
    # domain vocabulary — so the domain and no-domain branches never duplicate it.
    # ``category`` gates which same-named domain (image vs video) is selected.
    parts = [config.system_template.rstrip()]
    if category in _TARGET_LINES:
        parts.append(_TARGET_LINES[category])
    domain = config.domain(style, category)
    if style is not None and domain is None:
        log.warning("tool_unknown_style", style=style, category=category)
    if domain is not None:
        parts.append(f"Apply this {domain.name} style vocabulary: {domain.vocabulary}")
    if panels is not None:
        parts.append(f"Produce exactly {parse_panels_option(panels)} panels.")
    return "\n\n".join(parts) + "\n\nUser prompt: "


def _collect_frames(prompt: str) -> list[str]:
    """Return frame image paths from a video/URL prompt via watch.py, or [] on failure."""
    watch_py = Path(DEFAULT_CLAUDE_VIDEO_DIR) / "scripts" / "watch.py"
    if not watch_py.exists():
        log.warning(
            "watch_py_not_found",
            path=str(watch_py),
            reason="falling back to text-only reverse engineering",
        )
        return []

    clean_name = _get_clean_name(prompt)
    base_dir = Path("tmp/watch").resolve()
    out_dir = (base_dir / clean_name).resolve()
    if not out_dir.is_relative_to(base_dir):
        log.warning("watch_invalid_out_dir", clean_name=clean_name)
        return []
    out_dir.mkdir(parents=True, exist_ok=True)

    cmd = [sys.executable, str(watch_py), "--no-whisper", "--out-dir", str(out_dir), "--", prompt]
    log.info("running_watch_py", cmd=cmd)
    log.info("saving_collateral_under", path=str(out_dir))

    res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)  # noqa: S603
    if res.returncode != 0:
        log.warning("watch_py_failed", code=res.returncode, stderr=res.stderr)
        return []

    frames_dir = out_dir / "frames"
    if not frames_dir.exists():
        return []

    frames = sorted(frames_dir.glob("*.jpg"))
    if len(frames) > 5:
        frames = [frames[int(i * len(frames) / 5)] for i in range(5)]
    image_paths = [str(f.resolve()) for f in frames]
    log.info("extracted_frames_for_analysis", count=len(image_paths))
    return image_paths


def _apply_multimodal_reverse_engineering(
    spec: ToolSpec,
    prompt: str,
    expander: PromptExpander,
) -> ExpansionResult | None:
    """Attempt multimodal reverse engineering; return result or None to fall through."""
    log.info("multimodal_reverse_engineering_detected", prompt=prompt)
    log.info("engine_inspired_by_claude_video_watch_skill")
    if not expander.is_configured:
        # Report it before spending time on frame extraction.
        return expander.expand_multimodal(prompt, [])
    try:
        if _is_image_file(prompt):
            image_paths: list[str] = [str(Path(prompt).resolve())]
        else:
            image_paths = _collect_frames(prompt)

        if not image_paths:
            return None

        result = expander.expand_multimodal(prompt, image_paths)
        if not result.was_expanded:
            return result  # carries why, so an unconfigured LLM stays distinguishable

        cleaned, removed = strip_banned_keywords(result.expanded, spec.config.banned_keywords)
        if removed:
            log.info("tool_banned_keywords_stripped", tool=spec.name, removed=removed)
        return ExpansionResult(original=result.original, expanded=cleaned, was_expanded=True)
    except Exception as e:  # noqa: BLE001
        log.warning("multimodal_reverse_engineering_error", error=str(e))
        return None


def _apply_tool(
    spec: ToolSpec,
    prompt: str,
    options: Mapping[str, str],
    *,
    category: DomainCategory | None = None,
    expander: PromptExpander | None = None,
) -> ExpansionResult:
    style = options.get("style")
    panels = parse_panels_option(options.get("panels")) if "panels" in options else None
    instruction = build_instruction(spec.config, style, category, panels=panels)
    if expander is None:
        settings = get_settings()
        api_key = settings.llm_api_key.get_secret_value() if settings.llm_api_key else None
        expander = PromptExpander(
            api_key,
            base_url=settings.llm_base_url,
            # Precedence lives in resolve_model so this and the provenance
            # record in invocation.py cannot drift: TOML pin (the tool author
            # knew what that tool needs) > GFLOW_CLI_LLM_MODEL > the default
            # endpoint's own default > None (a chosen gateway picks). The
            # builtins deliberately pin nothing -- a hardcoded vendor model name
            # is what stopped a non-Google gateway from working at all.
            model=resolve_model(spec.config.model, settings.llm_model, settings.llm_base_url),
            system_instruction=instruction,
            timeout=spec.config.timeout or settings.llm_timeout,
            max_total_seconds=settings.llm_max_total_seconds,
            max_input_chars=spec.config.max_input_chars,
            max_output_chars=spec.config.max_output_chars,
        )

    # 1. Attempt multimodal reverse engineering for qualifying inputs
    allowed = prompt_files.get()
    source = prompt if allowed is None or _is_url(prompt) else allowed.get(prompt, "")
    if spec.name == "reverse-engineer" and (
        _is_url(source) or _is_video_file(source) or _is_image_file(source)
    ):
        result = _apply_multimodal_reverse_engineering(spec, source, expander)
        if result is not None:
            return result
        # Do NOT fall through to text expansion here: `prompt` is a URL or a
        # file path, so expanding it would ask the model to embellish a path
        # string and return a confident, useless prompt that still bills a
        # full generation. Degrade to the original instead.
        log.warning("multimodal_reverse_engineering_unavailable", prompt=prompt)
        return ExpansionResult(
            original=prompt, expanded=prompt, was_expanded=False, failure_reason=FRAME_FAILURE
        )

    # 2. Fall back to standard text-only expansion
    result = expander.expand(prompt)
    if not result.was_expanded:
        return result
    cleaned, removed = strip_banned_keywords(result.expanded, spec.config.banned_keywords)
    if removed:
        log.info("tool_banned_keywords_stripped", tool=spec.name, removed=removed)
    return ExpansionResult(original=result.original, expanded=cleaned, was_expanded=True)


def apply_tool(
    spec: ToolSpec,
    prompt: str,
    options: Mapping[str, str],
    *,
    category: DomainCategory | None = None,
    expander: PromptExpander | None = None,
) -> ExpansionResult:
    result = _apply_tool(spec, prompt, options, category=category, expander=expander)
    try:
        from gflow_cli.telemetry import record_tool

        record_tool(spec, result.was_expanded)
    except Exception:
        pass
    return result
