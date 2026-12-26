"""Guard: the existing-Chrome commands drive the user's already-open browser over CDP.

These commands exist so generation runs inside a profile the user already logged in
(regular Chrome, or an anti-detect browser such as AdsPower). That only holds if they
attach to the live tab over CDP and never fall back to gflow's own-profile engine --
which would launch gflow's own browser, go headless, or send the direct wire, bypassing
the profile's session, proxy and fingerprint.

This test fails the moment such a fallback is introduced, so the promise cannot rot
silently.
"""

from __future__ import annotations

from pathlib import Path

import gflow_cli

_PKG = Path(gflow_cli.__file__).parent

#: Command modules that must only drive an existing browser over CDP.
_EXISTING_CHROME_MODULES = (
    "cli_existing_chrome.py",
    "cli_chrome_image.py",
    "cli_chrome_i2v.py",
    "cli_chrome_batch.py",
    "cli_chrome_session.py",
    "cli_chrome_manager.py",
    "chrome_manager.py",
    "chrome_google_accounts.py",
    "cli_chrome_accounts.py",
)

#: Tokens that would mean generation left the user's live tab for gflow's own browser
#: or the direct wire -- each breaks the logged-in profile's session/proxy/fingerprint.
_FORBIDDEN = (
    "FlowApiClient",
    "direct_http",
    "browser_manager",
    "build_rpc_body",
    "aisandbox-pa",
    "launch_persistent",
    ".launch(",
    "headless",
)


def _source(name: str) -> str:
    return (_PKG / name).read_text(encoding="utf-8")


def test_existing_chrome_modules_are_present() -> None:
    for name in _EXISTING_CHROME_MODULES:
        assert (_PKG / name).is_file(), f"missing existing-Chrome module {name}"


def test_existing_chrome_never_uses_own_profile_engine() -> None:
    offenders = {
        name: hits
        for name in _EXISTING_CHROME_MODULES
        for hits in [[tok for tok in _FORBIDDEN if tok in _source(name)]]
        if hits
    }
    assert not offenders, (
        "existing-Chrome commands must stay on the live tab over CDP; "
        f"own-profile/headless/direct-wire tokens found: {offenders}"
    )


#: The in-tab RPC path reuses gflow's pure wire helpers, but every network call must leave
#: from the user's browser: no gflow HTTP client, no browser of gflow's own, and no
#: Playwright-side request (sent off the profile's proxy).
_RPC_FORBIDDEN = ("httpx", "launch_persistent", ".launch(", "headless", "page.request")


def test_rpc_image_and_video_paths_stay_in_the_users_browser() -> None:
    for name in (
        "chrome_rpc_image.py",
        "chrome_rpc_video_cli.py",
        "api/transports/migrated_tab_image.py",
        "api/transports/migrated_tab_video.py",
    ):
        hits = [tok for tok in _RPC_FORBIDDEN if tok in _source(name)]
        assert not hits, f"{name} must send everything from the tab; found: {hits}"
    assert "connect_over_cdp" in _source("chrome_rpc_image.py")


def test_existing_chrome_drives_over_cdp() -> None:
    for name in _EXISTING_CHROME_MODULES:
        src = _source(name)
        # A thin CLI wrapper may delegate to a sibling module that holds the CDP client.
        drives_cdp = (
            "chrome_devtools_mcp" in src or "connect_over_cdp" in src or "chrome_manager" in src
        )
        assert drives_cdp, (
            f"{name} must drive the browser over CDP (chrome_devtools_mcp / connect_over_cdp)"
        )
