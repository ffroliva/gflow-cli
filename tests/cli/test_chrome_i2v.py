"""Offline checks for the existing-Chrome i2v workflow."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from click.testing import CliRunner
from mcp.types import TextContent

from gflow_cli.cli_chrome_i2v import (
    FlowPage,
    chrome_i2v,
    copy_new_download,
    run_workflow,
    unique_node,
)


def test_unique_node_rejects_missing_ambiguous_and_disabled() -> None:
    one = {"id": "1_2", "role": "button", "name": "Start"}
    assert unique_node({"children": [one]}, "button", "Start") == "1_2"
    with pytest.raises(ValueError, match="Start"):
        unique_node({"children": [one, one]}, "button", "Start")
    with pytest.raises(ValueError, match="Start"):
        unique_node({"children": [{**one, "disabled": True}]}, "button", "Start")


@pytest.mark.asyncio
async def test_flow_page_accepts_text_page_list_and_checks_id_before_action() -> None:
    url = "https://flow.google.com/project/11111111-1111-4111-8111-111111111111"
    listing = f"## Pages\n27: Google Flow ({url})\n41: Google Flow ({url}) [selected]\n"
    session = SimpleNamespace(
        call_tool=AsyncMock(
            side_effect=[
                SimpleNamespace(
                    is_error=False,
                    structured_content=None,
                    content=[TextContent(type="text", text=listing)],
                ),
                SimpleNamespace(is_error=False, structured_content={"snapshot": {}}, content=[]),
            ]
        )
    )
    assert await FlowPage(session, 41, url).snapshot() == {}
    assert session.call_tool.await_args_list[1].args[1]["pageId"] == 41


@pytest.mark.asyncio
async def test_auto_page_selection_pins_one_tab_and_refuses_later_changes() -> None:
    url = "https://flow.google.com/project/11111111-1111-4111-8111-111111111111"
    session = SimpleNamespace(
        call_tool=AsyncMock(
            side_effect=[
                SimpleNamespace(
                    is_error=False, structured_content={"pages": [{"id": 7, "url": url}]}
                ),
                SimpleNamespace(is_error=False, structured_content={"snapshot": {}}),
                SimpleNamespace(
                    is_error=False, structured_content={"pages": [{"id": 8, "url": url}]}
                ),
            ]
        )
    )
    page = FlowPage(session, None, url)
    assert await page.snapshot() == {}
    assert session.call_tool.await_args_list[1].args[1]["pageId"] == 7
    with pytest.raises(ValueError, match="selected tab"):
        await page.snapshot()
    assert session.call_tool.await_count == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("pages", [[], [{"id": 7, "url": "URL"}, {"id": 8, "url": "URL"}]])
async def test_auto_page_selection_refuses_missing_or_ambiguous_tabs(pages) -> None:
    session = SimpleNamespace(
        call_tool=AsyncMock(
            return_value=SimpleNamespace(is_error=False, structured_content={"pages": pages})
        )
    )
    with pytest.raises(ValueError):
        await FlowPage(session, None, "URL").snapshot()
    session.call_tool.assert_awaited_once_with("list_pages", {})


@pytest.mark.asyncio
async def test_explicit_wrong_page_id_refuses_before_action() -> None:
    session = SimpleNamespace(
        call_tool=AsyncMock(
            return_value=SimpleNamespace(
                is_error=False, structured_content={"pages": [{"id": 7, "url": "URL"}]}
            )
        )
    )
    with pytest.raises(ValueError, match="selected tab"):
        await FlowPage(session, 8, "URL").snapshot()
    session.call_tool.assert_awaited_once_with("list_pages", {})


@pytest.mark.asyncio
async def test_auto_selection_refuses_duplicate_tab_appearing_later() -> None:
    one = {"id": 7, "url": "URL"}
    session = SimpleNamespace(
        call_tool=AsyncMock(
            side_effect=[
                SimpleNamespace(is_error=False, structured_content={"pages": [one]}),
                SimpleNamespace(is_error=False, structured_content={"snapshot": {}}),
                SimpleNamespace(
                    is_error=False, structured_content={"pages": [one, {"id": 8, "url": "URL"}]}
                ),
            ]
        )
    )
    page = FlowPage(session, None, "URL")
    await page.snapshot()
    with pytest.raises(ValueError, match="Multiple"):
        await page.snapshot()
    assert session.call_tool.await_count == 3


@pytest.mark.asyncio
async def test_project_detail_allows_only_same_project_and_pinned_tab() -> None:
    url = "https://flow.google.com/project/11111111-1111-4111-8111-111111111111"
    session = SimpleNamespace(
        call_tool=AsyncMock(
            side_effect=[
                SimpleNamespace(
                    is_error=False,
                    structured_content={"pages": [{"id": 7, "url": url + "/image/123"}]},
                ),
                SimpleNamespace(is_error=False, structured_content={"snapshot": {}}),
                SimpleNamespace(
                    is_error=False,
                    structured_content={"pages": [{"id": 7, "url": "https://evil.example/"}]},
                ),
            ]
        )
    )
    page = FlowPage(session, 7, url)
    page.allow_detail = True
    assert await page.snapshot() == {}
    with pytest.raises(ValueError, match="selected tab"):
        await page.snapshot()
    assert session.call_tool.await_count == 3


def test_check_cli_allows_omitting_page_id() -> None:
    with patch("gflow_cli.cli_chrome_i2v.run_workflow", new_callable=AsyncMock) as run:
        result = CliRunner().invoke(
            chrome_i2v,
            [
                "--project-url",
                "https://flow.google.com/project/11111111-1111-4111-8111-111111111111",
                "--account",
                "owner@example.com",
                "--check",
            ],
        )
    assert result.exit_code == 0, result.output
    assert run.await_args.args[1] is None


@pytest.mark.asyncio
async def test_download_copy_is_non_destructive_and_rejects_ambiguity(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    output = tmp_path / "result.mp4"
    (downloads / "old.mp4").write_bytes(b"old")
    before = {"old.mp4": (3, (downloads / "old.mp4").stat().st_mtime_ns)}
    new = downloads / "new.mp4"
    new.write_bytes(b"\0\0\0\x18ftypisom")
    await copy_new_download(downloads, output, before, timeout=1, interval=0.01)
    assert output.read_bytes() == b"\0\0\0\x18ftypisom"
    assert new.read_bytes() == b"\0\0\0\x18ftypisom"
    with pytest.raises(FileExistsError):
        await copy_new_download(downloads, output, before, timeout=1, interval=0.01)
    output.unlink()
    (downloads / "second.mp4").write_bytes(b"video2")
    with pytest.raises(ValueError, match="Ambiguous"):
        await copy_new_download(downloads, output, before, timeout=1, interval=0.01)


def test_check_mode_does_not_render(tmp_path: Path) -> None:
    frame = tmp_path / "frame.png"
    frame.write_bytes(b"image")
    with patch("gflow_cli.cli_chrome_i2v.run_workflow") as run:

        async def fake(*args, **kwargs):
            assert kwargs["check"] is True

        run.side_effect = fake
        result = CliRunner().invoke(
            chrome_i2v,
            [
                "--project-url",
                "https://flow.google.com/project/11111111-1111-4111-8111-111111111111",
                "--page-id",
                "1",
                "--account",
                "owner@example.com",
                "--check",
            ],
        )
    assert result.exit_code == 0, result.output


class FlowFixture:
    def __init__(
        self,
        project: str,
        downloads: Path,
        *,
        fail_upload: bool = False,
        quote: int = 10,
        fail_submit: bool = False,
        account_matches: bool = True,
    ) -> None:
        self.project = project
        self.downloads = downloads
        self.fail_upload = fail_upload
        self.quote = quote
        self.fail_submit = fail_submit
        self.account_matches = account_matches
        self.state = "initial"
        self.actions = []
        self.filename = ""
        self.prompt = ""
        self.settings_return = "composer"

    @staticmethod
    def element(role: str, name: str, *, children=None) -> dict:
        return {"id": name, "role": role, "name": name, "children": children or []}

    async def call(self, session, name: str, arguments: dict):
        self.actions.append((name, arguments))
        if name == "list_pages":
            return {"pages": [{"id": 7, "url": self.project}]}
        if name == "take_snapshot":
            e = self.element
            controls = {
                "initial": [e("button", "Account details")],
                "account": [
                    e("staticText", "Owner owner@example.com"),
                    e("button", "Close account panel"),
                ],
                "composer": [
                    e("textbox", "What do you want to create?"),
                    e("button", "Settings trigger"),
                    e("button", "Start"),
                ],
                "settings": [
                    e(
                        "group",
                        "Generation settings",
                        children=[
                            {**e("radio", "Video"), "checked": True},
                            {**e("radio", "Frames"), "checked": True},
                            {**e("radio", "Landscape"), "checked": True},
                            {**e("radio", "x1"), "checked": True},
                            e("button", "Veo 3.1"),
                            e("staticText", f"{self.quote} credits"),
                        ],
                    ),
                    e("button", "Settings trigger"),
                ],
                "picker": [e("button", "Upload")],
                "uploaded": [e("option", self.filename)],
                "attached": [
                    e("image", "Start frame"),
                    {**e("textbox", "What do you want to create?"), "value": self.prompt},
                    e("button", "Settings trigger"),
                    e("button", "Start generation"),
                ],
                "generated": [
                    e("group", "New result", children=[e("image", "Generated video thumbnail")])
                ],
                "detail": [e("button", "Download")],
                "menu": [e("menuitem", "Original")],
            }
            return {"snapshot": {"children": controls[self.state]}}
        if name == "click":
            transitions = {
                ("initial", "Account details"): "account",
                ("account", "Close account panel"): "composer",
                ("composer", "Settings trigger"): "settings",
                ("composer", "Start"): "picker",
                ("attached", "Start generation"): "generated",
                ("generated", "New result"): "detail",
                ("detail", "Download"): "menu",
            }
            uid = arguments["uid"]
            if uid == "Start generation" and self.fail_submit:
                raise ValueError("Submit response lost")
            if self.state in ("composer", "attached") and uid == "Settings trigger":
                self.settings_return = self.state
                self.state = "settings"
            elif self.state == "settings" and uid == "Settings trigger":
                self.state = self.settings_return
            elif self.state == "uploaded" and uid == self.filename:
                self.state = "attached"
            elif self.state == "menu" and uid == "Original":
                (self.downloads / "result.mp4").write_bytes(b"\0\0\0\x18ftypisom")
            else:
                self.state = transitions.get((self.state, uid), self.state)
            return {}
        if name == "upload_file":
            if self.fail_upload:
                raise ValueError("Upload failed")
            self.filename = Path(arguments["filePaths"][0]).name
            self.state = "uploaded"
        if name == "evaluate_script":
            assert arguments["dialogAction"] == "dismiss"
            assert "close.closest('flow-account-panel')" in arguments["function"]
            result = "true" if self.account_matches else "false"
            return {"message": f"Script ran on page and returned:\n```json\n{result}\n```"}
        if name == "fill":
            self.prompt = arguments["value"]
        return {}


@pytest.mark.asyncio
@pytest.mark.parametrize("fail_upload", [False, True])
async def test_full_workflow_and_upload_failure(tmp_path: Path, fail_upload: bool) -> None:
    project = "https://flow.google.com/project/11111111-1111-4111-8111-111111111111"
    frame = tmp_path / "frame.png"
    frame.write_bytes(b"image")
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    output = tmp_path / "output.mp4"
    fixture = FlowFixture(project, downloads, fail_upload=fail_upload)

    @asynccontextmanager
    async def session():
        yield object()

    async def execute() -> None:
        await run_workflow(
            project,
            7,
            "owner@example.com",
            check=False,
            frame=frame,
            prompt="slow movement",
            downloads=downloads,
            output=output,
            timeout=5,
            model_label="Veo 3.1",
            aspect_label="Landscape",
            max_credits=10,
        )

    with (
        patch("gflow_cli.cli_chrome_i2v.chrome_session", session),
        patch("gflow_cli.cli_chrome_i2v.call_tool", fixture.call),
    ):
        if fail_upload:
            with pytest.raises(ValueError, match="Upload failed"):
                await execute()
        else:
            await execute()
    submissions = [
        args
        for name, args in fixture.actions
        if name == "click" and args.get("uid") == "Start generation"
    ]
    assert len(submissions) == (0 if fail_upload else 1)
    assert output.exists() is not fail_upload


def test_full_cli_sequence_and_credit_cap(tmp_path: Path) -> None:
    project = "https://flow.google.com/project/11111111-1111-4111-8111-111111111111"
    frame = tmp_path / "frame.png"
    frame.write_bytes(b"image")
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    output = tmp_path / "output.mp4"
    fixture = FlowFixture(project, downloads, quote=11)

    @asynccontextmanager
    async def session():
        yield object()

    args = [
        "--project-url",
        project,
        "--page-id",
        "7",
        "--account",
        "owner@example.com",
        "--initial-frame",
        str(frame),
        "--prompt",
        "slow movement",
        "--downloads-dir",
        str(downloads),
        "--out-file",
        str(output),
        "--model-label",
        "Veo 3.1",
        "--aspect-label",
        "Landscape",
        "--max-credits",
        "10",
    ]
    with (
        patch("gflow_cli.cli_chrome_i2v.chrome_session", session),
        patch("gflow_cli.cli_chrome_i2v.call_tool", fixture.call),
    ):
        result = CliRunner().invoke(chrome_i2v, args)
    assert result.exit_code != 0
    assert "exceeds --max-credits" in result.output
    assert not any(name == "upload_file" for name, _ in fixture.actions)
    assert not any(args.get("uid") == "Start generation" for _, args in fixture.actions)

    fixture = FlowFixture(project, downloads)
    with (
        patch("gflow_cli.cli_chrome_i2v.chrome_session", session),
        patch("gflow_cli.cli_chrome_i2v.call_tool", fixture.call),
    ):
        result = CliRunner().invoke(chrome_i2v, args)
    assert result.exit_code == 0, result.output
    assert output.read_bytes()[4:8] == b"ftyp"


@pytest.mark.asyncio
async def test_real_readiness_and_uncertain_submission(tmp_path: Path) -> None:
    project = "https://flow.google.com/project/11111111-1111-4111-8111-111111111111"
    frame = tmp_path / "frame.png"
    frame.write_bytes(b"image")
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    fixture = FlowFixture(project, downloads, fail_submit=True)

    @asynccontextmanager
    async def session():
        yield object()

    common = dict(
        frame=frame,
        prompt="slow movement",
        downloads=downloads,
        output=tmp_path / "output.mp4",
        timeout=5,
        model_label="Veo 3.1",
        aspect_label="Landscape",
        max_credits=10,
    )
    with (
        patch("gflow_cli.cli_chrome_i2v.chrome_session", session),
        patch("gflow_cli.cli_chrome_i2v.call_tool", fixture.call),
    ):
        await run_workflow(project, 7, "owner@example.com", check=True, **common)
        assert not any(name == "upload_file" for name, _ in fixture.actions)
        assert not any(args.get("uid") == "Start generation" for _, args in fixture.actions)
        fixture.state = "initial"
        with pytest.raises(ValueError, match="may have been charged"):
            await run_workflow(project, 7, "owner@example.com", check=False, **common)


@pytest.mark.asyncio
async def test_mismatched_account_stops_and_restores_panel(tmp_path: Path) -> None:
    project = "https://flow.google.com/project/11111111-1111-4111-8111-111111111111"
    fixture = FlowFixture(project, tmp_path, account_matches=False)

    @asynccontextmanager
    async def session():
        yield object()

    with (
        patch("gflow_cli.cli_chrome_i2v.chrome_session", session),
        patch("gflow_cli.cli_chrome_i2v.call_tool", fixture.call),
        pytest.raises(ValueError, match="account does not match"),
    ):
        await run_workflow(
            project,
            7,
            "owner@example.com",
            check=True,
            frame=None,
            prompt=None,
            downloads=None,
            output=None,
            timeout=5,
            model_label=None,
            aspect_label=None,
            max_credits=None,
        )
    assert fixture.state == "composer"
    assert not any(name == "upload_file" for name, _ in fixture.actions)
