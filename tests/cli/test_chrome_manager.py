"""Local manager keeps account, project and generation bound together."""

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from gflow_cli.chrome_manager import (
    ManagerState,
    OpenProject,
    create_manager,
    discover_home_accounts,
    discover_projects,
    visible_credit_balance,
    visible_home_account,
    visible_home_projects,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Available credits: 1,200", 1200),
        ("50 AI credits", 50),
        ("10 credits", None),
        ("Credits remaining\n42", 42),
        ("Credit balance: 3\nCredit balance: 4", None),
    ],
)
def test_only_unambiguous_visible_balances(text: str, expected: int | None) -> None:
    assert visible_credit_balance(text) == expected


def test_home_account_requires_one_visible_google_account_button() -> None:
    tree = {"children": [{"role": "button", "name": "Google Account: Owner (one@example.com)"}]}
    assert visible_home_account(tree) == "one@example.com"
    tree["children"].append({"role": "button", "name": "Google Account: two@example.com"})
    assert visible_home_account(tree) is None
    assert visible_home_account({"children": [{"role": "link", "name": "one@example.com"}]}) is None


@pytest.mark.asyncio
async def test_home_projects_allow_only_flow_project_urls() -> None:
    project = "https://flow.google.com/project/11111111-1111-4111-8111-111111111111"
    page = SimpleNamespace(
        invoke=AsyncMock(
            return_value={
                "message": (
                    '```json\n[{"url":"' + project + '","title":"Project"},'
                    '{"url":"https://evil.test/project/11111111-1111-4111-8111-111111111111",'
                    '"title":"Wrong"}]\n```'
                )
            }
        )
    )
    assert await visible_home_projects(page) == [(project, "Project")]


@pytest.mark.asyncio
async def test_home_discovery_keeps_account_when_project_list_unreadable() -> None:
    @asynccontextmanager
    async def session():
        yield object()

    tree = {"children": [{"role": "button", "name": "Google Account: Owner (one@example.com)"}]}
    page = SimpleNamespace(snapshot=AsyncMock(return_value=tree))
    with (
        patch("gflow_cli.chrome_manager.chrome_session", session),
        patch(
            "gflow_cli.chrome_manager.call_tool",
            new=AsyncMock(
                return_value={
                    "pages": [
                        {"id": 4, "url": "https://flow.google.com/"},
                        {"id": 5, "url": "https://evil.test/"},
                    ]
                }
            ),
        ),
        patch("gflow_cli.chrome_manager.FlowPage", return_value=page),
        patch(
            "gflow_cli.chrome_manager.visible_home_projects", new=AsyncMock(side_effect=ValueError)
        ),
    ):
        assert await discover_home_accounts() == [
            ("one@example.com", 4, "https://flow.google.com/", None)
        ]


@pytest.mark.asyncio
async def test_failed_refresh_clears_previous_selection() -> None:
    state = ManagerState()
    state.selected = ("old@example.com", "old", 1)
    state.projects = [("old@example.com", "old", 1)]
    with patch("gflow_cli.chrome_manager.discover_projects", new=AsyncMock(side_effect=ValueError)):
        with pytest.raises(Exception) as exc:
            await state.api_refresh()
    assert getattr(exc.value, "status_code", None) == 503
    assert state.selected is None and state.projects == []


@pytest.mark.asyncio
async def test_discovery_keeps_each_tab_and_rejects_duplicate_ids() -> None:
    @asynccontextmanager
    async def session():
        yield object()

    project = "https://flow.google.com/project/11111111-1111-4111-8111-111111111111"
    rows = [
        {"id": 1, "url": project, "title": "First"},
        {"id": 2, "url": project, "title": "Second"},
    ]
    with (
        patch("gflow_cli.chrome_manager.chrome_session", session),
        patch("gflow_cli.chrome_manager.call_tool", new=AsyncMock(return_value={"pages": rows})),
        patch(
            "gflow_cli.chrome_manager.read_account", new=AsyncMock(return_value="one@example.com")
        ),
    ):
        result = await discover_projects()
        assert [row[2:] for row in result] == [(1, "First"), (2, "Second")]
        rows[1]["id"] = 1
        with pytest.raises(ValueError, match="duplicate page IDs"):
            await discover_projects()


