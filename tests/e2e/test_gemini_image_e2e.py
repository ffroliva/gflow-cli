"""Gemini API images against an installed wheel: billed, no browser, no Flow account.

Cost: about 10 US cents on the key's Google project (three ``nano2-lite`` images); the bad-key
test is free. Opt in with ``GFLOW_CLI_E2E_RUN_GEMINI=1`` and ``GFLOW_CLI_GEMINI_MEDIA_API_KEY``
in the environment. Not run in CI, which has no paid key.
"""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from tests.e2e._redacted_env import RedactedEnv
from tests.e2e.conftest import InstalledGFlow

_KEY = "GFLOW_CLI_GEMINI_MEDIA_API_KEY"
_BAD_KEY = "gflow-e2e-not-a-real-key-0000"
_MODEL = "nano2-lite"
_PROMPT = "a single red origami bird on a plain white background"
_MAGIC = (b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n")
_TIMEOUT_S = 300

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.e2e_gemini,
    pytest.mark.skipif(
        os.environ.get("GFLOW_CLI_E2E_RUN_GEMINI") != "1" or not os.environ.get(_KEY),
        reason=f"billed: set GFLOW_CLI_E2E_RUN_GEMINI=1 and {_KEY}",
    ),
]


def _assert_key_absent(text: str | bytes | None) -> None:
    """Fail without ever putting the key, or the text holding it, in the failure output."""
    if isinstance(text, bytes):
        text = text.decode("utf-8", errors="replace")
    text = text or ""
    if os.environ[_KEY] in text or _BAD_KEY in text:
        # pytrace=False: a traceback prints the frame's arguments, ``text`` included.
        pytest.fail("an API key appeared in gflow's output", pytrace=False)


@dataclass(frozen=True)
class Sandbox:
    gflow: Path
    work: Path
    out: Path
    env: RedactedEnv

    def run(self, *args: str, expect: int = 0) -> subprocess.CompletedProcess[str]:
        try:
            result = subprocess.run(
                [str(self.gflow), *args],
                cwd=self.work,
                env=self.env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=_TIMEOUT_S,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            # What the process printed before the timeout is checked too.
            _assert_key_absent(exc.stdout)
            _assert_key_absent(exc.stderr)
            pytest.fail(f"gflow {args[:2]} timed out after {_TIMEOUT_S} s", pytrace=False)
        _assert_key_absent(result.stdout + result.stderr)
        assert result.returncode == expect, (
            f"{args} exited {result.returncode}:\n{result.stdout}\n{result.stderr}"
        )
        return result

    def image(self, *args: str) -> dict[str, Any]:
        """Run one Gemini ``gflow image`` command and return its single saved image."""
        done = self.run(
            "image", *args, "--provider", "gemini", "--model", _MODEL, "--aspect", "1:1", "--json"
        )
        doc = json.loads(done.stdout)
        assert (doc["provider"], doc["route"], doc["count"]) == ("gemini", "api", 1), doc
        _assert_image_file(Path(doc["images"][0]["local_path"]))
        return doc

    def catalog(self) -> dict[str, str]:
        """``media_id -> profile`` of the Gemini images, one JSON object per line."""
        listed = self.run("data", "list", "images", "--profile", "gemini.api", "--json")
        rows = [json.loads(line) for line in listed.stdout.splitlines()]
        return {row["media_id"]: row["profile"] for row in rows}


def _assert_image_file(path: Path) -> None:
    assert path.is_file(), path
    assert path.read_bytes().startswith(_MAGIC), f"{path} is not a JPEG or PNG"


@pytest.fixture
def sandbox(installed_gflow: InstalledGFlow, tmp_path: Path) -> Sandbox:
    """An empty gflow home and working directory: no ``.env``, profile or catalog of the user."""
    home, work, out = tmp_path / "home", tmp_path / "work", tmp_path / "out"
    home.mkdir()
    work.mkdir()
    env = RedactedEnv(
        {
            k: v
            for k, v in os.environ.items()
            if not k.upper().startswith(("GFLOW", "FLOW_CLI_"))
            and k.upper() not in ("DO_NOT_TRACK", "PYTHONPATH", "FORCE_COLOR")
        }
    )
    env.update(
        {
            "GFLOW_CLI_HOME": str(home),
            "GFLOW_CLI_OUTPUT_DIR": str(out),
            "GFLOW_CLI_UPDATE_CHECK": "0",
            "GFLOW_CLI_TELEMETRY": "0",
            "PYTHONUTF8": "1",
            _KEY: os.environ[_KEY],
        }
    )
    return Sandbox(installed_gflow.gflow, work, out, env)


def test_cli_t2i_then_edit_previous(sandbox: Sandbox) -> None:
    first = sandbox.image("t2i", _PROMPT)
    source = first["images"][0]
    source_id = source["media_name"]
    assert sandbox.catalog() == {source_id: "gemini.api"}

    # The catalog keeps the interaction id, which no command prints. Without the local file
    # the edit can only succeed by continuing that interaction: resending the bytes is refused.
    Path(source["local_path"]).unlink()

    edited = sandbox.image("i2i", "make the bird blue", "--ref", source_id)

    edited_id = edited["images"][0]["media_name"]
    assert edited["ref_count"] == 1, edited
    assert sandbox.catalog() == {source_id: "gemini.api", edited_id: "gemini.api"}


@pytest.mark.asyncio
async def test_mcp_t2i(sandbox: Sandbox, tmp_path: Path) -> None:
    errlog = tmp_path / "mcp.stderr"
    text = ""
    try:
        with errlog.open("w", encoding="utf-8") as stderr:
            server = StdioServerParameters(
                command=str(sandbox.gflow), args=["mcp", "run"], cwd=sandbox.work, env=sandbox.env
            )
            async with (
                stdio_client(server, errlog=stderr) as (reader, writer),
                ClientSession(reader, writer) as session,
            ):
                await session.initialize()
                result = await session.call_tool(
                    "gflow_generate_image",
                    {"prompt": _PROMPT, "provider": "gemini", "model": _MODEL, "aspect": "1:1"},
                    read_timeout_seconds=_TIMEOUT_S,
                )
                text = getattr(result.content[0], "text", "")
    finally:
        # Also when the server crashed or the call timed out: its stderr may hold the key.
        _assert_key_absent(text)
        _assert_key_absent(errlog.read_text(encoding="utf-8", errors="replace"))
    reply = json.loads(text)
    assert reply.get("status") == "completed", reply
    assert (reply["provider"], reply["route"]) == ("gemini", "api"), reply
    assert len(reply["files"]) == 1, reply
    _assert_image_file(Path(reply["files"][0]))


def test_bad_key_is_uncharged(sandbox: Sandbox) -> None:
    """Free: Google refuses the made-up key."""
    sandbox.env[_KEY] = _BAD_KEY

    done = sandbox.run(
        "image", "t2i", _PROMPT, "--provider", "gemini", "--model", _MODEL, "--json", expect=11
    )

    error = json.loads(done.stdout)["error"]
    # The title is Google's refusal, not the local "key missing/unusable" checks.
    assert (error["title"], error["charged"]) == ("Gemini API key rejected", "no"), error
    assert not list(sandbox.out.rglob("*.*"))
