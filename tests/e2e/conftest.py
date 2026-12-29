"""Shared fixtures for the e2e test suite.

Flow e2e tests hit Google endpoints and require ``GFLOW_CLI_E2E_PROFILE``.
Network-only ``e2e_tts`` tests need no Flow profile; select them with ``-m e2e_tts``.

## Cost sub-markers

Every e2e test carries ``pytest.mark.e2e`` plus one or more cost sub-markers
so you can run only what you can afford:

    pytest -m "e2e_auth"                         # zero credits
    pytest -m "e2e_tts"                          # network TTS, zero Flow credits
    pytest -m "e2e_audio"                        # provider credits; GFLOW_CLI_E2E_RUN_AUDIO=1
    pytest -m "e2e_gemini"                       # billed Gemini key; GFLOW_CLI_E2E_RUN_GEMINI=1
    pytest -m "e2e_auth" tests/e2e/test_upload_consent_e2e.py  # $0; GFLOW_CLI_E2E_RUN_CONSENT=1
    pytest -m "e2e and not e2e_batch and not e2e_video"  # cheap
    pytest -m "e2e"                              # full regression

| marker     | cost             | typical wallclock |
|------------|------------------|-------------------|
| e2e_auth   | 0 credits        | < 30 s            |
| e2e_image  | 0 (daily cap)    | 30–120 s          |
| e2e_batch  | 0 (daily cap)    | 2–10 min          |
| e2e_video  | 1 Veo credit     | 1–10 min          |
| e2e_data   | same as above *  | +0 s              |
| e2e_tts    | 0 Flow credits; provider network use may apply | 1–5 min |
| e2e_audio  | 0 Flow credits; ~20 ElevenLabs credits a test; Openverse free | 1–3 min |
| e2e_gemini | 0 Flow credits; ~10 US cents on the Gemini key | 1–3 min |

``e2e_data`` is combined with ``e2e_image`` or ``e2e_video`` when its
data-layer assertions depend on a real generation having run. It also marks
``test_catalog_aliases_e2e.py``, a $0 test that seeds the catalog itself; the marker
alone does not mean $0.

See docs/E2E_TESTING.md for the full layer reference.
"""

from __future__ import annotations

import asyncio
import functools
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import ParamSpec, cast

import pytest

from gflow_cli import paths
from gflow_cli.api.image import Model
from gflow_cli.api.model_catalog import RETIRED, retires_on
from gflow_cli.api.video import VideoModel
from gflow_cli.config import get_settings, reset_settings
from gflow_cli.errors import FlowHostMigratedError, WireFormatError
from tests.e2e._redacted_env import RedactedEnv

_E2E_PROFILE_ENV = "GFLOW_CLI_E2E_PROFILE"

# Read at import, i.e. at collection, before the autouse `_isolate_settings` in
# tests/conftest.py overwrites it for every test (#745).
_REAL_GFLOW_CLI_HOME = os.environ.get("GFLOW_CLI_HOME")


def _restore_real_home(env: dict[str, str]) -> None:
    """Give a child the developer's own GFLOW_CLI_HOME, or none (the default home)."""
    if _REAL_GFLOW_CLI_HOME is None:
        env.pop("GFLOW_CLI_HOME", None)
    else:
        env["GFLOW_CLI_HOME"] = _REAL_GFLOW_CLI_HOME


@dataclass(frozen=True)
class InstalledGFlow:
    gflow: Path
    python: Path
    venv_dir: Path


