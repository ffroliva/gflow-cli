"""Tests for ``scripts/dev/spike_sidenav_collapsed_rename.py`` (#2145)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_DEV = Path(__file__).resolve().parents[2] / "scripts" / "dev"
if str(_DEV) not in sys.path:
    sys.path.insert(0, str(_DEV))

import spike_sidenav_collapsed_rename as spike  # noqa: E402


class _FakeLocator:
    def __init__(self, page: _FakePage, sel: str) -> None:
        self._page, self._sel = page, sel
        self.first = self

    async def count(self) -> int:
        if not self._page.collapsed:
            return 0
        return 1

    async def is_visible(self) -> bool:
        return self._page.collapsed

    async def click(self, **_: Any) -> None:
        if not self._page.collapsed:
            raise TimeoutError("Locator.click: Timeout 10000ms exceeded (rail already open)")
        self._page.clicks.append(self._sel)
        self._page.collapsed = False


class _FakePage:
    def __init__(self) -> None:
        self.flag: str | None = "false"
        self.collapsed = False
        self.clicks: list[str] = []

    async def wait_for_timeout(self, _ms: int) -> None:
        return None

    async def reload(self, **_: Any) -> None:
        self.collapsed = self.flag == "true"

    async def evaluate(self, js: str) -> Any:
        if "localStorage.getItem" in js and "document.querySelectorAll" not in js:
            return self.flag
        if "localStorage.setItem" in js:
            self.flag = "true" if "'true'" in js else "false"
            return None
        if "localStorage.removeItem" in js:
            self.flag = None
            return None
        return {
            "flag": self.flag,
            "inputs": 0 if self.collapsed else 1,
            "inputs_visible": 0 if self.collapsed else 1,
            "header_collapsed": 1 if self.collapsed else 0,
            "ligatures": [{"lig": "left_panel_open", "visible": True}] if self.collapsed else [],
        }

    def locator(self, sel: str) -> _FakeLocator:
        return _FakeLocator(self, sel)


async def test_step4_tolerates_rail_already_opened_by_shipped_rename(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """When step 3's shipped rename already expanded the rail, step 4 must not time out
    uncaught; it records the already-open state and still writes the JSON capture."""
    page = _FakePage()
    out_file = tmp_path / "capture.json"

    class _FakeClient:
        def __init__(self, **_: Any) -> None:
            self._page = page

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *_: Any) -> None:
            return None

        async def create_project(self, *, title: str) -> Any:
            return SimpleNamespace(project_id="11111111-1111-4111-8111-111111111111", title=title)

    async def _fake_rename(p: _FakePage, _pid: str, title: str, **_: Any) -> str:
        # Shipped rename opens the collapsed rail itself (#2145).
        p.collapsed = False
        p.flag = "false"
        return title

    from gflow_cli.api.transports import migrated_composer

    monkeypatch.setattr(sys, "argv", ["spike_sidenav_collapsed_rename.py", "--profile", "p"])
    monkeypatch.setattr(spike, "resolve_profile_dir", lambda _name: tmp_path)
    monkeypatch.setattr(spike, "default_out_path", lambda _stem: out_file)
    monkeypatch.setattr(spike, "FlowApiClient", _FakeClient)
    monkeypatch.setattr(migrated_composer, "rename_project", _fake_rename)

    await spike.main()

    assert out_file.exists(), "JSON capture was not written"
    captured = json.loads(out_file.read_text(encoding="utf-8"))
    assert captured["rename"]["ok"] is True
    assert captured["after_click"]["already_open"] is True
    assert page.clicks == []
