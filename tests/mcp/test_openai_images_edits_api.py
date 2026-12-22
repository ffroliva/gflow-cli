# SPDX-License-Identifier: MIT
"""OpenAI-compatible ``POST /v1/images/edits`` on ``gflow serve``.

The route is image-to-image over the same tool as ``/v1/images/generations``: each uploaded
image becomes a ``reference_images`` path. Shared behaviour (model, n, size, errors, tool
failures) is pinned in ``test_openai_images_api.py``; this file pins what multipart adds.
"""

from __future__ import annotations

import base64
import io
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from PIL import Image
from starlette.requests import Request
from starlette.testclient import TestClient

from gflow_cli.mcp import openai_api
from gflow_cli.mcp.server import build_app
from tests.mcp.openai_fakes import FakeTool

BASE_URL = "http://127.0.0.1:8000"
PATH = "/v1/images/edits"
#: Not a credential — a fixed literal for the auth test.
TOKEN = "test-daemon-token"
SetTool = Callable[[dict[str, Any]], FakeTool]


def _png(width: int, height: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), (200, 30, 30)).save(buf, format="PNG")
    return buf.getvalue()


def _client(token: str | None = None) -> Iterator[TestClient]:
    app = build_app(transport="http", host="127.0.0.1", token=token)
    with TestClient(app, base_url=BASE_URL) as client:
        yield client


@pytest.fixture
def client() -> Iterator[TestClient]:
    yield from _client()


@pytest.fixture
def fake_tool(set_image_tool: SetTool, png_files: list[str]) -> FakeTool:
    return set_image_tool({"status": "completed", "files": png_files[:1]})


class _RecordingTool(FakeTool):
    """Also snapshots each reference file while the call runs (the route deletes them after)."""

    def __init__(self, result: dict[str, Any]) -> None:
        super().__init__(result)
        self.seen: list[bytes] = []

    async def __call__(self, **kwargs: Any) -> dict[str, Any]:
        self.seen = [Path(p).read_bytes() for p in kwargs.get("reference_images") or []]
        return await super().__call__(**kwargs)


@pytest.fixture
def recording_tool(
    monkeypatch: pytest.MonkeyPatch, set_image_tool: SetTool, png_files: list[str]
) -> _RecordingTool:
    set_image_tool({})  # clears GFLOW_MCP_NO_SPEND the same way
    fake = _RecordingTool({"status": "completed", "files": png_files[:1]})
    monkeypatch.setattr("gflow_cli.mcp.image_tools.gflow_generate_image", fake)
    return fake


def _edit(client: TestClient, files: list[tuple[str, Any]], **data: str) -> Any:
    return client.post(PATH, files=files, data={"prompt": "make it blue", **data})


def test_uploaded_image_becomes_a_reference_and_the_result_is_b64(
    client: TestClient, recording_tool: _RecordingTool, png_files: list[str]
) -> None:
    source = _png(64, 64)

    resp = _edit(client, [("image", ("in.png", source, "image/png"))])

    assert resp.status_code == 200, resp.text
    out = base64.b64decode(resp.json()["data"][0]["b64_json"])
    assert out == Path(png_files[0]).read_bytes()
    call = recording_tool.calls[0]
    assert call["prompt"] == "make it blue"
    assert recording_tool.seen == [source]
    assert all(Path(p).suffix == ".png" for p in call["reference_images"])


def test_several_images_under_the_sdk_array_name_are_all_references(
    client: TestClient, recording_tool: _RecordingTool
) -> None:
    first, second = _png(32, 32), _png(48, 48)

    resp = _edit(
        client,
        [
            ("image[]", ("a.png", first, "image/png")),
            ("image[]", ("b.png", second, "image/png")),
        ],
    )

    assert resp.status_code == 200, resp.text
    assert recording_tool.seen == [first, second]


def test_reference_files_are_removed_after_the_call(
    client: TestClient, fake_tool: FakeTool
) -> None:
    resp = _edit(client, [("image", ("in.png", _png(8, 8), "image/png"))])

    assert resp.status_code == 200, resp.text
    assert not any(Path(p).exists() for p in fake_tool.calls[0]["reference_images"])


@pytest.mark.parametrize(
    ("size", "aspect"), [(None, "16:9"), ("auto", "16:9"), ("1024x1024", "1:1")]
)
def test_absent_or_auto_size_follows_the_first_image(
    client: TestClient, fake_tool: FakeTool, size: str | None, aspect: str
) -> None:
    extra = {} if size is None else {"size": size}

    resp = _edit(client, [("image", ("in.png", _png(160, 90), "image/png"))], **extra)

    assert resp.status_code == 200, resp.text
    assert fake_tool.calls[0]["aspect"] == aspect


