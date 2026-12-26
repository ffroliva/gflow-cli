"""In-tab RPC image generation for an existing signed-in profile (``chrome-t2i --rpc``).

The submit path is checked with the browser primitives replaced: one ``ogiZ0b`` send,
never a second one. The account check's DOM test is test_chrome_account_check_dom.py.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from click.testing import CliRunner

from gflow_cli import chrome_rpc_image
from gflow_cli.api.image import Aspect
from gflow_cli.api.transports import migrated_tab_image as tab
from gflow_cli.cli_chrome_image import chrome_t2i
from gflow_cli.errors import WireFormatError

ACCOUNT = "owner@example.com"
PROJECT = "https://flow.google.com/project/11111111-1111-4111-8111-111111111111"


def _fake_page() -> object:
    return object()


def _wiz(at: str = "AT") -> AsyncMock:
    return AsyncMock(return_value={"at": at, "bl": "", "fsid": ""})


@pytest.mark.asyncio
async def test_submit_sends_ogiz0b_once_with_the_page_tokens() -> None:
    post = AsyncMock(return_value="reply")
    image = type("Img", (), {"fife_url": "https://lh3.googleusercontent.com/x"})()
    with (
        patch.object(tab, "_mint", AsyncMock(return_value="TOKEN-SECRET")),
        patch.object(tab, "_wiz_tokens", _wiz("AT")),
        patch.object(tab, "_post_rpc_in_page", post),
        patch.object(tab, "ogiz0b_reply_images", return_value=[image]),
        patch.object(tab, "download_in_browser", AsyncMock(return_value=b"\x89PNG data")),
    ):
        data = await tab.submit_image(
            _fake_page(), "11111111-1111-4111-8111-111111111111", "a lake", Aspect.PORTRAIT
        )
    assert data == b"\x89PNG data"
    assert post.await_count == 1
    kwargs = post.await_args.kwargs
    assert kwargs["rpcid"] == "ogiZ0b"
    assert "TOKEN-SECRET" in kwargs["body"]  # the minted token rides in the body, nowhere else


@pytest.mark.asyncio
async def test_failure_after_send_is_not_retried_and_says_quota_may_be_used() -> None:
    post = AsyncMock(side_effect=WireFormatError(detail="batchexecute ogiZ0b answered HTTP 500"))
    with (
        patch.object(tab, "_mint", AsyncMock(return_value="T")),
        patch.object(tab, "_wiz_tokens", _wiz("A")),
        patch.object(tab, "_post_rpc_in_page", post),
        pytest.raises(ValueError, match="HTTP 500.*may have used image quota"),
    ):
        await tab.submit_image(
            _fake_page(), "11111111-1111-4111-8111-111111111111", "a lake", Aspect.PORTRAIT
        )
    assert post.await_count == 1


@pytest.mark.asyncio
async def test_empty_reply_reports_possible_quota_use() -> None:
    with (
        patch.object(tab, "_mint", AsyncMock(return_value="T")),
        patch.object(tab, "_wiz_tokens", _wiz("A")),
        patch.object(tab, "_post_rpc_in_page", AsyncMock(return_value="r")),
        patch.object(tab, "ogiz0b_reply_images", return_value=[]),
        pytest.raises(ValueError, match="may have used image quota"),
    ):
        await tab.submit_image(
            _fake_page(), "11111111-1111-4111-8111-111111111111", "a lake", Aspect.PORTRAIT
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    ["https://evil.example.com/a.png", "https://lh3.googleusercontent.com/not-asb/a.png"],
)
async def test_download_refuses_an_unexpected_url_before_opening_a_tab(url: str) -> None:
    page = AsyncMock()
    with pytest.raises(ValueError, match="Refusing"):
        await tab.download_in_browser(page, url)
    page.context.new_page.assert_not_called()


@pytest.mark.asyncio
async def test_download_accepts_the_lh3_asb_url_flow_returns_for_images() -> None:
    # Measured 2026-12-26: a live ogiZ0b reply in an AdsPower tab carried this URL shape.
    url = "https://lh3.googleusercontent.com/asb/AbC_123-xyz"
    response = SimpleNamespace(
        status=200, url=url, body=AsyncMock(return_value=b"\x89PNG\r\n\x1a\nrest")
    )
    new_tab = AsyncMock()
    new_tab.goto.return_value = response
    page = AsyncMock()
    page.context.new_page.return_value = new_tab
    assert (await tab.download_in_browser(page, url)).startswith(b"\x89PNG")
    new_tab.goto.assert_awaited_once()
    new_tab.close.assert_awaited_once()


def _invoke(*args: str) -> object:
    return CliRunner().invoke(chrome_t2i, ["--project-url", PROJECT, "--account", ACCOUNT, *args])


def test_rpc_requires_an_endpoint() -> None:
    result = _invoke("--rpc", "--check")
    assert result.exit_code != 0
    assert "--rpc requires --endpoint" in result.output


def test_rpc_refuses_reference_images(tmp_path: Path) -> None:
    ref = tmp_path / "r.png"
    ref.write_bytes(b"\x89PNG")
    result = _invoke("--rpc", "--endpoint", "http://127.0.0.1:9222", "--ref", str(ref), "--check")
    assert result.exit_code != 0
    assert "reference images" in result.output


def test_rpc_render_needs_yes(tmp_path: Path) -> None:
    out = tmp_path / "o.png"
    result = _invoke(
        "--rpc", "--endpoint", "http://127.0.0.1:9222", "--prompt", "x", "--out-file", str(out)
    )
    assert result.exit_code != 0
    assert "--yes" in result.output


def test_rpc_check_attaches_without_generating() -> None:
    run = AsyncMock()
    with patch("gflow_cli.cli_chrome_image.rpc_generate_image", run):
        result = _invoke("--rpc", "--endpoint", "http://127.0.0.1:9222", "--check")
    assert result.exit_code == 0, result.output
    assert "reachable" in result.output
    assert run.await_args.kwargs["check"] is True
    assert run.await_args.kwargs["endpoint"] == "http://127.0.0.1:9222"


def test_rpc_refuses_page_id() -> None:
    result = _invoke("--rpc", "--endpoint", "http://127.0.0.1:9222", "--page-id", "3", "--check")
    assert result.exit_code != 0
    assert "--page-id" in result.output


def test_rpc_timeout_bounds_the_run_and_warns_about_quota(tmp_path: Path) -> None:
    async def hang(**_: object) -> None:
        await asyncio.sleep(30)

    with patch("gflow_cli.cli_chrome_image.rpc_generate_image", hang):
        result = _invoke(
            "--rpc",
            "--endpoint",
            "http://127.0.0.1:9222",
            "--prompt",
            "x",
            "--out-file",
            str(tmp_path / "o.png"),
            "--yes",
            "--timeout",
            "1",
        )
    assert result.exit_code != 0
    assert "Timed out after 1s" in result.output
    assert "may have used image quota" in result.output


@pytest.mark.asyncio
async def test_save_failure_after_generation_says_not_to_rerun(tmp_path: Path) -> None:
    @asynccontextmanager
    async def fake_playwright():
        browser = SimpleNamespace(contexts=[])
        yield SimpleNamespace(
            chromium=SimpleNamespace(connect_over_cdp=AsyncMock(return_value=browser))
        )

    with (
        patch.object(chrome_rpc_image, "async_playwright", fake_playwright),
        patch.object(chrome_rpc_image, "find_project_page", return_value=object()),
        patch.object(chrome_rpc_image, "verify_account", AsyncMock()),
        patch.object(chrome_rpc_image, "submit_image", AsyncMock(return_value=b"\x89PNG")),
        pytest.raises(ValueError, match="generated in Flow but could not be saved"),
    ):
        await chrome_rpc_image.rpc_generate_image(
            endpoint="http://127.0.0.1:9222",
            project_url=PROJECT,
            account=ACCOUNT,
            check=False,
            prompt="x",
            output=tmp_path / "missing-dir" / "o.png",
        )


@pytest.mark.asyncio
async def test_download_failure_after_send_warns_about_quota() -> None:
    image = SimpleNamespace(fife_url="https://lh3.googleusercontent.com/x")
    download = AsyncMock(side_effect=RuntimeError("net::ERR_TIMED_OUT"))
    with (
        patch.object(tab, "_mint", AsyncMock(return_value="T")),
        patch.object(tab, "_wiz_tokens", _wiz("A")),
        patch.object(tab, "_post_rpc_in_page", AsyncMock(return_value="r")),
        patch.object(tab, "ogiz0b_reply_images", return_value=[image]),
        patch.object(tab, "download_in_browser", download),
        pytest.raises(ValueError, match="ERR_TIMED_OUT.*may have used image quota"),
    ):
        await tab.submit_image(
            _fake_page(), "11111111-1111-4111-8111-111111111111", "a lake", Aspect.PORTRAIT
        )


def test_rpc_aspect_reaches_the_in_tab_request(tmp_path: Path) -> None:
    out = tmp_path / "o.png"
    with patch("gflow_cli.cli_chrome_image.rpc_generate_image", AsyncMock()) as run:
        result = _invoke(
            "--rpc",
            "--endpoint",
            "http://127.0.0.1:9222",
            "--prompt",
            "p",
            "--out-file",
            str(out),
            "--yes",
            "--aspect",
            "16:9",
        )
    assert result.exit_code == 0, result.output  # type: ignore[attr-defined]
    assert run.call_args.kwargs["aspect"] is Aspect.LANDSCAPE


def test_aspect_without_rpc_is_refused() -> None:
    result = _invoke("--check", "--aspect", "16:9")
    assert result.exit_code != 0
    assert "only supported with --rpc" in result.output  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_account_check_waits_for_a_tab_that_is_still_rendering() -> None:
    page = AsyncMock()
    page.evaluate.side_effect = [False, False, True]
    with patch.object(chrome_rpc_image.asyncio, "sleep", AsyncMock()):
        await chrome_rpc_image.verify_account(page, ACCOUNT)
    assert page.evaluate.await_count == 3


@pytest.mark.asyncio
async def test_account_mismatch_says_nothing_was_sent() -> None:
    page = AsyncMock()
    page.evaluate.return_value = False
    with (
        patch.object(chrome_rpc_image, "_ACCOUNT_WAIT_S", 0.0),
        pytest.raises(ValueError, match="does not match.*nothing was sent"),
    ):
        await chrome_rpc_image.verify_account(page, ACCOUNT)