@pytest.mark.asyncio
async def test_selection_and_generation_are_bound_to_discovered_project(tmp_path: Path) -> None:
    state = ManagerState()
    project = "https://flow.google.com/project/11111111-1111-4111-8111-111111111111"
    state.projects = [("one@example.com", project, 1), ("two@example.com", project, 2)]
    state.balances = {"one@example.com": 50}
    app = create_manager("secret", 8765, state)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765"
    ) as client:
        assert (await client.get("/api/state")).status_code == 403
        headers = {"X-Gflow-Token": "secret"}
        assert (
            await client.get("/api/state", headers={**headers, "Origin": "https://evil.test"})
        ).status_code == 403
        assert (
            await client.post(
                "/api/select",
                headers=headers,
                json={"account": "bad@example.com", "project": project, "page_id": 1},
            )
        ).status_code == 400
        assert (
            await client.post(
                "/api/select",
                headers=headers,
                json={"account": "one@example.com", "project": project, "page_id": 1},
            )
        ).status_code == 200
        body = {
            "account": "two@example.com",
            "project": project,
            "page_id": 1,
            "prompt": "test",
            "downloads_dir": str(tmp_path),
            "output": str(tmp_path / "out.png"),
            "confirmed": True,
        }
        release = asyncio.Event()

        async def hold(*_args, **_kwargs):
            await release.wait()

        with patch("gflow_cli.chrome_manager.run_image", new=AsyncMock(side_effect=hold)) as render:
            assert (await client.post("/api/image", headers=headers, json=body)).status_code == 400
            body["account"] = "one@example.com"
            body["page_id"] = 2
            assert (await client.post("/api/image", headers=headers, json=body)).status_code == 400
            body["page_id"] = 1
            body["confirmed"] = False
            assert (await client.post("/api/image", headers=headers, json=body)).status_code == 400
            body["confirmed"] = True
            assert (await client.post("/api/image", headers=headers, json=body)).status_code == 200
            assert state.balances["one@example.com"] is None
            assert (
                await client.post(
                    "/api/select",
                    headers=headers,
                    json={"account": "two@example.com", "project": project, "page_id": 2},
                )
            ).status_code == 409
            assert state.task is not None
            release.set()
            await state.task
            render.assert_awaited_once()
            assert render.await_args.args[:3] == (project, 1, "one@example.com")
            assert state.job["status"] == "done"


@pytest.mark.asyncio
async def test_refresh_invalidates_disappeared_selection() -> None:
    state = ManagerState()
    state.selected = ("old@example.com", "old", 1)
    with (
        patch("gflow_cli.chrome_manager.discover_projects", new=AsyncMock(return_value=[])),
        patch("gflow_cli.chrome_manager.discover_home_accounts", new=AsyncMock(return_value=[])),
        patch(
            "gflow_cli.chrome_manager.discover_google_accounts",
            new=AsyncMock(return_value=([], False)),
        ),
    ):
        await state.refresh()
    assert state.selected is None


@pytest.mark.asyncio
async def test_refresh_checks_another_project_if_first_balance_is_unavailable() -> None:
    state = ManagerState()
    rows = [("one@example.com", "first", 1, "First"), ("one@example.com", "second", 2, "Second")]
    with (
        patch("gflow_cli.chrome_manager.discover_projects", new=AsyncMock(return_value=rows)),
        patch(
            "gflow_cli.chrome_manager.discover_google_accounts",
            new=AsyncMock(return_value=(["third@example.com"], False)),
        ),
        patch(
            "gflow_cli.chrome_manager.discover_home_accounts",
            new=AsyncMock(
                return_value=[
                    (
                        "other@example.com",
                        3,
                        "https://flow.google.com/",
                        [("project-url", "Project")],
                    )
                ]
            ),
        ),
        patch(
            "gflow_cli.chrome_manager.account_balance",
            new=AsyncMock(side_effect=[ValueError(), 50]),
        ),
    ):
        await state.refresh()
    assert state.balances["one@example.com"] == 50
    assert state.titles[2] == "Second"
    result = await state.api_state()
    assert [a["account"] for a in result["accounts"]] == [
        "one@example.com",
        "other@example.com",
        "third@example.com",
    ]
    assert result["accounts"][1]["credits"] is None
    assert result["accounts"][2]["flow_visible"] is False
    assert result["home_projects"][0]["account"] == "other@example.com"