def test_edit_maps_four_five_input_and_explicit_size(
    client: TestClient, fake_tool: FakeTool
) -> None:
    resp_auto = _edit(client, [("image", ("in.png", _png(108, 135), "image/png"))])
    resp_explicit = _edit(
        client, [("image", ("in.png", _png(64, 64), "image/png"))], size="1080x1350"
    )
    assert resp_auto.status_code == 200, resp_auto.text
    assert resp_explicit.status_code == 200, resp_explicit.text
    assert [c["aspect"] for c in fake_tool.calls] == ["3:4", "3:4"]


def test_form_strings_for_n_and_stream_are_read_as_their_types(
    client: TestClient, fake_tool: FakeTool
) -> None:
    resp = _edit(
        client,
        [("image", ("in.png", _png(8, 8), "image/png"))],
        n="2",
        stream="false",
        model="nano2-lite",
    )

    assert resp.status_code == 200, resp.text
    assert fake_tool.calls[0]["count"] == 2
    assert fake_tool.calls[0]["model"] == "nano2-lite"


def test_mask_is_400_because_flow_has_no_inpainting(
    client: TestClient, fake_tool: FakeTool
) -> None:
    resp = _edit(
        client,
        [
            ("image", ("in.png", _png(8, 8), "image/png")),
            ("mask", ("mask.png", _png(8, 8), "image/png")),
        ],
    )

    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["param"] == "mask"
    assert fake_tool.calls == []


def test_missing_image_is_400(client: TestClient, fake_tool: FakeTool) -> None:
    resp = client.post(PATH, files=[("prompt", (None, "make it blue"))])

    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["param"] == "image"
    assert fake_tool.calls == []


@pytest.mark.parametrize(("model", "count"), [("nano2-lite", 4), ("nano3", 15)])
def test_more_images_than_the_model_takes_is_400(
    client: TestClient, fake_tool: FakeTool, model: str, count: int
) -> None:
    files = [("image[]", (f"{i}.png", _png(8, 8), "image/png")) for i in range(count)]

    resp = _edit(client, files, model=model)  # takes at most 3 (nano2-lite) / 14 (nano3)

    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["param"] == "image"
    assert fake_tool.calls == []


def test_nano3_accepts_fourteen_images(client: TestClient, fake_tool: FakeTool) -> None:
    files = [("image[]", (f"{i}.png", _png(8, 8), "image/png")) for i in range(14)]

    resp = _edit(client, files, model="nano3")

    assert resp.status_code == 200, resp.text
    assert len(fake_tool.calls) == 1
    assert len(fake_tool.calls[0]["reference_images"]) == 14


def test_file_that_is_not_an_image_is_400(client: TestClient, fake_tool: FakeTool) -> None:
    resp = _edit(client, [("image", ("in.png", b"not an image at all", "image/png"))])

    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["param"] == "image"
    assert fake_tool.calls == []


def test_json_body_is_415(client: TestClient, fake_tool: FakeTool) -> None:
    resp = client.post(PATH, json={"prompt": "x"})

    assert resp.status_code == 415, resp.text
    assert fake_tool.calls == []


