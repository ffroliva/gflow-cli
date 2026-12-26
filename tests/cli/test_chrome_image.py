"""Existing Chrome image generation safety checks."""

import asyncio
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from click.testing import CliRunner

from gflow_cli.cli_chrome_image import (
    chrome_t2i,
    copy_new_image,
    image_tiles,
    run_image,
    verify_image_settings,
)


@pytest.mark.asyncio
async def test_image_download_copies_without_overwrite(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    source = downloads / "new.png"
    source.write_bytes(b"\x89PNG\r\n\x1a\nexample")
    output = tmp_path / "out.png"
    await copy_new_image(downloads, output, {}, timeout=1, interval=0.01)
    assert output.read_bytes() == source.read_bytes()
    with pytest.raises(FileExistsError):
        await copy_new_image(downloads, output, {}, timeout=1, interval=0.01)


@pytest.mark.asyncio
async def test_image_download_rejects_multiple_files_and_wrong_format(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    (downloads / "one.png").write_bytes(b"not an image")
    output = tmp_path / "result.png"
    with pytest.raises(ValueError, match="format"):
        await copy_new_image(downloads, output, {}, timeout=1, interval=0.01)
    (downloads / "two.png").write_bytes(b"also not an image")
    with pytest.raises(ValueError, match="ambiguous"):
        await copy_new_image(downloads, output, {}, timeout=1, interval=0.01)
    assert not output.exists()


@pytest.mark.asyncio
async def test_failed_image_copy_does_not_leave_partial_output(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    (downloads / "one.png").write_bytes(b"\x89PNG\r\n\x1a\nimage")
    output = tmp_path / "result.png"
    with patch("gflow_cli.cli_chrome_i2v.shutil.copyfileobj", side_effect=OSError("disk error")):
        with pytest.raises(OSError, match="disk error"):
            await copy_new_image(downloads, output, {}, timeout=1, interval=0.01)
    assert not output.exists()
    assert list(tmp_path.glob(".gflow-image-*")) == []


@pytest.mark.asyncio
async def test_image_copy_does_not_overwrite_a_racing_output(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    (downloads / "one.png").write_bytes(b"\x89PNG\r\n\x1a\nimage")
    output = tmp_path / "result.png"
    original_link = os.link

    def race(source, destination):
        output.write_bytes(b"other process")
        original_link(source, destination)

    with patch("gflow_cli.cli_chrome_image.os.link", side_effect=race):
        with pytest.raises(FileExistsError):
            await copy_new_image(downloads, output, {}, timeout=1, interval=0.01)
    assert output.read_bytes() == b"other process"
    assert list(tmp_path.glob(".gflow-image-*")) == []


@pytest.mark.asyncio
async def test_image_tile_ids_require_valid_matching_dom_result() -> None:
    tree = {"children": [{"id": "1_2", "role": "image"}]}
    uid = "11111111-1111-4111-8111-111111111111"
    page = SimpleNamespace(invoke=AsyncMock(return_value={"message": f'```json\n["{uid}"]\n```'}))
    assert await image_tiles(page, tree) == {uid: ["1_2"]}
    page.invoke.return_value = {"message": "```json\n[]\n```"}
    with pytest.raises(ValueError, match="inspected safely"):
        await image_tiles(page, tree)
    page.invoke.return_value = {"message": '```json\n["invalid-id"]\n```'}
    with pytest.raises(ValueError, match="unreadable image tile"):
        await image_tiles(page, tree)


def test_image_check_never_submits(tmp_path: Path) -> None:
    url = "https://flow.google.com/project/11111111-1111-4111-8111-111111111111"
    ref = tmp_path / "reference.png"
    ref.touch()
    page = SimpleNamespace(invoke=AsyncMock(), allow_detail=False)

    @asynccontextmanager
    async def session(browser_url=None):
        yield object()

    tree = {"role": "textbox", "name": "What do you want to create?", "id": "prompt"}
    with (
        patch("gflow_cli.cli_chrome_image.chrome_session", session),
        patch("gflow_cli.cli_chrome_image.FlowPage", return_value=page),
        patch("gflow_cli.cli_chrome_image.signed_in", AsyncMock(return_value=tree)),
    ):
        result = CliRunner().invoke(
            chrome_t2i,
            ["--check", "--project-url", url, "--account", "owner@example.com", "--ref", str(ref)],
        )
    assert result.exit_code == 0, result.output
    page.invoke.assert_not_awaited()


def test_image_check_times_out_when_chrome_is_unresponsive() -> None:
    async def stalled(*args, **kwargs):
        await asyncio.sleep(10)

    url = "https://flow.google.com/project/11111111-1111-4111-8111-111111111111"
    with (
        patch("gflow_cli.cli_chrome_image.run_image", stalled),
        patch("gflow_cli.cli_chrome_image._CHECK_TIMEOUT_S", 0.01),
    ):
        result = CliRunner().invoke(
            chrome_t2i, ["--check", "--project-url", url, "--account", "owner@example.com"]
        )
    assert result.exit_code != 0
    assert "timed out" in result.output


def test_render_requires_explicit_confirmation(tmp_path: Path) -> None:
    url = "https://flow.google.com/project/11111111-1111-4111-8111-111111111111"
    result = CliRunner().invoke(
        chrome_t2i,
        [
            "--project-url",
            url,
            "--account",
            "owner@example.com",
            "--prompt",
            "sunset",
            "--downloads-dir",
            str(tmp_path),
            "--out-file",
            str(tmp_path / "image.png"),
        ],
    )
    assert result.exit_code != 0
    assert "--yes" in result.output


@pytest.mark.asyncio
async def test_image_settings_refuse_video_mode_before_submission() -> None:
    settings = {
        "children": [
            {"id": "image", "role": "radio", "name": "Image"},
            {"id": "one", "role": "radio", "name": "x1", "checked": True},
            {"id": "gear", "role": "button", "name": "Settings trigger"},
        ]
    }
    page = SimpleNamespace(click=AsyncMock(), snapshot=AsyncMock(return_value=settings))
    with pytest.raises(ValueError, match="image settings"):
        await verify_image_settings(page, settings)
    assert page.click.await_count == 2


class ImagePageFixture:
    def __init__(self, downloads: Path, *, fail_submit: bool = False) -> None:
        self.downloads = downloads
        self.fail_submit = fail_submit
        self.allow_detail = False
        self.state = "composer"
        self.mode = "Video"
        self.prompt = ""
        self.actions = []
        self.uploaded = ""
        self.attachments = []
        self.drop_reference = False
        self.quote = 0

    async def snapshot(self):
        def element(role, name, **extra):
            return {"id": name, "role": role, "name": name, **extra}

        if self.state == "settings":
            children = [
                element(
                    "group",
                    "Settings",
                    children=[
                        element("radio", "Image", checked=self.mode == "Image"),
                        element("radio", "x1", checked=True),
                        element("link", f"{self.quote} credits"),
                    ],
                ),
                element("button", "Settings trigger"),
            ]
        elif self.state == "picker":
            options = [element("option", self.uploaded)] if self.uploaded else []
            children = [
                element("listbox", "Asset list", children=options),
                element("button", "Upload media"),
            ]
        elif self.state == "viewer":
            children = [element("button", "Download media")]
        else:
            children = [
                element("textbox", "What do you want to create?", value=self.prompt),
                element("button", "Settings trigger"),
                element("button", "Start generation"),
                element("button", "Add ingredients to the prompt box"),
            ]
            if self.state == "generated":
                children.append(element("image", "new-image"))
        return {"children": children}

    async def click(self, tree, role, name):
        self.actions.append(("click", name))
        if name == "Settings trigger":
            self.state = "composer" if self.state == "settings" else "settings"
        elif name == "Image":
            self.mode = "Image"
        elif name == "Add ingredients to the prompt box":
            self.state = "picker"
            self.uploaded = ""
        elif name == "Download media":
            (self.downloads / "download.png").write_bytes(b"\x89PNG\r\n\x1a\nimage")

    async def invoke(self, name, **kwargs):
        self.actions.append((name, kwargs.get("uid")))
        if name == "fill":
            self.prompt = kwargs["value"]
        elif name == "upload_file":
            uploaded = Path(kwargs["filePaths"][0])
            assert uploaded.read_bytes() == b"reference contents"
            self.uploaded = uploaded.name
        elif name == "click" and kwargs["uid"] == self.uploaded and self.state == "picker":
            if not self.drop_reference:
                self.attachments.append([self.uploaded, self.uploaded, ""])
            self.state = "composer"
        elif name == "click" and kwargs["uid"] == "Start generation":
            if self.fail_submit:
                raise ValueError("submit response lost")
            self.state = "generated"
        elif name == "click" and kwargs["uid"] == "new-image":
            self.state = "viewer"
        elif name == "evaluate_script":
            if kwargs["args"] == ["What do you want to create?"]:
                values = self.attachments
            elif self.state == "picker":
                values = [[self.uploaded, self.uploaded, ""]]
            else:
                values = ["11111111-1111-4111-8111-111111111111" for _ in kwargs["args"]]
            return {"message": "```json\n" + json.dumps(values) + "\n```"}
        return {}


@pytest.mark.parametrize(
    ("fail_submit", "ref_count", "drop_reference"),
    [(False, 0, False), (True, 0, False), (False, 2, False), (False, 1, True)],
)
def test_full_image_cli_sequence_without_real_render(
    tmp_path: Path, fail_submit: bool, ref_count: int, drop_reference: bool
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    output = tmp_path / "output.png"
    page = ImagePageFixture(downloads, fail_submit=fail_submit)
    page.drop_reference = drop_reference
    ref_options = []
    for index in range(ref_count):
        ref = tmp_path / f"reference-{index}.png"
        ref.write_bytes(b"reference contents")
        ref_options.extend(["--ref", str(ref)])

    @asynccontextmanager
    async def session(browser_url=None):
        yield object()

    async def signed_in(fake_page, account):
        assert account == "owner@example.com"
        return await fake_page.snapshot()

    url = "https://flow.google.com/project/11111111-1111-4111-8111-111111111111"
    with (
        patch("gflow_cli.cli_chrome_image.chrome_session", session),
        patch("gflow_cli.cli_chrome_image.FlowPage", return_value=page),
        patch("gflow_cli.cli_chrome_image.signed_in", signed_in),
    ):
        result = CliRunner().invoke(
            chrome_t2i,
            [
                "--project-url",
                url,
                "--account",
                "owner@example.com",
                "--prompt",
                "sunset",
                "--downloads-dir",
                str(downloads),
                "--out-file",
                str(output),
                "--yes",
                "--timeout",
                "5",
                *ref_options,
            ],
        )
    assert result.exit_code == int(fail_submit or drop_reference), result.output
    assert sum(action == ("upload_file", "Upload media") for action in page.actions) == ref_count
    assert sum(action == ("click", "Start generation") for action in page.actions) == int(
        not drop_reference
    )
    if drop_reference:
        assert "did not retain" in result.output
        assert not output.exists()
        return
    if fail_submit:
        assert "may have generated" in result.output
        assert not output.exists()
    else:
        assert output.read_bytes().startswith(b"\x89PNG")
        assert ("navigate_page", None) in page.actions


@pytest.mark.asyncio
@pytest.mark.parametrize("quote", [0, 3])
async def test_batch_quote_is_guarded_before_chrome_click(tmp_path: Path, quote: int) -> None:
    from gflow_cli.chrome_batch_guard import CreditLimitError
    from gflow_cli.chrome_batch_jobs import ImageJob, recorded_quote
    from gflow_cli.cli_chrome_batch import Budget, SceneGuard, Tab

    url = "https://flow.google.com/project/11111111-1111-4111-8111-111111111111"
    output = tmp_path / "output.png"
    account = "owner@example.com"
    page = ImagePageFixture(tmp_path)
    page.quote = quote
    job = ImageJob(type="image", output=output, prompt="sunset", max_credits=0)
    guard = SceneGuard(job, Tab(7, url, account, 50), Budget(0), asyncio.Lock(), {account: 50})
    invoke = page.invoke

    async def verify_record(name, **kwargs):
        if name == "click" and kwargs.get("uid") == "Start generation":
            assert recorded_quote(output) == quote
        return await invoke(name, **kwargs)

    page.invoke = verify_record

    @asynccontextmanager
    async def session(browser_url=None):
        yield object()

    async def signed_in(fake_page, account):
        return await fake_page.snapshot()

    with (
        patch("gflow_cli.cli_chrome_image.chrome_session", session),
        patch("gflow_cli.cli_chrome_image.FlowPage", return_value=page),
        patch("gflow_cli.cli_chrome_image.signed_in", signed_in),
        patch(
            "gflow_cli.cli_chrome_batch.read_account_balance", AsyncMock(return_value=(account, 50))
        ),
    ):
        kwargs = dict(
            check=False,
            prompt=job.prompt,
            downloads=tmp_path,
            output=output,
            timeout=5,
            guard=guard,
        )
        if quote:
            with pytest.raises(CreditLimitError, match="scene cap"):
                await run_image(url, 7, account, **kwargs)
        else:
            await run_image(url, 7, account, **kwargs)
    assert (("click", "Start generation") in page.actions) == (quote == 0)
    assert output.exists() == (quote == 0)
