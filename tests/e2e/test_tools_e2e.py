"""Live e2e for the Tools framework (`--tool creative-director`).

Verifies, against the real Flow API, that applying a tool before generation
(a) still produces real media and (b) records the applied-tool provenance in the
local catalog — `operations.prompt` = the user's ORIGINAL prompt,
`operations.expanded_prompt` = the submitted Gemini expansion, and
`operations.metadata_json.tool` = the `{name, version, model, params, config_hash}`
snapshot.

Gating (all opt-in):
- `GFLOW_CLI_E2E_PROFILE` — a logged-in Chrome-strategy profile (handled by the
  `e2e_env` fixture; the test is skipped without it).
- `GFLOW_CLI_LLM_API_KEY` and/or `GFLOW_CLI_LLM_BASE_URL` — REQUIRED here: the
  tool is never-fatal and falls back to the original prompt when no endpoint is
  configured, in which case NO expansion happens and `metadata_json.tool` is
  (correctly) not written. So these tests skip without one — otherwise they
  would assert on provenance that, by design, is only recorded when the prompt
  was actually rewritten.
- `GFLOW_CLI_E2E_RUN_VIDEO=1` — the video case additionally gates on this (Veo
  credits), mirroring `test_data_layer_e2e.py`.

Run:
    GFLOW_CLI_E2E_PROFILE=<profile> GFLOW_CLI_LLM_API_KEY=<key> \
        pytest -m e2e_image tests/e2e/test_tools_e2e.py
    # + GFLOW_CLI_E2E_RUN_VIDEO=1 and -m e2e_video for the video case.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.e2e._redacted_env import RedactedEnv

pytestmark = pytest.mark.e2e

_LLM_ENV_VARS = ("GFLOW_CLI_LLM_API_KEY", "GFLOW_CLI_LLM_BASE_URL")
_E2E_RUN_VIDEO_ENV = "GFLOW_CLI_E2E_RUN_VIDEO"

# Terse prompts so the Creative Director has something to expand.
_IMAGE_PROMPT = "a red fox in snow"
_VIDEO_PROMPT = "a paper boat drifting downstream"
_TOOL = "creative-director"
_IMAGE_TIMEOUT_S = 240
_VIDEO_TIMEOUT_S = 600

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"


def _is_image(path: Path) -> bool:
    """Accept the image formats Flow returns (PNG or JPEG).

    Mirrors ``tests/e2e/test_out_file_cli_e2e.py``: Flow serves JPEG for this
    path now, so a PNG-only assertion fails before the test reaches its
    subject, the tool provenance assertions (#1383).
    """
    data = path.read_bytes()
    return data.startswith(_PNG_MAGIC) or data.startswith(_JPEG_MAGIC)


def _run_gflow(
    args: list[str], *, env: RedactedEnv, timeout: int
) -> subprocess.CompletedProcess[str]:
    """Run `python -m gflow_cli <args>` as an isolated subprocess (real CLI path)."""
    sub_env = env.copy()
    return subprocess.run(
        [sys.executable, "-m", "gflow_cli", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        env=sub_env,
    )


def _open_db(env: RedactedEnv):  # noqa: ANN202 — sqlite3.Connection, imported lazily
    import sqlite3

    db_path = Path(env["GFLOW_CLI_DB_PATH"])
    assert db_path.exists(), f"data layer never wrote to {db_path}"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def _require_llm_endpoint() -> None:
    """Skip unless a prompt-tools endpoint is configured.

    Either variable is sufficient: a key alone uses the default endpoint, and an
    explicit base_url alone covers a keyless local gateway.
    """
    if not any(os.environ.get(name, "").strip() for name in _LLM_ENV_VARS):
        pytest.skip(
            f"none of {_LLM_ENV_VARS} set — the tool falls back to the original "
            "prompt and records no metadata_json.tool, so there is nothing to verify."
        )


def _expected_model() -> str | None:
    """The model provenance should record, for however this run is configured.

    Mirrors ``expander.resolve_model``: the env model if set, otherwise the
    default endpoint's default, otherwise ``None`` because a chosen gateway was
    left to pick. Hardcoding a vendor name here would fail every run against a
    non-Google gateway.
    """
    from gflow_cli.tools.expander import resolve_model

    return resolve_model(
        None,
        os.environ.get("GFLOW_CLI_LLM_MODEL") or None,
        os.environ.get("GFLOW_CLI_LLM_BASE_URL") or "",
    )


def _assert_tool_metadata(meta_json: str | None, *, model: str | None = None) -> None:
    """Assert the operations.metadata_json.tool provenance shape."""
    assert meta_json, "metadata_json is empty — the tool snapshot was not recorded"
    meta = json.loads(meta_json)
    tool = meta.get("tool")
    assert isinstance(tool, dict), f"metadata_json.tool not a dict: {meta!r}"
    assert tool["name"] == _TOOL
    assert tool["model"] == (model if model is not None else _expected_model())
    # config_hash is a sha256 hexdigest; version is the hand-bumped tool version.
    assert len(tool["config_hash"]) == 64
    assert tool["version"]


@pytest.mark.e2e_image
@pytest.mark.e2e_data
def test_t2i_with_tool_records_provenance(e2e_env: RedactedEnv) -> None:
    """`image t2i --tool creative-director` generates a real image AND records the
    original prompt, the expansion, and the tool snapshot."""
    _require_llm_endpoint()
    profile = e2e_env["GFLOW_CLI_PROFILE"]
    out_dir = Path(e2e_env["GFLOW_CLI_OUTPUT_DIR"])

    result = _run_gflow(
        ["image", "t2i", _IMAGE_PROMPT, "--aspect", "1:1", "--tool", _TOOL, "--profile", profile],
        env=e2e_env,
        timeout=_IMAGE_TIMEOUT_S,
    )
    assert result.returncode == 0, f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"

    images = [
        p
        for p in sorted(out_dir.rglob("*"))
        if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")
    ]
    assert images, "no image written"
    assert images[0].stat().st_size > 1024
    assert _is_image(images[0]), f"{images[0]} is neither PNG nor JPEG"

    conn = _open_db(e2e_env)
    try:
        op = conn.execute(
            "SELECT prompt, expanded_prompt, prompt_redacted, metadata_json "
            "FROM operations WHERE mode='t2i'"
        ).fetchone()
        assert op is not None, "no t2i operation recorded"
        # prompt column = the user's ORIGINAL terse prompt; the expansion is stored
        # separately (history_prompts=store in the e2e_env fixture).
        assert op["prompt"] == _IMAGE_PROMPT
        assert op["prompt_redacted"] == 0
        assert op["expanded_prompt"], "expanded_prompt not recorded"
        assert op["expanded_prompt"] != _IMAGE_PROMPT, "prompt was not actually expanded"
        _assert_tool_metadata(op["metadata_json"])
    finally:
        conn.close()


@pytest.mark.e2e_video
@pytest.mark.e2e_data
def test_t2v_with_tool_records_provenance(e2e_env: RedactedEnv) -> None:
    """`video t2v --tool creative-director` generates a real video AND records the
    tool snapshot on the (started→succeeded) operation."""
    if os.environ.get(_E2E_RUN_VIDEO_ENV, "0").strip() != "1":
        pytest.skip(f"{_E2E_RUN_VIDEO_ENV}=0 — skipping live Veo run")
    _require_llm_endpoint()
    profile = e2e_env["GFLOW_CLI_PROFILE"]
    out_dir = Path(e2e_env["GFLOW_CLI_OUTPUT_DIR"])

    result = _run_gflow(
        # t2v ignores GFLOW_CLI_OUTPUT_DIR — pass --out-dir explicitly. Cheapest
        # model Flow keeps (#1375): veo-lite / 1 output.
        [
            "video",
            "t2v",
            _VIDEO_PROMPT,
            "--aspect",
            "16:9",
            "--model",
            "veo-lite",
            "--count",
            "1",
            "--tool",
            _TOOL,
            "--profile",
            profile,
            "--out-dir",
            str(out_dir),
        ],
        env=e2e_env,
        timeout=_VIDEO_TIMEOUT_S,
    )
    assert result.returncode == 0, f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"

    videos = [p for p in sorted(out_dir.rglob("*")) if p.is_file() and p.suffix.lower() == ".mp4"]
    assert videos, "no video written"
    assert videos[0].stat().st_size > 100 * 1024
    assert videos[0].read_bytes()[4:8] == b"ftyp"

    conn = _open_db(e2e_env)
    try:
        rows = conn.execute(
            "SELECT status, prompt, expanded_prompt, metadata_json FROM operations WHERE mode='t2v'"
        ).fetchall()
        succeeded = [r for r in rows if r["status"] == "succeeded"]
        assert succeeded, f"no succeeded t2v operation; rows={[dict(r) for r in rows]}"
        op = succeeded[0]
        assert op["prompt"] == _VIDEO_PROMPT
        assert op["expanded_prompt"] and op["expanded_prompt"] != _VIDEO_PROMPT
        _assert_tool_metadata(op["metadata_json"])
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# prompt history — every step of a chain, read back (#2237)
# ---------------------------------------------------------------------------

#: Two rewriting tools: the second receives the first one's text.
_CHAIN = ("creative-director", "creative-director:style=cinema")


def _assert_chain_history(record: dict[str, Any], prompt: str) -> None:
    """The original, both step texts in order, and the last one as what Flow received."""
    steps = record["tools"]
    assert [(s["name"], s["outcome"]) for s in steps] == [(_TOOL, "applied")] * 2, steps
    assert record["prompt"] == prompt
    assert steps[0]["text"] and steps[0]["text"] != prompt
    assert steps[1]["text"] and steps[1]["text"] != steps[0]["text"]
    assert record["submitted_prompt"] == steps[1]["text"]
    assert steps[1]["params"] == {"style": "cinema"}


@pytest.mark.e2e_image
@pytest.mark.e2e_data
def test_t2i_tool_chain_history_reads_back(e2e_env: RedactedEnv) -> None:
    """Two `--tool` steps on one live image; `data media` and `data list` show the chain."""
    _require_llm_endpoint()
    result = _run_gflow(
        [
            *("image", "t2i", _IMAGE_PROMPT, "--aspect", "1:1"),
            *("--tool", _CHAIN[0], "--tool", _CHAIN[1]),
            *("--profile", e2e_env["GFLOW_CLI_PROFILE"]),
        ],
        env=e2e_env,
        timeout=_IMAGE_TIMEOUT_S,
    )
    assert result.returncode == 0, f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"

    listed = _run_gflow(["data", "list", "images", "--json"], env=e2e_env, timeout=60)
    row = json.loads(listed.stdout.splitlines()[0])
    _assert_chain_history(row, _IMAGE_PROMPT)

    shown = _run_gflow(["data", "media", row["media_id"], "--json"], env=e2e_env, timeout=60)
    assert shown.returncode == 0, shown.stderr
    record = json.loads(shown.stdout)
    _assert_chain_history(record, _IMAGE_PROMPT)
    assert record["tools"] == row["tools"]


@pytest.mark.e2e_image
@pytest.mark.e2e_data
async def test_mcp_queued_image_tool_chain_history_reads_back(
    e2e_profile_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The queued worker path records the same steps, read back with `gflow_show_media`."""
    from gflow_cli.config import get_settings
    from gflow_cli.mcp import image_tools
    from gflow_cli.mcp.media_check_tools import gflow_show_media

    _require_llm_endpoint()
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path / "out"))
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(tmp_path / "e2e.db"))
    monkeypatch.setenv("GFLOW_CLI_HISTORY_PROMPTS", "store")
    get_settings.cache_clear()

    result: dict[str, Any] = await image_tools.gflow_generate_image(
        prompt=_IMAGE_PROMPT,
        aspect="1:1",
        tools=[{"name": _TOOL}, {"name": _TOOL, "options": {"style": "cinema"}}],
        profile=os.environ["GFLOW_CLI_E2E_PROFILE"],
        wait=True,
    )
    assert result.get("status") == "completed", f"MCP image generation failed: {result}"

    from gflow_cli.data.queries import list_images

    row = list_images(db_path=tmp_path / "e2e.db", profile=None, limit=1, offset=0)[0]
    _assert_chain_history(await gflow_show_media(media_id=row.media_id), _IMAGE_PROMPT)
