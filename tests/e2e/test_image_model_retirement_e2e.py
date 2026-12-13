"""#2048 live: an image run on a model Flow is retiring still runs, and says so, on both doors.

The CLI logs ``model.retiring`` on stderr while ``--json`` stdout stays one JSON document; the
MCP reply carries a ``warnings`` entry. gflow refuses neither: the request goes to Flow. Where
Flow does not offer the model to the account, the image half skips, after the warning is asserted.

Zero Veo credits: two Nano Banana Pro images, against that model's daily limit. From Flow's
retirement day the module skips, since the model is then gone.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from gflow_cli.api.image import Model
from gflow_cli.api.model_catalog import retires_on
from gflow_cli.mcp import tools as mcp_tools
from tests.e2e.conftest import MODEL_ACCESS_DENIED, RedactedEnv

_WHEN = retires_on(Model.GEM_PIX_2)

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.e2e_image,
    pytest.mark.skipif(
        _WHEN is not None and date.today() >= _WHEN,
        reason=f"#2048: Flow listed Nano Banana Pro as leaving on {_WHEN}",
    ),
]

_PROMPT = "a paper boat on a still pond, soft morning light"
#: How Flow says an account cannot use the model: the submit's refusal, or a menu without it.
_NOT_OFFERED = (MODEL_ACCESS_DENIED, "image model 'GEM_PIX_2' matched 0 entries")


def _skip_if_not_offered(reply: str) -> None:
    if any(marker in reply for marker in _NOT_OFFERED):
        pytest.skip("Flow does not offer Nano Banana Pro to this account; the warning was asserted")


def test_e2e_cli_image_warns_on_stderr_and_keeps_json_stdout_clean(
    e2e_env: RedactedEnv, tmp_path: Path
) -> None:
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "gflow_cli",
            "image",
            "t2i",
            _PROMPT,
            "--model",
            "nano-pro",
            "--out",
            str(tmp_path / "out"),
            "--json",
        ],
        env=e2e_env.copy(),
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )

    warning = [line for line in proc.stderr.splitlines() if "model.retiring" in line]
    assert warning, f"no model.retiring on stderr; tail: {proc.stderr[-600:]!r}"
    assert str(_WHEN) in warning[0]
    _skip_if_not_offered(proc.stdout)
    assert proc.returncode == 0, f"exit {proc.returncode}; stderr tail: {proc.stderr[-600:]!r}"
    data = json.loads(proc.stdout)  # one JSON document: the warning did not reach stdout
    assert data["images"], data


@pytest.mark.asyncio
async def test_e2e_mcp_image_reply_carries_the_retirement_warning(e2e_profile_dir: Path) -> None:
    del e2e_profile_dir  # resolves and checks the profile; the tool takes it by name

    result = await mcp_tools.gflow_generate_image(
        prompt=_PROMPT,
        model="nano-pro",
        profile=os.environ["GFLOW_CLI_E2E_PROFILE"].strip(),
        wait=True,
    )

    assert {"type": "model_retiring", "model": "GEM_PIX_2", "retires_on": str(_WHEN)} in result[
        "warnings"
    ], result
    _skip_if_not_offered(str(result))
    assert result["status"] == "completed", result
    assert result["files"], result