@pytest.fixture(scope="module")
def installed_gflow(tmp_path_factory: pytest.TempPathFactory) -> Iterator[InstalledGFlow]:
    """Build a wheel from this worktree root, install into a fresh venv, and yield binaries."""
    worktree_root = Path(__file__).resolve().parent.parent.parent
    dist_dir = tmp_path_factory.mktemp("dist")
    venv_dir = tmp_path_factory.mktemp("venv")

    # 1. Build the wheel into <tmp>/dist
    build_res = subprocess.run(
        ["uv", "build", "--wheel", "-o", str(dist_dir)],
        cwd=str(worktree_root),
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert build_res.returncode == 0, f"uv build failed:\n{build_res.stderr}"

    wheel_files = list(dist_dir.glob("gflow_cli-*.whl"))
    assert len(wheel_files) == 1, f"Expected exactly 1 wheel in {dist_dir}, found: {wheel_files}"
    wheel_path = wheel_files[0]

    # 2. Create a fresh venv with the running interpreter's version
    venv_res = subprocess.run(
        [
            "uv",
            "venv",
            str(venv_dir),
            "--python",
            f"{sys.version_info.major}.{sys.version_info.minor}",
        ],
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert venv_res.returncode == 0, f"uv venv failed:\n{venv_res.stderr}"

    if sys.platform == "win32":
        venv_python = venv_dir / "Scripts" / "python.exe"
        venv_gflow = venv_dir / "Scripts" / "gflow.exe"
    else:
        venv_python = venv_dir / "bin" / "python"
        venv_gflow = venv_dir / "bin" / "gflow"

    assert venv_python.exists(), f"Python binary not found at {venv_python}"

    # Install dependencies by installing the wheel normally
    install_res = subprocess.run(
        ["uv", "pip", "install", "--python", str(venv_python), str(wheel_path)],
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert install_res.returncode == 0, f"uv pip install wheel failed:\n{install_res.stderr}"

    # Force our build using --no-index --find-links
    force_res = subprocess.run(
        [
            "uv",
            "pip",
            "install",
            "--python",
            str(venv_python),
            "--no-index",
            "--find-links",
            str(dist_dir),
            "--no-deps",
            "--reinstall",
            "gflow-cli",
        ],
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert force_res.returncode == 0, f"uv pip reinstall failed:\n{force_res.stderr}"
    assert venv_gflow.exists(), f"gflow binary not found at {venv_gflow}"

    # 3. Assert installed package is ours
    sysconfig_res = subprocess.run(
        [str(venv_python), "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"],
        capture_output=True,
        text=True,
        check=True,
    )
    site_packages = Path(sysconfig_res.stdout.strip())
    telemetry_file = site_packages / "gflow_cli" / "telemetry.py"
    assert telemetry_file.is_file(), f"telemetry.py missing at {telemetry_file}"

    direct_urls = list(site_packages.glob("gflow_cli-*.dist-info/direct_url.json"))
    assert not direct_urls, f"direct_url.json found (expected index-style install): {direct_urls}"

    # 4. Yield installed binaries
    yield InstalledGFlow(gflow=venv_gflow, python=venv_python, venv_dir=venv_dir)


@pytest.fixture
def e2e_profile_dir(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Resolve the authenticated Chromium profile from ``GFLOW_CLI_E2E_PROFILE``.

    Skips the test when the env var is unset or the profile directory is absent.
    Use this fixture in every e2e test that needs a live authenticated session
    instead of the inlined ``_profile_dir()`` helper.

    Note: This fixture temporarily unsets ``GFLOW_CLI_HOME`` to resolve the real
    user data directory, bypassing the isolation from ``_isolate_settings``.
    """
    name = os.environ.get(_E2E_PROFILE_ENV, "").strip()
    if not name:
        pytest.skip(
            f"E2E tests require {_E2E_PROFILE_ENV} — set it to a logged-in "
            "profile name and re-run with -m e2e"
        )

    from gflow_cli.config import Settings

    # Resolve real home by bypassing the isolation env var. _env_file=None
    # also disables dotenv loading: a GFLOW_CLI_HOME line in a CWD or home
    # .env must not redirect the "real user data dir" this fixture looks for.
    with monkeypatch.context() as m:
        m.delenv("GFLOW_CLI_HOME", raising=False)
        real_settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
        candidate = real_settings.profile_subdir(name)

    if not candidate.exists():
        pytest.skip(
            f"Profile directory not found: {candidate}. "
            f"Run `gflow auth login --profile {name}` to create it."
        )

    monkeypatch.setenv("GFLOW_CLI_HOME", str(real_settings.home))
    reset_settings()
    try:
        yield candidate
    finally:
        reset_settings()


@pytest.fixture
def e2e_nosession_profile() -> Iterator[Path]:
    """Yield a fresh, empty profile dir INSIDE the gflow home.

    ``verify_flow_profile`` enforces a boundary check that the profile dir
    resolves inside ``GFLOW_CLI_HOME``, so a pytest ``tmp_path`` dir (system
    temp) cannot be used. The dir is UUID-named so it can never collide with a
    real ``profile_<name>`` dir, and is removed in teardown — ``ignore_errors=True``
    plus a short delay tolerate the Windows Chrome profile lock that may
    briefly outlive ``ctx.close()``.
    """
    home = get_settings().home
    home.mkdir(parents=True, exist_ok=True)
    path = home / f"profile_e2e_nosession_{uuid.uuid4().hex}"
    assert not path.exists(), f"temp profile dir unexpectedly already exists: {path}"
    path.mkdir()
    try:
        yield path
    finally:
        time.sleep(0.5)  # let Chrome release the Windows profile lock
        shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
def e2e_env(tmp_path: Path) -> Iterator[RedactedEnv]:
    """Build an isolated subprocess environment: temp DB + temp output dir + active profile.

    Use this for tests that drive ``gflow`` via subprocess and need a clean
    SQLite database and output directory that are torn down with pytest's
    ``tmp_path`` after the test.

    Environment variables set:
      PYTHONUTF8          — ensure UTF-8 across platforms
      GFLOW_CLI_DB_PATH   — isolated SQLite database in tmp_path
      GFLOW_CLI_OUTPUT_DIR — isolated output directory in tmp_path
      GFLOW_CLI_PROFILE   — profile from GFLOW_CLI_E2E_PROFILE
      GFLOW_CLI_HISTORY_PROMPTS — "store" so full prompt is available for assertions
    """
    name = os.environ.get(_E2E_PROFILE_ENV, "").strip()
    if not name:
        pytest.skip(
            f"E2E subprocess tests require {_E2E_PROFILE_ENV} — "
            "set it to a logged-in Chromium profile name and re-run with -m e2e"
        )
    db = tmp_path / "gflow.db"
    out = tmp_path / "out"
    out.mkdir()
    env = RedactedEnv(os.environ)
    # `tests/conftest.py::_isolate_settings` is autouse and redirects GFLOW_CLI_HOME to
    # an empty per-test tmp dir. Inherited by the child, that redirect hides every real
    # profile and the subprocess exits 2 with "No session for profile '<name>'" while
    # the profile is perfectly valid. DB and output stay isolated below — only the home,
    # which is where PROFILES live, is restored. Six e2e modules each carried their own
    # copy of this pop; it belongs here, once. A developer's custom home is put back
    # rather than dropped, or the child loses it the same way (#745).
    _restore_real_home(env)
    env["PYTHONUTF8"] = "1"
    env["GFLOW_CLI_DB_PATH"] = str(db)
    env["GFLOW_CLI_OUTPUT_DIR"] = str(out)
    env["GFLOW_CLI_PROFILE"] = name
    env["GFLOW_CLI_HISTORY_PROMPTS"] = "store"
    yield env


_P = ParamSpec("_P")


def skip_on_migrated_host(
    fn: Callable[_P, Awaitable[None]],
) -> Callable[_P, Awaitable[None]]:
    """Skip a labs-frontend e2e test when the profile has moved to flow.google.com.

    Some e2e tests drive affordances that exist only on ``labs.google`` — the
    Agent toggle, the sidebar, ``mode_control``. The migrated host renders none
    of them, so on a moved account these tests raise
    :class:`FlowHostMigratedError` and can never pass, however healthy the
    product is. That is a missing precondition, not selector drift.

    Left unguarded they report RED nightly: in issue #559 (2026-09-06) three of
    five canary failures were exactly this, and a canary that cries wolf stops
    being read.

    Catching the typed error rather than probing the URL is deliberate — the
    bail can fire at client setup, at ``get_ui_driver``, or at ``mode_control``,
    and the exception is the only thing common to all three.
    """

    @functools.wraps(fn)
    async def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> None:
        try:
            await fn(*args, **kwargs)
        except FlowHostMigratedError:
            pytest.skip("labs-only affordance; this profile is on the migrated host")
        except WireFormatError as exc:
            # A labs RPC Flow switched off for this account answers with this sentence
            # (observed 2026-11-12); any other wire error is a real failure.
            if "deprecated and disabled" not in str(exc):
                raise
            pytest.skip("labs RPC not ported to flow.google.com yet; Flow refused it")

    return wrapper


def until_retired(model: VideoModel | Model) -> pytest.MarkDecorator:
    """Run a test that depends on ``model`` only while Flow still offers it (#1375).

    From the day Flow listed it as leaving, it skips with a reason naming that date, so a
    test that needs the model never fails, or bills, against its absence. The date is
    static: if Flow postpones, update ``model_catalog.RETIRES_ON`` and the tests resume. A
    model in ``model_catalog.RETIRED`` is refused by gflow itself, so its tests always skip.
    """
    when = retires_on(model)
    return pytest.mark.skipif(
        model in RETIRED or (when is not None and date.today() >= when),
        reason=f"#1375: Flow listed {model.value} as leaving on {when}; this test depends on it",
    )


#: Flow's refusal of a model or tool on an account limit (gRPC 7): no plan entitlement,
#: or a spent daily allowance (LIVE_VERIFICATION_v0.116.0). Not a gflow failure.
MODEL_ACCESS_DENIED = "PUBLIC_ERROR_MODEL_ACCESS_DENIED"


def skip_if_model_access_denied(reply: str, what: str) -> None:
    """Skip when Flow answered ``reply`` with its model-access refusal for ``what``."""
    if MODEL_ACCESS_DENIED in " ".join(reply.split()):
        pytest.skip(f"Flow refuses {what} on this account ({MODEL_ACCESS_DENIED})")


def skip_if_run_refused_model(proc: subprocess.CompletedProcess[str], what: str) -> None:
    """Apply :func:`skip_if_model_access_denied` to a failed CLI run; a success never skips."""
    if proc.returncode != 0:
        skip_if_model_access_denied(proc.stdout + (proc.stderr or ""), what)


NANO_PRO = "Nano Banana Pro (GEM_PIX_2)"
#: gflow's own exit-11 wording when the migrated image picker lists no entry for a model.
NANO_PRO_NOT_OFFERED = "image model 'GEM_PIX_2' matched 0 entries"


def skip_if_nano_pro_unavailable(failed: bool, reply: str) -> None:
    """Skip a failed nano-pro run that Flow refused on an account limit.

    Two signals: the direct wire's MODEL_ACCESS_DENIED, and a picker that lists no "Pro"
    entry at all. A picker that does list one but did not match is selector drift: fail.
    """
    if not failed:
        return
    text = " ".join(reply.split())  # a wrapped console line still matches
    skip_if_model_access_denied(text, NANO_PRO)
    _, found, rest = text.partition(NANO_PRO_NOT_OFFERED)
    # The list ends at the JSON quote or, in the console output, at the hint's arrow.
    offered = rest.partition("offered: ")[2].split('"')[0].split(" -> ")[0].strip()
    entries = [entry.lower().split() for entry in offered.split(",") if entry.strip()]
    if found and entries and not any("pro" in words for words in entries):
        pytest.skip(f"Flow's image model picker listed no Nano Banana Pro entry: {offered[:200]}")


def skip_labs_composer_check(entries: list[dict[str, object]], check: str) -> None:
    """Skip a check on an event only the labs composer logs, when Flow served flow.google.com.

    Call it AFTER the host-neutral assertions (an image came back, the count matched) and
    right before an assertion on a ``ui_automation*`` event. On flow.google.com the migrated
    composer runs instead and logs ``migrated.*``; the checks above already passed there.
    """
    if any(str(e.get("event", "")).startswith("migrated.") for e in entries):
        pytest.skip(f"{check} is logged only by the labs composer; Flow served flow.google.com")


#: Flow naming its refusal of 1080p video export on the account's plan (2026-12-10): the
#: direct ``p0UkFb`` reply's gRPC 7, and the download menu's disabled 1080p item.
_PLAN_REFUSALS = (MODEL_ACCESS_DENIED, "disabled on your account plan")


#: Clips whose download menu says whether the account is offered 1080p: a 360p clip's menu lists
#: no 1080p item at all (measured 2026-12-25), so a refusal on one cannot be told from a defect.
#: Needs :func:`add_saved_short_side` on the connection.
OMNI_AT_720P = (
    "AND model = 'omni_1_2_flash' AND EXISTS (SELECT 1 FROM local_files "
    "WHERE asset_id = assets.id AND saved_short_side(path) >= 720)"
)


def add_saved_short_side(conn: sqlite3.Connection) -> None:
    """Give ``conn`` ``saved_short_side(path)``: the short side of a saved clip, else 0.

    The catalog records no clip size, so a clip whose file is gone is not a candidate.
    """
    from gflow_cli.api.transports.migrated_video_upscale import mp4_track_dimensions

    def short_side(path: str | None) -> int:
        try:
            return min(mp4_track_dimensions(Path(path or "").read_bytes()) or (0,))
        except OSError:  # gone or unreadable; an error raised here would abort the whole query
            return 0

    conn.create_function("saved_short_side", 1, short_side)


def skip_if_1080p_refused_on_plan(error: object) -> None:
    """Skip a 1080p video upscale that Flow refused by name on the account's plan.

    ``error`` is the problem a ``--json`` run or the MCP tool returned (``None`` on success).
    Only an exit-22 refusal naming the plan skips. ``UNUSUAL_ACTIVITY`` (exit 10) is Flow's
    generic anti-abuse answer, which a headless token also gets on such an account, so it
    is not handled here: alone it is not
    evidence about the plan (see ``skip_if_refused_and_scale_disabled``).
    """
    if not isinstance(error, dict):
        return
    problem = cast("dict[str, object]", error)
    if not str(problem.get("type", "")).endswith("/upscale-unavailable"):
        return
    text = " ".join(f"{problem.get('detail', '')} {problem.get('remediation_hint', '')}".split())
    if "1080p" in text and any(reason in text for reason in _PLAN_REFUSALS):
        pytest.skip(f"Flow does not offer 1080p video export on this account's plan: {text}")


# --- /about landing: a missing precondition, not a failure (#888) --------------------

#: The phrase `api/transports/_common.py::raise_if_known_landing` puts in the
#: `FlowAppError` it raises when Flow answers its public landing page. It is OUR
#: wording, not Flow's, so it is stable under our own control — and
#: `tests/e2e/test_about_landing_guard.py` fails loudly if the raise site ever
#: stops producing it, rather than letting this guard silently stop guarding.
ABOUT_LANDING_MARKER = "public landing page"

_ABOUT_SKIP_REASON = (
    "Flow served its /about landing for this account — a missing precondition, not a "
    "product failure. MEASURED 2026-09-20: `gflow project create` succeeded on two other "
    "profiles in the same minute and failed only on this one, and the 2026-09-11 spike "
    "found the redirect stable per account (5/5). See #888; recovery is attempted in #881."
)


#: A skip reason that says a fixture of the run is missing. Account capabilities, opt-ins
#: and missing local catalog data are not fixtures, and stay skips.
_MISSING_FIXTURE = re.compile(
    r"GFLOW_CLI_E2E_(?:PROFILE|PROJECT|EXTEND_MEDIA|EXTEND_SOURCE_FILE|CHARACTER|CHARACTER_ID|CHARACTER_PROJECT"
    r"|CAST|STORAGE_URI|MEDIA_ID|SYNC_PROJECT|RPC_IMAGE|SCENE_PROJECT_ID|SCENE_WORKFLOW_ID)\b"
    r"|(?i:profile(?: dir(?:ectory)?)? not found)"
)
#: A skip that asks for another tier's opt-in is not a missing fixture, whatever it names.
_OPT_IN = re.compile(r"GFLOW_CLI_E2E_RUN_[A-Z_]+=1")


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]):  # type: ignore[no-untyped-def]
    """Report an /about-landing failure as a SKIP, so the canary stops crying wolf.

    In a paid run (``GFLOW_CLI_E2E_RUN_VIDEO=1``) a skip for a missing fixture is reported
    as a failure instead: a skip exits 0, so the run would read as a pass.

    Nine of the thirteen standing failures in #559 were this one condition: the
    canary's account is in the `/about` state, so every browser-driving e2e fails
    before it can exercise anything. Three consecutive nightly runs reported the
    same red, which is how a canary trains the red-blindness its own footer warns
    about — and it hid a real finding (`test_project_create_e2e.py` shipped in
    v0.78.0 and had never passed a single night).

    A hook rather than per-test decorators, because the nine fail in three
    different shapes — a subprocess exit code, an in-process raise, and an MCP
    result dict — and `skip_on_migrated_host`'s decorator can only catch the
    second. One rule, stated once, covering tests not yet written.

    **This narrows to a skip, it does not lower the bar.** The marker only appears
    when OUR OWN landing check raised, which is precisely the precondition; the
    same tests still fail normally on any profile that can reach Flow, and
    `ffroliva` and `ci-probe` both can.

    **It covers the `public` landing kind only, and deliberately not `signin`.**
    Measured 2026-09-20: two of the nine (`..._agent_mode_recovered_before_mode_switch`,
    `..._agent_chat_panel_recovered_before_mode_switch`) survive this guard and fail on
    `AuthExpiredError` — Flow served `accounts.google.com/v3/signin/confirmidentifier`.
    `/about` appears in their logs only from an earlier step. Widening to catch
    `AuthExpiredError` would silence exactly the signal an e2e exists to raise, so those
    two stay red until somebody measures them. A canary that goes green by relabelling an
    unexplained failure is worth less than one that stays red for two.
    """
    report = yield
    if (
        os.environ.get("GFLOW_CLI_E2E_RUN_VIDEO") == "1"
        and report.skipped
        and isinstance(report.longrepr, tuple)
        and _MISSING_FIXTURE.search(report.longrepr[2])
        and not _OPT_IN.search(report.longrepr[2])
    ):
        report.outcome = "failed"
        report.longrepr = f"paid run, missing fixture. {report.longrepr[2]}"
    if report.when == "call" and report.failed and ABOUT_LANDING_MARKER in str(report.longrepr):
        report.outcome = "skipped"
        report.longrepr = (str(item.path), 0, f"Skipped: {_ABOUT_SKIP_REASON}")
    return report


async def _download_menu(
    env: Mapping[str, str], project_id: str, media_id: str
) -> list[tuple[str, bool]]:
    """``(label, disabled)`` for every item of a clip's download menu. Opens and reads only."""
    from gflow_cli.api.client import FlowApiClient
    from gflow_cli.api.submit_policy import BrowserVisibility
    from gflow_cli.api.transports import migrated_upscale
    from gflow_cli.api.transports.migrated_video_upscale import (
        _MENU_ITEM,  # pyright: ignore[reportPrivateUsage]
        _open_download_menu,  # pyright: ignore[reportPrivateUsage]
    )

    home = Path(env["GFLOW_CLI_HOME"]) if env.get("GFLOW_CLI_HOME") else paths.default_home()
    profile_dir = paths.profile_subdir(home, env["GFLOW_CLI_PROFILE"])
    # Headless needs no display, and the product drives this menu headless (#1554).
    async with FlowApiClient(
        profile_dir=profile_dir, visibility=BrowserVisibility.HEADLESS
    ) as client:
        page = await client._checkout_page()  # noqa: SLF001 - e2e reads the live page
        try:
            await _open_download_menu(page, project_id=project_id, media_id=media_id)
            items = page.locator(_MENU_ITEM)
            await items.first.wait_for(timeout=15_000)
            await page.wait_for_timeout(2_000)  # Flow enables items as the clip loads
            return [
                (
                    " ".join((await items.nth(i).inner_text()).split()),
                    await migrated_upscale.is_menu_item_disabled(items.nth(i)),
                )
                for i in range(await items.count())
            ]
        finally:
            client._checkin_page(page)  # noqa: SLF001


def skip_if_refused_and_scale_disabled(
    error: object,
    env: Mapping[str, str],
    project_id: str,
    media_id: str,
    scale: str,
    *,
    alternatives: Iterable[tuple[str, str]] = (),
) -> None:
    """Skip a refusal only if every candidate menu explicitly disables ``scale``.

    Flow answers an export the account is not offered with its plan refusal on some runs and
    with ``UNUSUAL_ACTIVITY`` on others (#559), so the refusal alone proves nothing. The
    clip's own download menu does: only a listed, disabled item skips. An offered or unlisted
    scale, any other error, and a menu that cannot be read all stay failures.
    """
    if not isinstance(error, dict):
        return
    problem = cast("dict[str, object]", error)
    if not str(problem.get("type", "")).endswith("/waf-rejection"):
        return
    from gflow_cli.api.transports.batchexecute import UNUSUAL_ACTIVITY_REASON
    from gflow_cli.api.transports.migrated_upscale import menu_token_pattern

    reason = rf"\b{re.escape(UNUSUAL_ACTIVITY_REASON)}\b"
    if not re.search(reason, str(problem.get("detail", ""))):
        return  # a plain 403 has the same type

    token = menu_token_pattern(scale)
    for project, media in ((project_id, media_id), *alternatives):
        items = asyncio.run(_download_menu(env, project, media))
        if all(disabled for _, disabled in items):
            return  # nothing enabled: the clip is still loading
        if {disabled for label, disabled in items if token.search(label)} != {True}:
            return  # absent, offered, or conflicting entries
    pytest.skip(f"Flow's download menu lists {scale} disabled for every candidate clip")
