"""Chrome discovery and Playwright-channel helpers.

.. note::

   This module previously also shipped a packaged CDP (Chrome DevTools
   Protocol) attach/spawn lifecycle — ``get_or_launch_browser`` /
   ``close_browser`` / lockfile-managed detached Chrome — for research use
   and non-Flow use cases. It was removed 2026-07-19 (see
   ``.superpowers/sdd/cdp-decision.md`` in the
   ``chore/production-readiness-hardening`` history): zero production
   consumers shipped in the wheel, the no-lock attach path would connect to
   *any* Chrome answering on the port (a documented hijack vector), and the
   externally-discoverable CDP debug port this pattern relies on was itself
   rejected by Google's Flow surface on `aisandbox-pa.googleapis.com` in a
   2026-05-12 empirical test. The production transport is
   :class:`gflow_cli.api.transports.ui_automation.UiAutomationTransport`,
   which uses Playwright's internal CDP port (Playwright manages it
   privately, never externally exposed) rather than an externally-exposed
   debug port. CDP-attach as a distinct opt-in transport remains a parked
   backlog idea — see PLAN.md ADR #13 and the "CDP Attach Transport —
   BACKLOG" section — should a future contributor want to revisit it with a
   safe ownership model.

Single responsibility: locate the system Chrome binary and decide which
Playwright ``channel`` (if any) a given profile should launch with.

Public API
----------
is_chrome_available() -> bool
    True if a Google Chrome (or Chromium fallback) binary can be found.

resolved_chrome_binary() -> str | None
    The resolved Chrome binary path, or None. Never raises.

is_playwright_chrome_channel_available() -> bool
    True only if Google Chrome proper sits at one of the paths Playwright's
    ``channel="chrome"`` hard-codes. Stricter than ``is_chrome_available()``,
    which accepts Chromium; ``CHROME_BINARY`` does not satisfy it.

channel_for_profile(profile_dir) -> str | None
    ``"chrome"`` if the profile's strategy marker requests it AND Google
    Chrome proper is available at Playwright's expected paths; else None.

configured_browser_binary() -> str | None
    The browser named by ``CHROME_BINARY``, or None when unset. Raises
    ``ConfigurationError`` when it names something that is not a file.

launch_browser_identity(profile_dir) -> dict[str, str | None]
    The ``channel`` or ``executable_path`` kwarg for a launch; a configured
    binary wins, because ``channel`` cannot express Chromium, Helium, Brave
    or Vivaldi.

chrome_strategy_requested(profile_dir) -> bool
    True if the profile's ``.gflow_browser_strategy`` marker requests
    system Chrome (independent of whether Chrome is actually available).

disable_features_args(engine=None) -> tuple[str, ...]
    One ``--disable-features`` switch merging the launching engine's list with
    gflow's (#1140); empty when that list cannot be read.

ensure_profile_engine_compatible(profile_dir, channel, *, engine=None) -> None
    Raise ``ProfileEngineDowngradeError`` when the bundled Chromium about to
    open ``profile_dir`` is older than the Chromium that last wrote it (#477).

Internal helpers (exported for tests)
--------------------------------------
_find_chrome_binary() -> str
"""

from __future__ import annotations

import asyncio
import functools
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, ParamSpec, TypeVar, cast

import structlog