def test_body_over_the_cap_is_413(
    client: TestClient, fake_tool: FakeTool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(openai_api, "MAX_EDIT_BODY", 1024)

    resp = _edit(client, [("image", ("in.png", b"\x89PNG\r\n\x1a\n" + b"\0" * 4096, "image/png"))])

    assert resp.status_code == 413, resp.text
    assert fake_tool.calls == []


def test_cross_site_form_post_is_403_without_token(client: TestClient, fake_tool: FakeTool) -> None:
    # A multipart form is a CORS "simple" request: a web page can send it without a preflight.
    resp = client.post(
        PATH,
        files=[("image", ("in.png", _png(8, 8), "image/png"))],
        data={"prompt": "x"},
        headers={"Origin": "https://evil.example"},
    )

    assert resp.status_code == 403, resp.text
    assert fake_tool.calls == []


def test_token_is_required_when_configured(fake_tool: FakeTool) -> None:
    for client in _client(TOKEN):
        files = [("image", ("in.png", _png(8, 8), "image/png"))]
        assert _edit(client, files).status_code == 401
        resp = client.post(
            PATH,
            files=files,
            data={"prompt": "x"},
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        assert resp.status_code == 200, resp.text


def test_no_spend_refuses_without_calling_the_tool(
    client: TestClient, fake_tool: FakeTool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GFLOW_MCP_NO_SPEND", "1")

    resp = _edit(client, [("image", ("in.png", _png(8, 8), "image/png"))])

    assert resp.status_code == 403, resp.text
    assert fake_tool.calls == []


def test_zero_for_stream_is_accepted_like_json_false(
    client: TestClient, fake_tool: FakeTool
) -> None:
    resp = _edit(client, [("image", ("in.png", _png(8, 8), "image/png"))], stream="0")

    assert resp.status_code == 200, resp.text


def test_n_too_long_to_convert_is_400_not_a_server_error(
    client: TestClient, fake_tool: FakeTool
) -> None:
    resp = _edit(client, [("image", ("in.png", _png(8, 8), "image/png"))], n="9" * 5000)

    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["param"] == "n"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("n", "abc"),
        ("n", "0"),
        ("n", "-1"),
        ("n", "999999999"),
        ("n", "٣"),  # an Arabic-Indic digit: isdigit() is true, int() accepts it
        ("stream", "1"),
        ("stream", "yes"),
        ("stream", "true"),
    ],
)
def test_malformed_n_or_stream_form_value_is_400(
    client: TestClient, fake_tool: FakeTool, field: str, value: str
) -> None:
    resp = _edit(client, [("image", ("in.png", _png(8, 8), "image/png"))], **{field: value})

    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["param"] == field
    assert fake_tool.calls == []


async def test_body_over_the_cap_in_small_chunks_is_413(monkeypatch: pytest.MonkeyPatch) -> None:
    # Each ASGI message is under the cap; only their sum is over it. The TestClient hands the
    # app one message, so this drives _read_form with a receive() that yields several.
    monkeypatch.setattr(openai_api, "MAX_EDIT_BODY", 1024)
    opening = (
        b'--b\r\nContent-Disposition: form-data; name="image"; filename="in.png"\r\n'
        b"Content-Type: image/png\r\n\r\n"
    )
    bodies = [opening, *[b"x" * 300] * 5]  # the file part never ends; the sum passes the cap
    chunks = [{"type": "http.request", "body": b, "more_body": True} for b in bodies]
    messages = iter([*chunks, {"type": "http.request", "body": b"", "more_body": False}])

    async def receive() -> dict[str, Any]:
        return next(messages)

    scope = {
        "type": "http",
        "method": "POST",
        "headers": [(b"content-type", b"multipart/form-data; boundary=b")],
    }

    with pytest.raises(openai_api._RequestError) as exc:
        await openai_api._read_form(Request(scope, receive))

    assert exc.value.status == 413


def test_image_sent_as_a_text_field_is_400(client: TestClient, fake_tool: FakeTool) -> None:
    resp = _edit(client, [("image", (None, "not a file"))])  # a multipart part with no filename

    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["param"] == "image"


def test_auto_size_with_unreadable_dimensions_still_generates(
    client: TestClient, fake_tool: FakeTool
) -> None:
    truncated_png = b"\x89PNG\r\n\x1a\n" + b"\0" * 4  # magic only: the header is cut short

    resp = _edit(client, [("image", ("in.png", truncated_png, "image/png"))])

    assert resp.status_code == 200, resp.text
    assert len(fake_tool.calls[0]["reference_images"]) == 1
    assert fake_tool.calls[0]["aspect"] == "1:1"  # size stays "auto", which maps to square


def test_edit_forwards_retiring_model_warning_and_omits_when_absent(
    client: TestClient, set_image_tool: SetTool, png_files: list[str]
) -> None:
    files = [("image", ("in.png", _png(8, 8), "image/png"))]

    set_image_tool({"status": "completed", "files": png_files[:1]})
    plain = _edit(client, files)
    assert plain.status_code == 200, plain.text
    assert set(plain.json()) == {"created", "data"}

    warning = {"type": "model_retiring", "model": "GEM_PIX_2", "retires_on": "2026-12-22"}
    set_image_tool({"status": "completed", "files": png_files[:1], "warnings": [warning]})
    warned = _edit(client, files, model="nano2-lite")
    assert warned.status_code == 200, warned.text
    assert set(warned.json()) == {"created", "data", "warnings"}
    assert warned.json()["warnings"] == [warning]