@pytest.mark.asyncio
async def test_open_project_requires_matching_account_and_visible_link() -> None:
    @asynccontextmanager
    async def session():
        yield object()

    state = ManagerState()
    home = "https://flow.google.com/"
    project = "https://flow.google.com/project/11111111-1111-4111-8111-111111111111"
    state.home_projects = [("one@example.com", 9, home, project, "Project")]
    request = OpenProject(account="one@example.com", home_url=home, page_id=9, project=project)
    page = SimpleNamespace(snapshot=AsyncMock(return_value={}), invoke=AsyncMock())
    with (
        patch("gflow_cli.chrome_manager.chrome_session", session),
        patch("gflow_cli.chrome_manager.FlowPage", return_value=page),
        patch("gflow_cli.chrome_manager.visible_home_account", return_value="other@example.com"),
        patch(
            "gflow_cli.chrome_manager.visible_home_projects",
            new=AsyncMock(return_value=[(project, "Project")]),
        ),
    ):
        with pytest.raises(Exception) as exc:
            await state.api_open_project(request)
        assert getattr(exc.value, "status_code", None) == 409
        page.invoke.assert_not_awaited()

    with (
        patch("gflow_cli.chrome_manager.chrome_session", session),
        patch("gflow_cli.chrome_manager.FlowPage", return_value=page),
        patch("gflow_cli.chrome_manager.visible_home_account", return_value="one@example.com"),
        patch("gflow_cli.chrome_manager.visible_home_projects", new=AsyncMock(return_value=[])),
    ):
        with pytest.raises(Exception) as exc:
            await state.api_open_project(request)
        assert getattr(exc.value, "status_code", None) == 409
        page.invoke.assert_not_awaited()

    with (
        patch("gflow_cli.chrome_manager.chrome_session", session),
        patch("gflow_cli.chrome_manager.FlowPage", return_value=page),
        patch("gflow_cli.chrome_manager.visible_home_account", return_value="one@example.com"),
        patch(
            "gflow_cli.chrome_manager.visible_home_projects",
            new=AsyncMock(return_value=[(project, "Project")]),
        ),
        patch(
            "gflow_cli.chrome_manager.read_account", new=AsyncMock(return_value="one@example.com")
        ),
    ):
        assert await state.api_open_project(request) == {"status": "ok"}
        page.invoke.assert_awaited_once_with(
            "navigate_page", type="url", url=project, timeout=30000
        )
        assert state.home_projects == []


@pytest.mark.asyncio
async def test_lifespan_reuses_and_releases_the_approved_connection() -> None:
    events = []

    @asynccontextmanager
    async def persistent():
        events.append("open")
        try:
            yield
        finally:
            events.append("close")

    @asynccontextmanager
    async def session():
        yield object()

    with (
        patch("gflow_cli.chrome_manager.persistent_chrome_session", persistent),
        patch("gflow_cli.chrome_manager.chrome_session", session),
        patch("gflow_cli.chrome_manager.call_tool", new_callable=AsyncMock) as call,
    ):
        app = create_manager("secret", 8765)
        async with app.router.lifespan_context(app):
            assert events == ["open"]
        assert events == ["open", "close"]
        assert call.await_args.args[1] == "list_pages"


@pytest.mark.skipif(not hasattr(asyncio, "start_unix_server"), reason="Unix profile socket")
async def test_profile_inventory_is_display_only(monkeypatch: pytest.MonkeyPatch) -> None:
    import json
    import tempfile

    from gflow_cli import chrome_profiles

    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        path = Path(directory) / "profiles.sock"
        monkeypatch.setattr(chrome_profiles, "SOCKET", path)
        state = ManagerState()
        assert (await state.api_state())["chrome_profiles"] is None
        profiles = [
            {"id": "w-1", "profile": "A", "email": "primary@example.test", "busy": True},
            {"id": "w-2", "profile": "A", "email": "", "busy": False},
        ]

        async def serve(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            writer.write(json.dumps(profiles).encode())
            await writer.drain()
            writer.close()

        async with await asyncio.start_unix_server(serve, path=path):
            data = await state.api_state()
            assert data["chrome_profiles"] == profiles
            assert data["accounts"] == data["projects"] == []
            assert data["selected"] is None
            profiles.append(profiles[0])
            assert (await state.api_state())["chrome_profiles"] is None
            profiles.pop()
            profiles[0]["email"] = "invalid"
            assert (await state.api_state())["chrome_profiles"] is None
            path.parent.chmod(0o755)
            assert (await state.api_state())["chrome_profiles"] is None
