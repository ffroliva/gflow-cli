# SPDX-License-Identifier: MIT
"""Live proof that the OpenAI image routes on ``gflow serve`` return real images (#1365).

Drives the routes through ``build_app`` (the same app ``gflow serve`` serves) with a daemon
token, so each request crosses the auth layer, the adapter and the MCP tool's queued path.
The second test makes the same call through the official ``openai`` SDK with ``n=2``; the
third edits a local image through ``client.images.edit`` (image-to-image, one reference).

Cost: $0 on any account (Flow daily image quota, zero Veo credits).
Opt-in: ``-m e2e_image`` with ``GFLOW_CLI_E2E_PROFILE`` set; the edit test also needs
``GFLOW_CLI_E2E_PROJECT`` (an existing project, as image-to-image on flow.google.com does).
"""

from __future__ import annotations

import base64
import os
from pathlib import Path

import openai
import pytest
from PIL import Image
from starlette.testclient import TestClient

from gflow_cli.config import get_settings
from gflow_cli.mcp.server import build_app

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_image]

_PROMPT = "a single blue paper boat on still water, minimalist, plain background"
#: Not a credential — a fixed literal for this in-process app.
_TOKEN = "e2e-daemon-token"


def _is_image(data: bytes) -> bool:
    return data[:8] == b"\x89PNG\r\n\x1a\n" or data[:3] == b"\xff\xd8\xff"


@pytest.fixture
def live_profile(e2e_profile_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    profile = os.environ.get("GFLOW_CLI_E2E_PROFILE", "").strip()
    if not profile:
        pytest.skip("GFLOW_CLI_E2E_PROFILE must name a logged-in profile")
    monkeypatch.setenv("GFLOW_CLI_PROFILE", profile)
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path / "out"))  # never the real folder
    monkeypatch.delenv("GFLOW_MCP_NO_SPEND", raising=False)
    get_settings.cache_clear()


@pytest.mark.usefixtures("live_profile")
def test_openai_images_generations_returns_an_image() -> None:
    app = build_app(transport="http", host="127.0.0.1", token=_TOKEN)
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        resp = client.post(
            "/v1/images/generations",
            json={"prompt": _PROMPT, "size": "1024x1024", "n": 1},
            headers={"Authorization": f"Bearer {_TOKEN}"},
        )

    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert len(data) == 1, data
    image = base64.b64decode(data[0]["b64_json"])
    assert _is_image(image), image[:16]


@pytest.mark.usefixtures("live_profile")
def test_openai_sdk_n2_returns_two_images() -> None:
    app = build_app(transport="http", host="127.0.0.1", token=_TOKEN)
    with TestClient(app, base_url="http://127.0.0.1:8000") as http_client:
        # max_retries=0: a retried generation is a second generation.
        sdk = openai.OpenAI(
            base_url="http://127.0.0.1:8000/v1",
            api_key=_TOKEN,
            http_client=http_client,
            max_retries=0,
        )
        result = sdk.images.generate(prompt=_PROMPT, size="1024x1024", n=2)

    assert result.created > 0
    assert result.data is not None
    assert len(result.data) == 2, result.data
    for item in result.data:
        image = base64.b64decode(item.b64_json or "")
        assert _is_image(image), image[:16]


@pytest.mark.usefixtures("live_profile")
def test_openai_sdk_edit_returns_an_image(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = os.environ.get("GFLOW_CLI_E2E_PROJECT", "").strip()
    if not project:
        pytest.skip("GFLOW_CLI_E2E_PROJECT must name an existing project")
    monkeypatch.setenv("GFLOW_CLI_PROJECT", project)
    get_settings.cache_clear()
    source = tmp_path / "source.png"
    Image.new("RGB", (512, 288), (30, 90, 200)).save(source)  # a 16:9 blue card

    app = build_app(transport="http", host="127.0.0.1", token=_TOKEN)
    with TestClient(app, base_url="http://127.0.0.1:8000") as http_client:
        sdk = openai.OpenAI(
            base_url="http://127.0.0.1:8000/v1",
            api_key=_TOKEN,
            http_client=http_client,
            max_retries=0,
        )
        with source.open("rb") as image:
            result = sdk.images.edit(
                image=image, prompt="turn this card into a paper boat on water", n=1
            )

    assert result.data is not None
    assert len(result.data) == 1, result.data
    image_bytes = base64.b64decode(result.data[0].b64_json or "")
    assert _is_image(image_bytes), image_bytes[:16]
    assert image_bytes != source.read_bytes()
