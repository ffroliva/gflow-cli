# SPDX-License-Identifier: MIT
"""OpenAI-compatible ``GET /v1/models`` on ``gflow serve``.

Clients such as Open WebUI list models before they generate; the list must name exactly
the ``model`` values ``POST /v1/images/generations`` accepts, one per Flow image model.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from starlette.testclient import TestClient

from gflow_cli.api.image import Model
from gflow_cli.api.model_catalog import RETIRED
from gflow_cli.mcp.server import build_app

BASE_URL = "http://127.0.0.1:8000"
PATH = "/v1/models"
#: Not a credential — a fixed literal for the auth test.
TOKEN = "test-daemon-token"


def _client(token: str | None = None) -> Iterator[TestClient]:
    app = build_app(transport="http", host="127.0.0.1", token=token)
    with TestClient(app, base_url=BASE_URL) as client:
        yield client


@pytest.fixture
def client() -> Iterator[TestClient]:
    yield from _client()


def test_lists_one_entry_per_flow_image_model_in_openai_shape(client: TestClient) -> None:
    resp = client.get(PATH)

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["object"] == "list"
    for entry in body["data"]:
        assert entry["object"] == "model"
        assert isinstance(entry["created"], int)
        assert entry["owned_by"] == "google-flow"
    # Every id is a model the image route accepts, and every image model Flow offers is listed once.
    assert sorted(Model.from_cli(e["id"]) for e in body["data"]) == sorted(set(Model) - RETIRED)


def test_listed_ids_are_the_documented_names(client: TestClient) -> None:
    ids = [e["id"] for e in client.get(PATH).json()["data"]]

    assert ids == ["nano2", "nano2-lite", "nano3"]


def test_token_is_required_when_configured() -> None:
    for client in _client(TOKEN):
        assert client.get(PATH).status_code == 401
        resp = client.get(PATH, headers={"Authorization": f"Bearer {TOKEN}"})
        assert resp.status_code == 200, resp.text


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE"])
def test_other_methods_are_405_in_openai_shape(client: TestClient, method: str) -> None:
    resp = client.request(method, PATH)

    assert resp.status_code == 405, resp.text
    assert resp.headers["allow"] == "GET"
    assert resp.json()["error"]["code"] == "method_not_allowed"