from gflow_cli.errors import (
    BrowserSandboxUnavailableError,
    ConfigurationError,
    GFlowError,
    ProfileEngineDowngradeError,
    ProfileLockedError,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine

    from gflow_cli.config import BrowserEngine

log = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# Chrome binary detection
# ---------------------------------------------------------------------------


def _find_chrome_binary() -> str:
    """Locate the system Chrome binary.

    Resolution order:
    1. ``CHROME_BINARY`` env var (override)
    2. ``shutil.which("chrome")`` / ``shutil.which("google-chrome")``
    3. Platform-standard install paths (including Chromium as last resort for
       non-Playwright-channel uses such as auth login).

    .. note::
        This function accepts Chromium as a fallback for the auth use-case.
        It must NOT be used to decide whether Playwright's ``channel="chrome"``
        is available — use :func:`is_playwright_chrome_channel_available` for
        that, which checks only the exact paths Playwright hard-codes.

    Raises ``ConfigurationError`` if nothing found.
    """
    # 1. Environment override
    env_override = os.environ.get("CHROME_BINARY")
    if env_override:
        return env_override

    # 2. PATH probe — Google Chrome names first, Chromium last-resort
    for candidate in ("chrome", "google-chrome", "chromium"):
        found = shutil.which(candidate)
        if found:
            return found

    # 3. Platform-specific standard paths
    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA", "")
        platform_paths = [
            Path("C:/Program Files/Google/Chrome/Application/chrome.exe"),
            Path("C:/Program Files (x86)/Google/Chrome/Application/chrome.exe"),
            Path(local_app_data or "") / "Google" / "Chrome" / "Application" / "chrome.exe",
        ]
    elif sys.platform == "darwin":
        platform_paths = [
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
        ]
    else:
        # Linux / other POSIX
        platform_paths = [
            Path("/usr/bin/google-chrome"),
            Path("/usr/bin/chromium"),
            Path("/usr/bin/chromium-browser"),
        ]

    for p in platform_paths:
        if p.exists():
            return str(p)

    msg = (
        "Chrome not found. Install from https://www.google.com/chrome/"
        " or set CHROME_BINARY env var."
    )
    raise ConfigurationError(
        msg,
    )


def is_playwright_chrome_channel_available() -> bool:
    """Return True only when Playwright's ``channel="chrome"`` can find Chrome.

    Playwright's ``launch_persistent_context(channel="chrome")`` looks for
    **Google Chrome proper** at platform-specific hardcoded paths — it does NOT
    accept a plain Chromium binary. This function replicates those paths so
    callers can gate the ``channel="chrome"`` argument on a binary that Playwright
    will actually find, avoiding the misleading
    ``Chromium distribution 'chrome' is not found at /opt/google/chrome/chrome``
    error that occurs when only system Chromium is present.

    ``CHROME_BINARY`` is deliberately **ignored** here, unlike in
    :func:`_find_chrome_binary`: Playwright honours a custom binary only via
    ``executable_path=``, never via ``channel=``. Treating the env var as proof of
    a resolvable channel passed this gate and then failed at launch.
    """
    # Playwright's own resolution paths for channel="chrome". Derived from
    # playwright/_impl/_browser_type.py executables(). channel="chrome" resolves
    # ONLY to these exact Google-Chrome paths — a system Chromium does NOT
    # satisfy it, so we must not list Chromium or distro chrome shims here.
    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA", "")
        chrome_paths: list[Path] = [
            Path("C:/Program Files/Google/Chrome/Application/chrome.exe"),
            Path("C:/Program Files (x86)/Google/Chrome/Application/chrome.exe"),
            Path(local_app_data or "") / "Google" / "Chrome" / "Application" / "chrome.exe",
        ]
    elif sys.platform == "darwin":
        chrome_paths = [
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
        ]
    else:
        # Linux — Playwright resolves channel="chrome" only to this path.
        chrome_paths = [
            Path("/opt/google/chrome/chrome"),
        ]

    return any(p.exists() for p in chrome_paths)


def is_chrome_available() -> bool:
    """Return True if a Google Chrome (or Chromium fallback) binary can be found.

    This is used for the auth login flow. It intentionally accepts Chromium as
    a fallback so the auth browser can open even when only Chromium is
    installed. For deciding whether Playwright's ``channel="chrome"`` can be
    used, call :func:`is_playwright_chrome_channel_available` instead.
    """
    try:
        _find_chrome_binary()
        return True
    except ConfigurationError:
        return False


def resolved_chrome_binary() -> str | None:
    """Return the system Chrome binary path, or ``None`` if Chrome can't be found.

    Public, best-effort wrapper around :func:`_find_chrome_binary` for
    diagnostics/logging callers that treat a missing browser as ``None``.
    Unexpected lookup errors propagate so defects are not misreported as an
    absent browser.
    """
    try:
        return _find_chrome_binary()
    except (ConfigurationError, OSError):
        return None


def chrome_profile_browser_error(profile_dir: Path) -> ConfigurationError:
    """Build the refusal for a Chrome-marked profile without its matching browser."""
    return ConfigurationError(
        detail=(
            f"Profile {profile_dir} uses the chrome strategy, but Google Chrome was not found "
            "at Playwright's expected paths. Refusing to open it with Playwright's bundled "
            "Chromium. Set CHROME_BINARY to the browser that created this profile or restore "
            "Google Chrome."
        ),
        remediation_hint=(
            "Install Google Chrome before opening this profile to avoid a bundled-Chromium "
            "downgrade, or set CHROME_BINARY to the browser that created the profile."
        ),
    )


def window_position_args(position: str) -> list[str]:
    """Chrome args placing the headed generation window (#923); '' keeps Chrome's own.

    Shared by both generation launch sites (``FlowApiClient`` and the standalone
    ``UiAutomationTransport``) so they cannot drift. Login launches stay visible.
    """
    return [f"--window-position={position}"] if position else []


# macOS keeps every window on a display: Chrome clamps ``--window-position=-30000,-30000``
# to the top-left corner, and every launch, new window and ``bring_to_front`` makes Chrome
# the active app. Hiding the app (as Cmd-H does) is what removes it from the screen there.
# This script does that for one process: it returns at once when the position lies on a
# display (the user asked to see the window), otherwise it hides the process whenever it
# is shown, and exits when the process does. The page keeps rendering while hidden
# (Playwright launches Chrome with --disable-backgrounding-occluded-windows).
_MACOS_KEEP_HIDDEN_JS = """ObjC.import('AppKit');
function run(argv) {
  var pid = parseInt(argv[0], 10), x = parseInt(argv[1], 10), y = parseInt(argv[2], 10);
  var screens = $.NSScreen.screens, primaryHeight = screens.objectAtIndex(0).frame.size.height;
  for (var i = 0; i < screens.count; i++) {
    var f = screens.objectAtIndex(i).frame, top = primaryHeight - f.origin.y - f.size.height;
    if (x >= f.origin.x && x < f.origin.x + f.size.width && y >= top && y < top + f.size.height) {
      return;
    }
  }
  for (;;) {
    var app = $.NSRunningApplication.runningApplicationWithProcessIdentifier(pid);
    if (app.isNil() || app.terminated) return;
    if (!app.hidden) app.hide;
    $.NSRunLoop.currentRunLoop.runUntilDate($.NSDate.dateWithTimeIntervalSinceNow(0.1));
  }
}"""


def _chrome_pid_for_profile(profile_dir: Path) -> int | None:
    """The pid of the Chrome browser process running ``profile_dir``, or None."""
    flag = f"--user-data-dir={os.path.abspath(profile_dir)}"  # what Playwright passes Chrome
    listing = subprocess.run(  # noqa: S603 — fixed argv, no shell
        ["/bin/ps", "-axww", "-o", "pid=,command="],
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    ).stdout
    for line in listing.splitlines():
        pid, _, command = line.strip().partition(" ")
        # The browser process is the one without --type= (renderers, GPU, utility have it).
        if "--type=" not in command and (f"{flag} " in command or command.endswith(flag)):
            return int(pid)
    return None


def hide_offscreen_window_on_macos(profile_dir: Path, position: str) -> None:
    """Keep the headed generation window hidden on macOS when it is placed off-screen.

    Elsewhere ``--window-position`` does the job (measured on Windows, #923). Call it
    after a headed launch of ``profile_dir``. It never aborts a launch: anything that
    fails leaves the window as Chrome placed it, with a warning.
    """
    if sys.platform != "darwin" or not position:
        return
    try:
        pid = _chrome_pid_for_profile(profile_dir)
        if pid is None:
            log.warning("browser.macos_hide_skipped", reason="browser_process_not_found")
            return
        x, y = position.split(",")
        subprocess.Popen(  # noqa: S603 — fixed argv, no shell
            ["/usr/bin/osascript", "-l", "JavaScript", "-e", _MACOS_KEEP_HIDDEN_JS, str(pid), x, y],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        log.info("browser.macos_hide_started", pid=pid, position=position)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        log.warning("browser.macos_hide_skipped", reason=type(exc).__name__, error=str(exc))


def disable_translate_offer(profile_dir: Path) -> None:
    """Turn off Chrome's offer to translate pages in this profile (#1695).

    The offer is a detached bubble: with the generation window off-screen, Windows
    places it at (0, 0) over the user's desktop. ``--disable-features=Translate`` does
    not stop it on Chrome 158, and ``--lang`` stops it only for English pages; the
    profile pref does both (scripts/dev/spike_translate_bubble.py). Call it with the
    profile lease held and before Chrome starts, since Chrome rewrites the file on
    exit. It never aborts a launch, and it leaves a file it cannot read unchanged.
    """
    prefs_path = profile_dir / "Default" / "Preferences"
    try:
        raw: object = json.loads(prefs_path.read_text("utf-8")) if prefs_path.exists() else {}
        prefs = cast("dict[str, object]", raw) if isinstance(raw, dict) else None
        translate = prefs.setdefault("translate", {}) if prefs is not None else None
        if prefs is None or not isinstance(translate, dict):
            # Not a shape Chrome writes; leave it alone, but say why the bubble may stay.
            log.warning("browser.translate_pref_not_written", error="unexpected_shape")
            return
        section = cast("dict[str, object]", translate)
        if section.get("enabled") is False:
            return
        section["enabled"] = False
        prefs_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = prefs_path.with_name("Preferences.gflow-tmp")  # same dir: replace stays atomic
        tmp.unlink(missing_ok=True)  # O_EXCL below: created owner-only, never a leftover's mode
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)  # holds account data
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                out.write(json.dumps(prefs))
            os.replace(tmp, prefs_path)
        finally:
            tmp.unlink(missing_ok=True)
    except (OSError, ValueError) as exc:
        # The class only: a JSON error message can quote the file, which holds account data.
        log.warning("browser.translate_pref_not_written", error=type(exc).__name__)


#: Chrome features gflow turns off on top of the driver's own list (#1140):
#: CloudSyncedFolderChecker's startup task (a Windows cloud-files COM call) can never
#: answer, and Chrome's shutdown, headed or headless, waits on it until the 30 s
#: close timeout. Translate: Playwright 1.65 stopped disabling it, patchright 1.64 still does;
#: it no longer keeps Chrome 158's translate bubble closed, which disable_translate_offer does.
_EXTRA_DISABLED_FEATURES = ("Translate", "CloudSyncedFolderChecker")

# Where Playwright 1.66 builds its switch; the pin tests fail loudly if this moves.
# patchright 1.64 ends the list with `.filter((feature) => feature && feature !== "X")`
# to keep X enabled (#1324); those exclusions are applied, any other filter is unreadable.
# `[^\]]*` keeps the match inside the first list, so an unknown filter fails there.
_PW_LIST_RE = re.compile(
    r"disabledFeatures = \[(?P<body>[^\]]*)\]\.filter\("
    r'(?P<filter>Boolean|\((?P<arg>\w+)\) => (?P=arg)(?: && (?P=arg) !== "[^"]+")*)\)'
)
_PW_SWITCH_USE = '"--disable-features=" + disabledFeatures.join(",")'

#: Successful reads only, per bundle: a failed read is retried on the next launch, so
#: a transient lock does not cost a long-lived ``gflow mcp run`` the slow close.
_DISABLE_FEATURES_CACHE: dict[Path, tuple[str, ...]] = {}


def _engine_package_dir(engine: BrowserEngine | None = None) -> Path:
    """The package dir of ``engine``, or of the configured engine when ``None``."""
    import importlib

    from gflow_cli.api._engine import active_engine
    from gflow_cli.config import BrowserEngine

    engine = engine or active_engine()
    name = "patchright" if engine == BrowserEngine.PATCHRIGHT else "playwright"
    return Path(str(importlib.import_module(name).__file__)).parent


def _engine_bundle(engine: BrowserEngine | None = None) -> Path:
    return _engine_package_dir(engine) / "driver" / "package" / "lib" / "coreBundle.js"


def disable_features_args(engine: BrowserEngine | None = None) -> tuple[str, ...]:
    """ONE ``--disable-features`` switch: the driver's own list plus gflow's (#1140).

    Chrome honours only the last such switch, so a second one would silently
    re-enable the driver's (measured: HttpsUpgrades came back). The list is read from
    the bundle of the driver that LAUNCHES: pass ``engine`` when that is not the
    configured engine (the auth and experimental sites always launch plain Playwright,
    and patchright's list re-enables features Playwright needs off, #1324). If the list
    cannot be read as plain string literals, the switch is left out, which keeps the old
    (slow-close) behaviour rather than a wrong feature set.
    """
    try:
        bundle = _engine_bundle(engine)
    except ImportError:  # the engine is not installed; its launch fails on its own
        return ()
    if (cached := _DISABLE_FEATURES_CACHE.get(bundle)) is not None:
        return cached
    try:
        js = bundle.read_text(encoding="utf-8")
    except (OSError, ValueError):  # ValueError covers a truncated, non-UTF-8 bundle
        js = ""
    match = _PW_LIST_RE.search(js)
    body = re.sub(r"//[^\n]*", "", match["body"]) if match else ""
    listed = re.findall(r'"([^"]+)"', body)
    # Anything but quoted names and commas (e.g. a platform conditional) is unreadable.
    if (
        match is None
        or not listed
        or _PW_SWITCH_USE not in js
        or re.sub(r'"[^"]*"|[\s,]', "", body)
    ):
        log.warning("browser_manager.playwright_disabled_features_unreadable")
        return ()
    excluded = set(re.findall(r'!== "([^"]+)"', match["filter"]))
    features = [f for f in listed if f not in excluded]
    extra = [f for f in _EXTRA_DISABLED_FEATURES if f not in features]
    result = ("--disable-features=" + ",".join([*features, *extra]),)
    _DISABLE_FEATURES_CACHE[bundle] = result
    return result


#: Playwright's launch error when Chrome hands the profile to a running instance
#: (#984, measured 2026-10-23, Windows, Chrome 141), e.g. the user's own Chrome window.
_PROFILE_IN_USE_MARKER = "profile is already in use by another instance"


def profile_in_use_error(exc: BaseException, profile_dir: Path) -> ProfileLockedError | None:
    """The typed error for a launch refused because another Chrome holds the profile.

    ``None`` for any other launch failure. ``ProfileLease`` cannot see a Chrome gflow did
    not start, so this message is the only signal; it states the cause outright.
    """
    msg = str(exc)
    # A read-only profile shares the header; its lock-file line marks it (#1059).
    if _PROFILE_IN_USE_MARKER not in msg or "Lock file can not be created" in msg:
        return None
    return ProfileLockedError(
        detail=(
            f"Chrome reports the profile dir {profile_dir} is already in use by another "
            "Chrome window, so gflow cannot open it"
        ),
        remediation_hint=(
            "Close the Chrome window that is using this profile (one you opened yourself, "
            "or one left by a crashed gflow run) and re-run, or use a different --profile."
        ),
    )


def sandbox_unavailable_error(exc: BaseException) -> BrowserSandboxUnavailableError | None:
    """Classify Chromium's Linux sandbox startup failure without exposing launch logs."""
    if isinstance(exc, GFlowError):  # already typed: its text may quote a path with the marker
        return None
    msg = str(exc)
    if "No usable sandbox" not in msg and "Chromium sandboxing failed" not in msg:
        return None
    return BrowserSandboxUnavailableError(
        detail="Chromium reported that it cannot start its sandbox."
    )


def raise_if_sandbox_unavailable(exc: BaseException) -> None:
    """Raise the classified sandbox failure while preserving Chromium's exception chain."""
    if (error := sandbox_unavailable_error(exc)) is not None:
        raise error from exc


def raise_if_browser_missing(exc: BaseException) -> None:
    """Name the install command when sign-in's browser is not on this machine (#2279)."""
    # The engine's words for its bundled browser, then for a channel such as Google Chrome.
    if "Executable doesn't exist" in str(exc):
        hint = f"Run `{sys.executable} -m playwright install chromium`, then sign in again."
    elif "is not found at" in str(exc):
        hint = "Install Google Chrome, then sign in again."
    else:
        return
    raise ConfigurationError(
        detail="The browser that sign-in opens is not installed.", remediation_hint=hint
    ) from exc


_P = ParamSpec("_P")
_R = TypeVar("_R")


def classify_sandbox_failure(
    func: Callable[_P, Coroutine[Any, Any, _R]],
) -> Callable[_P, Coroutine[Any, Any, _R]]:
    """Decorate a coroutine whose browser launch can hit the sandbox failure.

    Only the sandbox failure is translated; every other exception propagates unchanged.
    """

    @functools.wraps(func)
    async def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        try:
            return await func(*args, **kwargs)
        except Exception as exc:
            raise_if_sandbox_unavailable(exc)
            raise

    return wrapper


def browser_proxy_kwargs(proxy: str | None) -> dict[str, Any]:
    """Playwright ``proxy`` launch kwarg for GFLOW_CLI_BROWSER_PROXY (#1036); {} when unset.

    Always the kwarg, never ``--proxy-server`` in ``args``, so every launch site
    carries it the same way. The value is already validated by ``Settings``.
    """
    return {"proxy": {"server": proxy}} if proxy else {}


def channel_for_profile(profile_dir: Path) -> str | None:
    """Return the Playwright channel to use for ``profile_dir``, or None.

    Reads the ``.gflow_browser_strategy`` marker written by
    :class:`~gflow_cli.auth.real_chrome.RealChromeStrategy`. When the marker
    is ``"chrome"`` and **Google Chrome proper** is available at the paths
    Playwright expects, returns ``"chrome"`` so callers can pass it to
    ``launch_persistent_context(channel=...)`` — avoiding the downgrade-cleanup
    exit-33 that occurs when Playwright's bundled Chromium opens a profile
    created by Chrome 130+.

    Critically, this gate uses :func:`is_playwright_chrome_channel_available`
    (not :func:`is_chrome_available`) so that a system with only Chromium
    installed does NOT request ``channel="chrome"`` — Playwright's
    ``channel="chrome"`` resolves to hardcoded Google-Chrome paths and would
    otherwise fail with
    ``Chromium distribution 'chrome' is not found at /opt/google/chrome/chrome``.

    Logs a warning when the marker requests Chrome but Chrome is no longer
    available at the expected Playwright paths, as the resulting launch against
    bundled Chromium will likely fail with the same exit-33 error.
    """
    import structlog as _structlog

    _log = _structlog.get_logger(__name__)
    marker = profile_dir / ".gflow_browser_strategy"
    if not marker.exists():
        return None
    strategy = marker.read_text(encoding="utf-8").strip()
    if strategy != "chrome":
        return None
    if is_playwright_chrome_channel_available():
        return "chrome"
    _log.warning(
        "browser_manager.chrome_marker_but_unavailable",
        profile_dir=str(profile_dir),
        hint="Profile was captured with system Chrome but Google Chrome is not "
        "found at the paths Playwright expects (e.g. /opt/google/chrome/chrome). "
        "Falling back to Playwright's bundled Chromium. "
        "Re-run `gflow auth login --browser chrome` after installing Chrome if "
        "you need the Chrome channel.",
    )
    return None


#: Names the Chromium-based browser gflow drives. One knob for both paths: login opens it for
#: the human, generation launches it with the profile.
BROWSER_BINARY_ENV = "CHROME_BINARY"


def configured_browser_binary() -> str | None:
    """The browser named by ``CHROME_BINARY``, or ``None`` when the variable is unset.

    Why one knob and not a channel: Playwright's ``channel="chrome"`` resolves to four
    hardcoded Google-Chrome paths, so a user whose browser is Chromium, Helium, Brave or
    Vivaldi had no way to name it. Login then fell back to probing four ``/usr/bin`` paths
    that exclude those browsers, and generation silently used Playwright's bundled build —
    so the browser the user actually has could not be used at all, and neither path told
    the other which browser it picked.

    Raises :class:`ConfigurationError` when the variable names something that is not a
    file. Falling back to a browser the user did not choose is the defect this removes, so
    a typo must fail loudly instead of being read as "unset".
    """
    raw = os.environ.get(BROWSER_BINARY_ENV, "").strip()
    if not raw:
        return None
    # Absolute: a relative value would resolve against whatever CWD each process has, so
    # the browser launched for one command need not be the one checked for another.
    try:
        path = Path(os.path.abspath(Path(raw).expanduser()))
    except (OSError, RuntimeError) as exc:
        # `~unknownuser/x` cannot be expanded, and a path with a NUL byte cannot be
        # resolved: both are bad values, reported like any other, not crashes.
        msg = (
            f"{BROWSER_BINARY_ENV} names {raw}, which cannot be resolved ({type(exc).__name__}). "
            "Point it at a Chromium-based browser executable, for example "
            "/usr/bin/helium-browser."
        )
        raise ConfigurationError(msg) from exc
    if not path.is_file() or (os.name != "nt" and not os.access(path, os.X_OK)):
        msg = (
            f"{BROWSER_BINARY_ENV} names {raw}, which is not an executable file. Point it "
            "at a Chromium-based browser executable, for example /usr/bin/helium-browser."
        )
        raise ConfigurationError(msg)
    return str(path)


_CHROMIUM_MILESTONE = re.compile(r"Chromium[/ ](\d+)\.", re.IGNORECASE)
#: Products whose own version IS the Chromium milestone, so their major is comparable.
#: Measured formats: `Google Chrome 141.0.7390.54`, `Chromium 141.0.7390.54`. A fork's
#: product version is NOT a milestone (Helium 0.22.7.1 is 158 behind), so any other output
#: is unknown rather than a guess.
_MILESTONE_PRODUCTS = re.compile(
    r"^(?:Google Chrome|Chromium|Chromium-based)\s+(\d+)\.", re.IGNORECASE
)


def configured_browser_major() -> int | None:
    """The Chromium milestone of the configured browser, or ``None`` if unreadable.

    Best-effort, for the #477 downgrade compare only: a browser that cannot be run, or whose
    output names no Chromium milestone, counts as unknown exactly like a bundled engine that
    cannot be read - and unknown means the launch is allowed, never refused. Helium reports
    ``Helium 0.22.7.1 (Chromium 158.0.8127.107)``: the parenthesised milestone is read, while
    the fork's own ``0.22.7.1`` is not a Chromium version at all.
    """
    binary = configured_browser_binary()
    if binary is None:
        return None
    try:
        # Bytes, not text: a browser printing one invalid UTF-8 byte must read as unknown,
        # not abort the launch with a UnicodeDecodeError.
        out = subprocess.run(  # noqa: S603 - the user's explicit browser at an absolute path
            [binary, "--version"],
            capture_output=True,
            timeout=10,
            check=False,
        ).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return None
    match = _CHROMIUM_MILESTONE.search(out) or _MILESTONE_PRODUCTS.search(out)
    return int(match.group(1)) if match else None


def launch_browser_identity(profile_dir: Path) -> dict[str, str | None]:
    """The ``channel`` / ``executable_path`` kwargs that select a browser for a launch.

    A configured binary wins over the profile's strategy marker: ``channel`` and
    ``executable_path`` are mutually exclusive, and the marker records only that the
    profile was signed in by something Chrome-like — never which binary. ``channel`` stays
    present and ``None`` in the override case because the kwargs of this launch are a
    measured contract (issue #222 / #1140) and callers read the key directly.
    """
    binary = configured_browser_binary()
    if binary is not None:
        return {"channel": None, "executable_path": binary}
    channel = channel_for_profile(profile_dir)
    if channel is None and chrome_strategy_requested(profile_dir):
        raise chrome_profile_browser_error(profile_dir)
    return {"channel": channel}


def chrome_strategy_requested(profile_dir: Path) -> bool:
    """True if the profile's ``.gflow_browser_strategy`` marker requests system Chrome.

    Distinct from :func:`channel_for_profile`, which returns ``None`` both when no
    marker is present (legitimate bundled-Chromium use) AND when the marker says
    ``chrome`` but Chrome can't be found (a silent downgrade). Callers use this to
    tell those two cases apart — see ``FlowApiClient._log_and_guard_launch`` and
    issue #222 (macOS: a chrome→bundled downgrade yields cookies the bundled
    Chromium can't decrypt → 401).
    """
    marker = profile_dir / ".gflow_browser_strategy"
    try:
        return marker.exists() and marker.read_text(encoding="utf-8").strip() == "chrome"
    except OSError:
        return False


# ---------------------------------------------------------------------------
# #477: profile-engine (Chromium version) downgrade guard
# ---------------------------------------------------------------------------


def profile_last_version(profile_dir: Path) -> str | None:
    """The Chromium version that last wrote ``profile_dir``, or None.

    Chromium maintains a plain-text ``Last Version`` file at the user-data-dir
    root; it is exactly what Chromium's own startup downgrade detection reads.
    Best-effort: missing/blank/unreadable resolves to None.
    """
    try:
        text = (profile_dir / "Last Version").read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return text or None


def installed_chromium_version(engine: BrowserEngine | None = None) -> str | None:
    """The bundled Chromium version of ``engine`` (or the active engine when ``None``).

    Read from the driver's ``browsers.json`` registry (the same file
    ``playwright install`` uses), so no browser process is spawned. Pass
    ``engine`` explicitly when the caller always launches a specific driver
    (for example plain Playwright in auth flows) regardless of
    ``GFLOW_CLI_BROWSER_ENGINE``. Best-effort: any failure resolves to None.
    """
    try:
        registry_path = _engine_package_dir(engine) / "driver" / "package" / "browsers.json"
    except ImportError:
        return None
    try:
        registry = json.loads(registry_path.read_text(encoding="utf-8"))
        for browser in registry.get("browsers", []):
            if browser.get("name") == "chromium":
                version = browser.get("browserVersion")
                return str(version) if version else None
    except Exception:  # noqa: BLE001 — best-effort by contract; any failure → None
        return None
    return None


def _major_version(version: str) -> int | None:
    try:
        return int(version.split(".", 1)[0])
    except ValueError:
        return None


def _ensure_configured_browser_compatible(
    profile_dir: Path, profile_version: str | None, executable_path: str
) -> None:
    profile_major = _major_version(profile_version) if profile_version else None
    if profile_major is None:
        return
    configured_major = configured_browser_major()
    if configured_major is None or configured_major >= profile_major:
        return
    log.error(
        "browser_manager.configured_browser_downgrade",
        profile_dir=str(profile_dir),
        profile_chromium=profile_version,
        configured_browser=executable_path,
        configured_chromium_major=configured_major,
    )
    msg = (
        f"Profile at {profile_dir} was last written by Chromium {profile_version}, "
        f"but {executable_path} (CHROME_BINARY) reports Chromium major "
        f"{configured_major}, which is older. Opening it would trigger Chromium's "
        "downgrade cleanup, which can leave the session store unreadable."
    )
    raise ProfileEngineDowngradeError(
        msg,
        remediation_hint=(
            f"Point {BROWSER_BINARY_ENV} at a browser whose Chromium is at least "
            f"{profile_version}, or re-create the profile with `gflow auth login`. "
            "Installing Google Chrome or Playwright's Chromium does not change which "
            "browser the variable selects."
        ),
    )


def ensure_profile_engine_compatible(
    profile_dir: Path,
    channel: str | None,
    *,
    engine: BrowserEngine | None = None,
    executable_path: str | None = None,
) -> None:
    """Refuse to open ``profile_dir`` with an older bundled Chromium **major
    version** than last wrote it (#477).

    Opening a Chrome profile with an older engine triggers Chromium's downgrade
    cleanup, which can leave the newer store — session cookies included —
    unreadable, surfacing later as a mystery logout. The compare is
    major-version (milestone) only: the destructive cleanup is keyed to
    milestone downgrades, and a same-milestone build rollback (e.g. pinning
    Playwright back one patch release) is safe and must not brick generation.
    A Chrome-marked profile is refused when neither a channel nor an executable
    was selected; the bundled engine must never open it. The version compare is
    skipped when ``channel`` resolves to ``"chrome"`` (real Google Chrome manages
    its own profile lifecycle) and whenever either version is unknown or
    unparseable (best-effort guard, never a new failure mode on odd hosts).

    When ``executable_path`` is given (``CHROME_BINARY``), that browser is the
    engine that will open the profile, not Playwright's bundled one, so its own
    milestone is compared: a user who points the variable at an older browser
    after signing in gets the same refusal, instead of the downgrade cleanup this
    guard exists to prevent.
    Login is deliberately unguarded: it re-mints the session and rewrites the
    profile, making it the recovery path the remediation points at.
    """
    if channel is not None:
        return
    if executable_path is None and chrome_strategy_requested(profile_dir):
        raise chrome_profile_browser_error(profile_dir)
    profile_version = profile_last_version(profile_dir)
    if executable_path is not None:
        # Nothing to compare against: skip the version process when Last Version is absent.
        _ensure_configured_browser_compatible(profile_dir, profile_version, executable_path)
        return
    engine_version = installed_chromium_version(engine)
    if profile_version is None or engine_version is None:
        return
    profile_major = _major_version(profile_version)
    engine_major = _major_version(engine_version)
    if profile_major is None or engine_major is None:
        return
    if engine_major >= profile_major:
        return
    log.error(
        "browser_manager.profile_engine_downgrade",
        profile_dir=str(profile_dir),
        profile_chromium=profile_version,
        engine_chromium=engine_version,
    )
    msg = (
        f"Profile at {profile_dir} was last written by Chromium {profile_version}, "
        "but the bundled Chromium about to open it is an older major version "
        f"({engine_version}). Opening it would trigger Chromium's downgrade cleanup, "
        "which can leave the session store unreadable."
    )
    # Remedy lives in ProfileEngineDowngradeError._default_remediation — naming
    # it here too printed the remedy twice in the CLI human output.
    raise ProfileEngineDowngradeError(msg)


async def launch_browser_identity_async(
    profile_dir: Path, *, engine: BrowserEngine | None = None
) -> dict[str, str | None]:
    """Resolve and check the identity selected for an async browser launch."""
    identity = launch_browser_identity(profile_dir)
    await asyncio.to_thread(
        ensure_profile_engine_compatible,
        profile_dir,
        identity.get("channel"),
        engine=engine,
        executable_path=identity.get("executable_path"),
    )
    return identity
