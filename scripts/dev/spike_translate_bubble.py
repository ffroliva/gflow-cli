"""Spike (#1695): which launch switch keeps Chrome's Translate bubble from opening.

$0, no Flow account. Each arm launches system Chrome headed and off-screen through
Playwright (as gflow's generation launch does) on a fresh temporary profile whose
Chrome UI language is forced to a non-English locale through ``Local State``
(``intl.app_locale``), loads an English page from 127.0.0.1, and lists the visible
on-screen top-level windows owned by this script's Chrome processes. The Translate
bubble is a detached ``Chrome_WidgetWin_1`` window; the main window sits at
-30000,-30000.

Usage (Windows only):  uv run python scripts/dev/spike_translate_bubble.py [--ui zh-CN]

The baseline arm is the positive control: it must show the bubble, or the other
arms prove nothing.
"""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import ctypes.wintypes as wt
import http.server
import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

from playwright.async_api import async_playwright

from gflow_cli.browser_manager import disable_features_args, window_position_args
from gflow_cli.config import BrowserEngine

# The script launches plain Playwright, so it reads that driver's list, whatever engine is set.
_FEATURES = disable_features_args(BrowserEngine.PLAYWRIGHT)

_TEXT = {
    "en": "The quick brown fox jumps over the lazy dog while the weather stays warm and "
    "the river keeps flowing through the green valley near the old town.",
    "pt": "A raposa marrom salta sobre o cachorro preguiçoso enquanto o tempo continua quente e "
    "o rio segue correndo pelo vale verde perto da cidade antiga.",
}


def _page(lang: str) -> bytes:
    return (
        f"<!doctype html><html lang='{lang}'><head><meta charset='utf-8'><title>Page {lang}"
        f"</title></head><body>{('<p>' + _TEXT[lang] + '</p>') * 40}</body></html>"
    ).encode()


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 - stdlib name
        lang = self.path.strip("/") or "en"
        if lang not in _TEXT:  # favicon.ico and the like
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Language", lang)
        self.end_headers()
        self.wfile.write(_page(lang))

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib name
        return


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD),
        ("cntUsage", wt.DWORD),
        ("th32ProcessID", wt.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wt.DWORD),
        ("cntThreads", wt.DWORD),
        ("th32ParentProcessID", wt.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wt.DWORD),
        ("szExeFile", wt.WCHAR * 260),
    ]


def _descendant_pids(root: int) -> set[int]:
    k32 = ctypes.windll.kernel32
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)
    entry = _PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(entry)
    parent: dict[int, int] = {}
    ok = k32.Process32FirstW(snap, ctypes.byref(entry))
    while ok:
        parent[entry.th32ProcessID] = entry.th32ParentProcessID
        ok = k32.Process32NextW(snap, ctypes.byref(entry))
    k32.CloseHandle(snap)
    found = {root}
    grew = True
    while grew:
        grew = False
        for pid, ppid in parent.items():
            if ppid in found and pid not in found:
                found.add(pid)
                grew = True
    return found - {root}


def _visible_windows(pids: set[int]) -> list[dict[str, Any]]:
    u32 = ctypes.windll.user32
    out: list[dict[str, Any]] = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def _cb(hwnd: int, _: int) -> bool:
        pid = wt.DWORD()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value not in pids or not u32.IsWindowVisible(hwnd):
            return True
        rect = wt.RECT()
        u32.GetWindowRect(hwnd, ctypes.byref(rect))
        cls = ctypes.create_unicode_buffer(256)
        u32.GetClassNameW(hwnd, cls, 256)
        title = ctypes.create_unicode_buffer(256)
        u32.GetWindowTextW(hwnd, title, 256)
        out.append(
            {
                "class": cls.value,
                "title": title.value,
                "rect": (rect.left, rect.top, rect.right, rect.bottom),
                "on_screen": rect.left > -10000 and rect.top > -10000,
            }
        )
        return True

    u32.EnumWindows(_cb, 0)
    return out


