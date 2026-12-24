"""Owner-controlled local dashboard for open Flow project tabs."""

from __future__ import annotations

import asyncio
import json
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from gflow_cli.chrome_devtools_mcp import call_tool, chrome_session, persistent_chrome_session
from gflow_cli.chrome_google_accounts import discover_google_accounts
from gflow_cli.chrome_profiles import active_profiles
from gflow_cli.cli_chrome_accounts import read_account
from gflow_cli.cli_chrome_i2v import FlowPage, nodes, unique_node
from gflow_cli.cli_chrome_image import run_image

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}


def visible_credit_balance(text: str) -> int | None:
    """Accept only one explicitly labelled balance, never a generation quote."""
    found = re.findall(
        r"(?im)^\s*(?:available\s+credits|credits\s+(?:available|remaining)|"
        r"credit\s+balance|credits\s+balance)\s*[:\-]?\s*(\d[\d,]*)\s*$",
        text,
    )
    found += re.findall(r"(?im)^\s*(\d[\d,]*)\s+AI\s+credits\s*$", text)
    return int(found[0].replace(",", "")) if len(found) == 1 else None


def visible_home_account(tree: dict[str, Any]) -> str | None:
    """Use only the account displayed in the Flow home page's Google Account button."""
    buttons = [
        node
        for node in nodes(tree)
        if node.get("role") == "button"
        and isinstance(node.get("name"), str)
        and str(node["name"]).casefold().startswith("google account")
    ]
    if len(buttons) != 1:
        return None
    emails = re.findall(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", str(buttons[0]["name"]))
    return emails[0] if len(emails) == 1 else None


async def visible_home_projects(page: FlowPage) -> list[tuple[str, str]]:
    """Read visible Flow project links; never use private network endpoints."""
    result: object = await page.invoke(
        "evaluate_script",
        function="""() => [...document.querySelectorAll('a[href]')]
          .filter(a => a.getClientRects().length && a.checkVisibility({checkOpacity: true,
             checkVisibilityCSS: true}) && new URL(a.href).origin === location.origin
             && /^\\/project\\/[0-9a-f-]{36}$/i.test(new URL(a.href).pathname))
          .map(a => ({url: new URL(a.href).origin + new URL(a.href).pathname,
                      title: (a.innerText || a.getAttribute('aria-label') || '')
                        .trim().slice(0, 200)}))""",
        waitForStableDom=False,
    )
    message: object = (
        cast("dict[str, Any]", result).get("message") if isinstance(result, dict) else None
    )
    match = re.search(r"```json\s*(.*?)\s*```", message, re.S) if isinstance(message, str) else None
    raw: object = json.loads(match.group(1)) if match else None
    if not isinstance(raw, list):
        raise ValueError("Flow did not return visible project links.")
    projects: list[tuple[str, str]] = []
    for entry in cast("list[object]", raw):
        if not isinstance(entry, dict):
            continue
        row = cast("dict[str, Any]", entry)
        url, title = row.get("url"), row.get("title")
        if isinstance(url, str) and re.fullmatch(
            r"https://flow\.google\.com/project/[0-9a-fA-F-]{36}", url
        ):
            item = (url, title if isinstance(title, str) else "")
            if not any(existing[0] == url for existing in projects):
                projects.append(item)
    return projects


async def discover_home_accounts() -> list[
    tuple[str | None, int, str, list[tuple[str, str]] | None]
]:
    """Read visible identities on open Flow home tabs without changing the tabs."""
    found: list[tuple[str | None, int, str, list[tuple[str, str]] | None]] = []
    async with chrome_session() as session:
        result: object = await asyncio.wait_for(call_tool(session, "list_pages", {}), 15)
        raw: object = (
            cast("dict[str, Any]", result).get("pages") if isinstance(result, dict) else None
        )
        if not isinstance(raw, list):
            raise ValueError("Chrome did not return its page list.")
        for item in cast("list[object]", raw):
            if not isinstance(item, dict):
                continue
            row = cast("dict[str, Any]", item)
            page_id, url = row.get("id"), row.get("url")
            if not isinstance(page_id, int) or url not in (
                "https://flow.google.com",
                "https://flow.google.com/",
            ):
                continue
            page = FlowPage(session, page_id, url)
            try:
                tree = await asyncio.wait_for(page.snapshot(), 10)
                account = visible_home_account(tree)
            except (ValueError, KeyError, TimeoutError):
                account = None
            try:
                projects = (
                    await asyncio.wait_for(visible_home_projects(page), 10) if account else None
                )
            except (ValueError, KeyError, TimeoutError):
                projects = None
            found.append((account, page_id, url, projects))
    return found


async def discover_projects() -> list[tuple[str | None, str, int, str]]:
    """Keep the page ID so duplicate project tabs remain individually selectable."""
    projects: list[tuple[str | None, str, int, str]] = []
    seen: set[int] = set()
    async with chrome_session() as session:
        listing: object = await call_tool(session, "list_pages", {})
        raw: object = (
            cast("dict[str, Any]", listing).get("pages") if isinstance(listing, dict) else None
        )
        if not isinstance(raw, list):
            raise ValueError("Chrome did not return its page list.")
        for item in cast("list[object]", raw):
            if not isinstance(item, dict):
                continue
            row = cast("dict[str, Any]", item)
            page_id, url = row.get("id"), row.get("url")
            if not isinstance(page_id, int) or not isinstance(url, str):
                continue
            if not re.fullmatch(r"https://flow\.google\.com/project/[0-9a-fA-F-]{36}", url):
                continue
            if page_id in seen:
                raise ValueError("Chrome returned duplicate page IDs.")
            seen.add(page_id)
            try:
                account = await read_account(FlowPage(session, page_id, url))
            except (ValueError, KeyError):
                account = None
            title: object = row.get("title")
            projects.append((account, url, page_id, title if isinstance(title, str) else ""))
    return projects


async def account_balance(account: str, url: str, page_id: int | None = None) -> int | None:
    """Read only text visible in the selected project's own account panel."""
    async with chrome_session() as session:
        page = FlowPage(session, page_id, url)
        tree = await page.snapshot()
        opened = False
        try:
            if not any(n.get("name") == "Close account panel" for n in nodes(tree)):
                await page.click(tree, "button", "Account details")
                opened = True
                tree = await page.snapshot()
            close = unique_node(tree, "button", "Close account panel")
            result = await page.invoke(
                "evaluate_script",
                args=[close],
                function="(close) => close.closest('flow-account-panel')?.innerText || ''",
                dialogAction="dismiss",
                waitForStableDom=False,
            )
            message: object = (
                cast("dict[str, Any]", result).get("message") if isinstance(result, dict) else None
            )
            match = (
                re.search(r"```json\s*(.*?)\s*```", message, re.S)
                if isinstance(message, str)
                else None
            )
            panel = json.loads(match.group(1)) if match else None
            if not isinstance(panel, str):
                return None
            emails = re.findall(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", panel)
            if len(emails) != 1 or emails[0].casefold() != account.casefold():
                return None
            return visible_credit_balance(panel)
        finally:
            if opened:
                tree = await page.snapshot()
                await page.click(tree, "button", "Close account panel")


class Selection(BaseModel):
    account: str
    project: str
    page_id: int


class ImageRequest(Selection):
    prompt: str
    downloads_dir: str
    output: str
    confirmed: bool = False


class OpenProject(BaseModel):
    account: str
    home_url: str
    page_id: int
    project: str


class ManagerState:
    def __init__(self) -> None:
        self.projects: list[tuple[str | None, str, int]] = []
        self.titles: dict[int, str] = {}
        self.home_accounts: list[tuple[str | None, int]] = []
        self.google_accounts: list[str] = []
        self.google_incomplete = False
        self.home_projects: list[tuple[str, int, str, str, str]] = []
        self.unreadable_home_projects = 0
        self.balances: dict[str, int | None] = {}
        self.selected: tuple[str, str, int] | None = None
        self.job: dict[str, str] = {"status": "idle", "message": ""}
        self.lock = asyncio.Lock()
        self.task: asyncio.Task[None] | None = None

    def busy(self) -> bool:
        return self.lock.locked() or bool(self.task and not self.task.done())

    async def refresh(self) -> None:
        async with self.lock:
            rows = await asyncio.wait_for(discover_projects(), 45)
            homes = await asyncio.wait_for(discover_home_accounts(), 45)
            try:
                google_accounts, google_incomplete = await asyncio.wait_for(
                    discover_google_accounts(), 45
                )
            except Exception:
                google_accounts, google_incomplete = [], True
            self.google_accounts = google_accounts
            self.google_incomplete = google_incomplete
            self.projects = [(account, url, page_id) for account, url, page_id, _ in rows]
            self.home_accounts = [(account, page_id) for account, page_id, _, _ in homes]
            self.unreadable_home_projects = sum(
                bool(account) and projects is None for account, _, _, projects in homes
            )
            self.home_projects = [
                (account, page_id, home_url, project, title)
                for account, page_id, home_url, projects in homes
                if account and projects is not None
                for project, title in projects
            ]
            self.titles = {page_id: title for _, _, page_id, title in rows}
            if self.selected not in self.projects:
                self.selected = None
            self.balances = {}
            for account, url, page_id, _ in rows:
                if account and self.balances.get(account.casefold()) is None:
                    try:
                        self.balances[account.casefold()] = await account_balance(
                            account, url, page_id
                        )
                    except (ValueError, KeyError, TimeoutError):
                        self.balances[account.casefold()] = None

    def select(self, selection: Selection) -> None:
        pair = (selection.account, selection.project, selection.page_id)
        if pair not in self.projects:
            raise ValueError("Dự án hoặc tài khoản không còn trong danh sách. Hãy làm mới.")
        self.selected = pair

    async def api_state(self) -> dict[str, Any]:
        names = {account.casefold(): account for account, _, _ in self.projects if account}
        for account, _ in self.home_accounts:
            if account:
                names.setdefault(account.casefold(), account)
        flow_names = set(names)
        for account in self.google_accounts:
            names.setdefault(account.casefold(), account)
        return {
            "chrome_profiles": await active_profiles(),
            "accounts": [
                {
                    "account": name,
                    "credits": self.balances.get(key),
                    "flow_visible": key in flow_names,
                    "projects": sum(
                        1
                        for account, _, _ in self.projects
                        if account and account.casefold() == key
                    ),
                }
                for key, name in sorted(names.items())
            ],
            "unidentified_home_tabs": sum(account is None for account, _ in self.home_accounts),
            "google_discovery_incomplete": self.google_incomplete,
            "unreadable_home_projects": self.unreadable_home_projects,
            "home_projects": [
                {"account": a, "page_id": i, "home_url": h, "project": p, "title": t}
                for a, i, h, p, t in self.home_projects
            ],
            "projects": [
                {
                    "account": a,
                    "project": u,
                    "page_id": i,
                    "title": self.titles.get(i, ""),
                    "credits": self.balances.get(a.casefold() if a else ""),
                }
                for a, u, i in self.projects
            ],
            "selected": self.selected,
            "job": self.job,
        }

    async def api_refresh(self) -> dict[str, str]:
        if self.busy():
            raise HTTPException(409, "Đang có thao tác. Hãy chờ hoàn tất.")
        try:
            await self.refresh()
        except Exception as exc:
            self.projects = []
            self.home_accounts = []
            self.google_accounts = []
            self.google_incomplete = True
            self.home_projects = []
            self.titles = {}
            self.balances = {}
            self.selected = None
            raise HTTPException(503, "Không đọc được tab Flow. Kiểm tra kết nối Chrome.") from exc
        return {"status": "ok"}

    async def api_select(self, selection: Selection) -> dict[str, str]:
        if self.busy():
            raise HTTPException(409, "Không thể đổi dự án khi đang chạy.")
        try:
            self.select(selection)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"status": "ok"}

    async def api_open_project(self, request: OpenProject) -> dict[str, str]:
        if self.busy():
            raise HTTPException(409, "Đang có thao tác. Hãy chờ hoàn tất.")
        expected = (request.account, request.page_id, request.home_url, request.project)
        if not any(row[:4] == expected for row in self.home_projects):
            raise HTTPException(400, "Dự án không còn trong danh sách. Hãy làm mới.")
        async with self.lock:
            try:
                async with chrome_session() as session:
                    page = FlowPage(session, request.page_id, request.home_url)
                    account = visible_home_account(await page.snapshot())
                    if not account or account.casefold() != request.account.casefold():
                        raise ValueError("Tài khoản trên tab Flow đã thay đổi.")
                    links = await visible_home_projects(page)
                    if request.project not in {url for url, _ in links}:
                        raise ValueError("Dự án không còn hiển thị trên trang chủ Flow.")
                    self.selected = None
                    try:
                        await page.invoke(
                            "navigate_page", type="url", url=request.project, timeout=30000
                        )
                    finally:
                        self.home_projects = [
                            row for row in self.home_projects if row[1] != request.page_id
                        ]
                        self.home_accounts = [
                            row for row in self.home_accounts if row[1] != request.page_id
                        ]
                    project_page = FlowPage(session, request.page_id, request.project)
                    actual = await read_account(project_page)
                    if actual.casefold() != request.account.casefold():
                        raise ValueError("Tài khoản trên dự án không khớp.")
            except Exception as exc:
                raise HTTPException(
                    409, "Không thể xác minh dự án. Hãy kiểm tra tab Flow và làm mới."
                ) from exc
        return {"status": "ok"}

    async def generate(self, request: ImageRequest) -> None:
        async with self.lock:
            try:
                await run_image(
                    request.project,
                    request.page_id,
                    request.account,
                    check=False,
                    prompt=request.prompt,
                    downloads=Path(request.downloads_dir),
                    output=Path(request.output),
                    timeout=600,
                )
                self.job = {"status": "done", "message": f"Đã lưu ảnh: {request.output}"}
            except Exception as exc:
                self.job = {"status": "error", "message": str(exc)}


def start_image(state: ManagerState, request: ImageRequest) -> dict[str, str]:
    if state.busy():
        raise HTTPException(409, "Đang có tác vụ chạy.")
    if not request.confirmed or state.selected != (
        request.account,
        request.project,
        request.page_id,
    ):
        raise HTTPException(400, "Hãy xác nhận đúng tài khoản và dự án đang chọn.")
    output, downloads = Path(request.output), Path(request.downloads_dir)
    if (
        not request.prompt.strip()
        or not downloads.is_dir()
        or os.path.lexists(output)
        or not output.parent.is_dir()
        or output.suffix.lower() not in _IMAGE_SUFFIXES
    ):
        raise HTTPException(400, "Kiểm tra prompt, thư mục tải và đường dẫn ảnh mới.")
    state.balances[request.account.casefold()] = None
    state.job = {"status": "running", "message": "Đang tạo ảnh; có thể dùng hạn mức."}
    state.task = asyncio.create_task(state.generate(request))
    return {"status": "running"}


def access_error(request: Request, token: str, port: int) -> str | None:
    if request.headers.get("host") != f"127.0.0.1:{port}":
        return "Invalid host"
    if request.url.path.startswith("/api/"):
        if request.headers.get("origin") not in (None, f"http://127.0.0.1:{port}"):
            return "Invalid origin"
        if request.headers.get("x-gflow-token") != token:
            return "Unauthorized"
    return None


def create_manager(token: str, port: int, state: ManagerState | None = None) -> FastAPI:
    state = state or ManagerState()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
        async with persistent_chrome_session():
            async with chrome_session() as session:
                await call_tool(session, "list_pages", {})
            try:
                yield
            finally:
                if state.task and not state.task.done():
                    state.task.cancel()
                    await asyncio.gather(state.task, return_exceptions=True)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def restrict(request: Request, call_next: Any) -> Any:
        error = access_error(request, token, port)
        if error:
            return JSONResponse({"detail": error}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.get("/")
    async def home() -> FileResponse:
        return FileResponse(Path(__file__).with_name("chrome-manager.html"))

    app.add_api_route("/api/state", state.api_state, methods=["GET"])
    app.add_api_route("/api/refresh", state.api_refresh, methods=["POST"])
    app.add_api_route("/api/select", state.api_select, methods=["POST"])
    app.add_api_route("/api/open-project", state.api_open_project, methods=["POST"])

    @app.post("/api/image")
    async def image(request: ImageRequest) -> dict[str, str]:
        return start_image(state, request)

    return app