def _seed_profile(root: Path, ui: str, translate_enabled: bool | None) -> None:
    (root / "Default").mkdir(parents=True)
    (root / "Local State").write_text(json.dumps({"intl": {"app_locale": ui}}), "utf-8")
    if translate_enabled is not None:
        prefs = {"translate": {"enabled": translate_enabled}}
        (root / "Default" / "Preferences").write_text(json.dumps(prefs), "utf-8")


async def _observe(profile: Path, url: str, extra: list[str]) -> dict[str, Any]:
    """One headed off-screen launch on ``profile``; the on-screen windows it opened."""
    async with async_playwright() as pw:
        ctx = await pw.chromium.launch_persistent_context(
            str(profile),
            headless=False,
            channel="chrome",
            locale="en-US",
            extra_http_headers={"Accept-Language": "en-US,en;q=0.9"},
            ignore_default_args=["--enable-automation", "--no-sandbox"],
            args=[
                "--password-store=basic",
                "--disable-blink-features=AutomationControlled",
                "--disable-dev-shm-usage",
                *window_position_args("-30000,-30000"),
                *_FEATURES,
                *extra,
            ],
        )
        try:
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            await page.goto(url)
            await asyncio.sleep(6)
            ui_lang = await page.evaluate("navigator.language")
            wins = _visible_windows(_descendant_pids(os.getpid()))
        finally:
            await ctx.close()
    prefs_file = profile / "Default" / "Preferences"
    prefs = json.loads(prefs_file.read_text("utf-8")) if prefs_file.exists() else {}
    on_screen = [w["title"] for w in wins if w["on_screen"]]
    return {
        "url": url,
        "navigator.language": ui_lang,
        "popup": bool(on_screen),
        "translate_pref_after_exit": prefs.get("translate"),
        "pref_keys_after_exit": len(prefs),
        "windows": on_screen,
    }


def _patch_existing(profile: Path) -> None:
    """Merge translate.enabled=false into a Preferences file Chrome already wrote."""
    prefs_file = profile / "Default" / "Preferences"
    data = json.loads(prefs_file.read_text("utf-8"))
    data.setdefault("translate", {})["enabled"] = False
    prefs_file.write_text(json.dumps(data), "utf-8")


async def _arm(
    name: str, url: str, ui: str, extra: list[str], pref: bool | None, existing: bool = False
) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="gflow-spike-1695-") as tmp:
        profile = Path(tmp) / "profile"
        _seed_profile(profile, ui, pref)
        result: dict[str, Any] = {"arm": name}
        if existing:
            result["first_run (unpatched control)"] = await _observe(profile, url, extra)
            _patch_existing(profile)
        result |= await _observe(profile, url, extra)
    return result


async def _main(ui: str) -> None:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}/"
    arms: list[tuple[str, str, list[str], bool | None, bool]] = [
        ("baseline (positive control)", "en", [], None, False),
        ("--lang=en-US", "en", ["--lang=en-US"], None, False),
        ("Preferences translate.enabled=false", "en", [], False, False),
        ("pt page, baseline (control)", "pt", [], None, False),
        ("pt page, --lang=en-US", "pt", ["--lang=en-US"], None, False),
        ("pt page, Preferences translate.enabled=false", "pt", [], False, False),
        ("existing profile, merged pref before 2nd launch", "en", [], None, True),
        ("--disable-translate", "en", ["--disable-translate"], None, False),
    ]
    if _FEATURES:  # empty when the driver bundle cannot be read; then there is no switch to extend
        arms.append(
            (
                "--disable-features += TranslateUI,TranslateRanker (one switch, last wins)",
                "en",
                [_FEATURES[-1] + ",TranslateUI,TranslateRanker"],
                None,
                False,
            )
        )
    arms.append(("baseline again (control holds)", "en", [], None, False))
    try:
        for name, lang, extra, pref, existing in arms:
            result = await _arm(name, base + lang, ui, extra, pref, existing)
            print(json.dumps(result, ensure_ascii=False))
    finally:
        server.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ui", default="zh-CN", help="Chrome UI locale to force")
    asyncio.run(_main(parser.parse_args().ui))
