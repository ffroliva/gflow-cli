"""The newest release may exclude the interpreter gflow runs on.

PyPI's ``info.version`` says a newer release exists; its ``requires_python`` says whether
this Python can install it. Without that second fact the notice says "run `gflow update`",
the manager installs nothing, and the update ends in "still <version>" with no cause. The
cases below pin the pure range check, the PyPI lookup, `gflow update`, the daily notice and
its cache, and the command's text and JSON.
"""

from __future__ import annotations

import contextlib
import json
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from click.testing import CliRunner

from gflow_cli import __version__, cli, cli_update
from gflow_cli import update_check as uc
from gflow_cli.cli import main
from gflow_cli.config import get_settings, reset_settings
from gflow_cli.errors import ConfigurationError

_MINOR = sys.version_info.minor
# A spec the running interpreter fails because it is too new: "<3.13" while running 3.13.
EXCLUDES_RUNNING = f"<3.{_MINOR}"
FITS_RUNNING = ">=3.8,<4"
_UV = uc.Installer("uv", ("uv", "tool", "upgrade", "gflow-cli"), "gflow-cli")


@pytest.fixture(autouse=True)
def _no_other_gflow(monkeypatch: pytest.MonkeyPatch) -> None:
    """On Windows the update finds other processes of this install, such as xdist workers."""
    monkeypatch.setattr(uc._win_processes, "snapshot", lambda: [])


@pytest.mark.parametrize(
    ("spec", "version", "allowed"),
    [
        (">=3.11,<3.15", (3, 14, 7), True),
        (">=3.11,<3.15", (3, 15, 0), False),
        (">=3.11,<3.15", (3, 15, 2), False),
        (">=3.11,<3.15", (3, 11, 0), True),
        (">=3.11,<3.15", (3, 10, 9), False),
        (">=3.11, <3.15", (3, 15, 2), False),  # spaces after the comma, as PyPI writes it
        (">=3.11", (3, 15, 2), True),
        ("<=3.14", (3, 14, 7), False),  # PEP 440: 3.14.7 is above 3.14
        ("<=3.14", (3, 14, 0), True),  # ...and 3.14 is 3.14.0
        (">3.11", (3, 11, 5), True),
        (">3.11", (3, 11, 0), False),
        ("!=3.12.*,>=3.11", (3, 12, 1), True),  # an operator it does not judge never alarms
        ("~=3.11", (3, 15, 2), True),
        (None, (3, 15, 2), True),
        ("", (3, 15, 2), True),
        ("not a spec", (3, 15, 2), True),
    ],
)
def test_python_allowed(spec: str | None, version: tuple[int, int, int], allowed: bool) -> None:
    assert uc._python_allowed(spec, version) is allowed


@pytest.mark.parametrize(
    ("spec", "version", "expected"),
    [
        (">=3.11,<3.15", (3, 15, 2), "3.14"),  # running above the range: the highest it allows
        (">=3.12", (3, 10, 0), "3.12"),  # running below it: the lowest it allows
        (">=99", (3, 15, 0), None),  # nothing to suggest
        (">=3.11.1,<3.15", (3, 15, 2), "3.14"),  # a patch-level bound still has its minor
        (">=3.12.1", (3, 10, 0), "3.12"),
    ],
)
def test_supported_python(spec: str, version: tuple[int, int, int], expected: str | None) -> None:
    assert uc._supported_python(spec, version) == expected


class _Resp:
    def __init__(self, body: object) -> None:
        self._body = body

    def raise_for_status(self) -> None: ...

    def json(self) -> object:
        return self._body


class TestFetchRequiresPython:
    def test_reads_that_release_not_the_newest(self, monkeypatch: pytest.MonkeyPatch) -> None:
        urls: list[str] = []

        def _get(url: str, **_kwargs: object) -> _Resp:
            urls.append(url)
            return _Resp({"info": {"requires_python": ">=3.11,<3.15"}})

        monkeypatch.setattr(httpx, "get", _get)
        assert uc.fetch_requires_python("0.122.0", 3.0) == ">=3.11,<3.15"
        assert urls == ["https://pypi.org/pypi/gflow-cli/0.122.0/json"]

    @pytest.mark.parametrize(
        "body",
        [
            {"info": {}},
            {"info": {"requires_python": None}},
            {"info": {"requires_python": 3}},
            {"info": {"requires_python": "[red]>=3.11[/red]"}},  # rendered as Rich markup later
            {"info": {"requires_python": "x" * 200}},
            [],
        ],
    )
    def test_anything_unusable_is_none(self, monkeypatch: pytest.MonkeyPatch, body: object) -> None:
        monkeypatch.setattr(httpx, "get", lambda *a, **k: _Resp(body))
        assert uc.fetch_requires_python("0.122.0", 3.0) is None

    def test_network_failure_is_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def _fail(*a: object, **k: object) -> object:
            raise OSError("offline")

        monkeypatch.setattr(httpx, "get", _fail)
        assert uc.fetch_requires_python("0.122.0", 3.0) is None


class _Env:
    """What the fake manager saw and what it leaves installed afterwards."""

    def __init__(self) -> None:
        self.spawned: list[tuple[str, ...]] = []
        self.after = __version__


@pytest.fixture
def update_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _Env:
    """A uv install, a newer release on PyPI, and a manager that changes nothing by default."""
    env = _Env()

    def _run(command: tuple[str, ...], *, capture_output: bool) -> subprocess.CompletedProcess[str]:
        env.spawned.append(command)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path))
    reset_settings()
    monkeypatch.setattr(uc, "installer", lambda: _UV)
    monkeypatch.setattr(uc, "fetch_latest", lambda timeout: "999.0.0")
    monkeypatch.setattr(uc, "_require_runnable", lambda inst, shown: None)
    monkeypatch.setattr(uc, "_run_command", _run)
    monkeypatch.setattr(uc, "_sweep_set_aside", lambda: None)
    monkeypatch.setattr(uc, "_launchers_set_aside", lambda inst: contextlib.nullcontext())
    monkeypatch.setattr(uc, "_version_in_venv", lambda dist: env.after)
    monkeypatch.setattr(uc, "_import_failure", lambda: None)
    return env


class TestRunUpdate:
    def test_check_reports_a_release_this_python_cannot_install(
        self, update_env: _Env, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(uc, "fetch_requires_python", lambda version, timeout: EXCLUDES_RUNNING)
        report = uc.run_update(check=True)
        assert report.update_available is True
        assert report.blocked_by_python == EXCLUDES_RUNNING
        assert report.reinstall_command is not None
        assert f"--python 3.{_MINOR - 1}" in report.reinstall_command
        assert update_env.spawned == []

    def test_a_manager_that_changes_nothing_gets_the_cause_named(
        self, update_env: _Env, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(uc, "fetch_requires_python", lambda version, timeout: EXCLUDES_RUNNING)
        with pytest.raises(ConfigurationError, match=r"needs Python <3\.") as caught:
            uc.run_update(check=False)
        assert "999.0.0" in str(caught.value)
        assert f"--python 3.{_MINOR - 1}" in str(caught.value.remediation_hint)
        assert "still" not in str(caught.value)
        assert update_env.spawned == [_UV.command]  # the manager ran first

    def test_an_older_compatible_release_still_installs(
        self, update_env: _Env, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(uc, "fetch_requires_python", lambda version, timeout: EXCLUDES_RUNNING)
        update_env.after = "998.0.0"  # the manager found an older release that fits
        report = uc.run_update(check=False)
        assert report.upgraded is True
        assert report.latest == "998.0.0"

    def test_a_release_this_python_can_install_is_not_blocked(
        self, update_env: _Env, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(uc, "fetch_requires_python", lambda version, timeout: FITS_RUNNING)
        report = uc.run_update(check=True)
        assert report.update_available is True
        assert report.blocked_by_python is None
        assert report.reinstall_command is None

    def test_a_manager_that_changes_nothing_without_a_cause_keeps_the_generic_error(
        self, update_env: _Env, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(uc, "fetch_requires_python", lambda version, timeout: FITS_RUNNING)
        with pytest.raises(ConfigurationError, match="is still"):
            uc.run_update(check=False)

    def test_no_second_lookup_when_already_current(
        self, update_env: _Env, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(uc, "fetch_latest", lambda timeout: __version__)

        def _no_lookup(version: str, timeout: float) -> str:
            pytest.fail("nothing newer, nothing to look up")

        monkeypatch.setattr(uc, "fetch_requires_python", _no_lookup)
        assert uc.run_update(check=True).update_available is False

    def test_an_unreadable_lookup_leaves_the_manager_in_charge(
        self, update_env: _Env, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(uc, "fetch_requires_python", lambda version, timeout: None)
        assert uc.run_update(check=True).blocked_by_python is None

    def test_no_suggestable_python_still_names_the_requirement(
        self, update_env: _Env, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(uc, "fetch_requires_python", lambda version, timeout: ">=99")
        with pytest.raises(ConfigurationError, match=r"needs Python >=99") as caught:
            uc.run_update(check=False)
        assert "satisfies >=99" in str(caught.value.remediation_hint)

    def test_pipx_gets_its_own_reinstall_command(
        self, update_env: _Env, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(uc, "fetch_requires_python", lambda version, timeout: EXCLUDES_RUNNING)
        pipx = uc.Installer("pipx", ("pipx", "upgrade", "gflow-cli"), "gflow-cli")
        monkeypatch.setattr(uc, "installer", lambda: pipx)
        command = uc.run_update(check=True).reinstall_command
        assert command is not None
        assert command.startswith("pipx reinstall --python")
        assert command.endswith(" gflow-cli")

    def test_pip_is_given_no_reinstall_command(
        self, update_env: _Env, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # pip installs into whatever environment the user chose: no command fits every one.
        monkeypatch.setattr(uc, "fetch_requires_python", lambda version, timeout: EXCLUDES_RUNNING)
        pip = uc.Installer(
            "pip", ("python", "-m", "pip", "install", "-U", "gflow-cli"), "gflow-cli"
        )
        monkeypatch.setattr(uc, "installer", lambda: pip)
        report = uc.run_update(check=True)
        assert report.blocked_by_python == EXCLUDES_RUNNING
        assert report.reinstall_command is None

    def test_a_failed_lookup_keeps_the_cached_requirement_of_that_release(
        self, update_env: _Env, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cache = get_settings().home / "update_check.json"
        _cache(cache, latest="999.0.0", requires_python=EXCLUDES_RUNNING)
        monkeypatch.setattr(uc, "fetch_requires_python", lambda version, timeout: None)
        uc.run_update(check=True)
        assert json.loads(cache.read_text(encoding="utf-8"))["requires_python"] == EXCLUDES_RUNNING

    def test_a_requirement_cached_for_another_release_is_dropped(
        self, update_env: _Env, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cache = get_settings().home / "update_check.json"
        _cache(cache, latest="998.0.0", requires_python=EXCLUDES_RUNNING)
        monkeypatch.setattr(uc, "fetch_requires_python", lambda version, timeout: None)
        uc.run_update(check=True)
        assert json.loads(cache.read_text(encoding="utf-8"))["requires_python"] is None

    def test_the_requirement_is_cached_for_the_next_notice(
        self, update_env: _Env, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(uc, "fetch_requires_python", lambda version, timeout: EXCLUDES_RUNNING)
        uc.run_update(check=True)
        cache = get_settings().home / "update_check.json"
        assert json.loads(cache.read_text(encoding="utf-8"))["requires_python"] == EXCLUDES_RUNNING


@pytest.fixture
def notify_env(monkeypatch: pytest.MonkeyPatch) -> Path:
    """Eligible-notify baseline and the cache path; the refresh thread never starts."""

    class _NoThread:
        def __init__(self, **_kwargs: object) -> None: ...

        def start(self) -> None: ...

    monkeypatch.setattr(uc, "_installed_from_index", lambda: True)
    monkeypatch.setattr(uc, "installer", lambda: _UV)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setenv("GFLOW_CLI_UPDATE_CHECK", "1")
    reset_settings()
    monkeypatch.setattr(uc, "Thread", _NoThread)
    return get_settings().home / "update_check.json"


def _cache(path: Path, **fields: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"checked_at": time.time(), **fields}), encoding="utf-8")


class TestNotice:
    def test_names_the_python_the_release_needs_and_not_gflow_update(
        self, notify_env: Path
    ) -> None:
        _cache(notify_env, latest="999.0.0", requires_python=EXCLUDES_RUNNING)
        notice = uc.maybe_notify_update()
        assert notice is not None
        assert notice.needs_python == EXCLUDES_RUNNING
        assert "gflow update --check" in notice.text
        assert "999.0.0" in notice.text
        assert "Run `gflow update`" not in notice.text

    def test_a_release_this_python_can_install_keeps_the_usual_notice(
        self, notify_env: Path
    ) -> None:
        _cache(notify_env, latest="999.0.0", requires_python=FITS_RUNNING)
        notice = uc.maybe_notify_update()
        assert notice is not None
        assert notice.needs_python is None
        assert "gflow update" in notice.text

    def test_a_cache_written_before_this_change_behaves_as_before(self, notify_env: Path) -> None:
        _cache(notify_env, latest="999.0.0")
        notice = uc.maybe_notify_update()
        assert notice is not None
        assert notice.needs_python is None
        assert "gflow update" in notice.text

    def test_a_stale_restamp_keeps_the_requirement(self, notify_env: Path) -> None:
        notify_env.parent.mkdir(parents=True, exist_ok=True)
        notify_env.write_text(
            json.dumps(
                {
                    "checked_at": time.time() - 10 * 86400,
                    "latest": "999.0.0",
                    "requires_python": EXCLUDES_RUNNING,
                }
            ),
            encoding="utf-8",
        )
        notice = uc.maybe_notify_update()
        assert notice is not None
        assert notice.needs_python == EXCLUDES_RUNNING
        data = json.loads(notify_env.read_text(encoding="utf-8"))
        assert data["requires_python"] == EXCLUDES_RUNNING


class TestRefreshCache:
    def test_stores_the_requirement_of_a_newer_release(
        self, notify_env: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(uc, "fetch_latest", lambda timeout: "999.0.0")
        monkeypatch.setattr(uc, "fetch_requires_python", lambda version, timeout: ">=3.11,<3.15")
        uc._refresh_cache(notify_env)
        data = json.loads(notify_env.read_text(encoding="utf-8"))
        assert data["latest"] == "999.0.0"
        assert data["requires_python"] == ">=3.11,<3.15"

    def test_the_release_is_kept_when_the_second_lookup_dies(
        self, notify_env: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A fast command kills the daemon thread between the two requests.
        monkeypatch.setattr(uc, "fetch_latest", lambda timeout: "999.0.0")

        def _killed(version: str, timeout: float) -> str:
            raise SystemExit

        monkeypatch.setattr(uc, "fetch_requires_python", _killed)
        with pytest.raises(SystemExit):
            uc._refresh_cache(notify_env)
        assert json.loads(notify_env.read_text(encoding="utf-8"))["latest"] == "999.0.0"

    def test_a_known_requirement_survives_an_interrupted_refresh(
        self, notify_env: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _cache(notify_env, latest="999.0.0", requires_python=EXCLUDES_RUNNING)
        monkeypatch.setattr(uc, "fetch_latest", lambda timeout: "999.0.0")

        def _killed(version: str, timeout: float) -> str:
            raise SystemExit

        monkeypatch.setattr(uc, "fetch_requires_python", _killed)
        with pytest.raises(SystemExit):
            uc._refresh_cache(notify_env)
        data = json.loads(notify_env.read_text(encoding="utf-8"))
        assert data["requires_python"] == EXCLUDES_RUNNING

    def test_a_failed_lookup_keeps_the_known_requirement(
        self, notify_env: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _cache(notify_env, latest="999.0.0", requires_python=EXCLUDES_RUNNING)
        monkeypatch.setattr(uc, "fetch_latest", lambda timeout: "999.0.0")
        monkeypatch.setattr(uc, "fetch_requires_python", lambda version, timeout: None)
        uc._refresh_cache(notify_env)
        data = json.loads(notify_env.read_text(encoding="utf-8"))
        assert data["requires_python"] == EXCLUDES_RUNNING

    def test_a_requirement_is_not_carried_to_another_release(
        self, notify_env: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _cache(notify_env, latest="998.0.0", requires_python=EXCLUDES_RUNNING)
        monkeypatch.setattr(uc, "fetch_latest", lambda timeout: "999.0.0")

        def _killed(version: str, timeout: float) -> str:
            raise SystemExit

        monkeypatch.setattr(uc, "fetch_requires_python", _killed)
        with pytest.raises(SystemExit):
            uc._refresh_cache(notify_env)
        assert "requires_python" not in json.loads(notify_env.read_text(encoding="utf-8"))

    def test_no_lookup_when_nothing_newer(
        self, notify_env: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(uc, "fetch_latest", lambda timeout: __version__)

        def _no_lookup(version: str, timeout: float) -> str:
            pytest.fail("nothing newer, nothing to look up")

        monkeypatch.setattr(uc, "fetch_requires_python", _no_lookup)
        uc._refresh_cache(notify_env)
        assert json.loads(notify_env.read_text(encoding="utf-8")).get("requires_python") is None


def _report(**overrides: object) -> uc.UpdateReport:
    base: dict[str, object] = {
        "installed": __version__,
        "latest": "999.0.0",
        "installer": "uv",
        "command": ("uv", "tool", "upgrade", "gflow-cli"),
        "update_available": True,
        "upgraded": False,
        "blocked_by_python": EXCLUDES_RUNNING,
        "reinstall_command": f'uv tool install --python 3.{_MINOR - 1} --force "gflow-cli"',
    }
    base.update(overrides)
    return uc.UpdateReport(**base)  # type: ignore[arg-type]


class TestCommand:
    def test_text_says_why_and_how(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(cli_update, "run_update", lambda **_k: _report())
        res = CliRunner().invoke(main, ["update", "--check"])
        assert res.exit_code == 0, res.output
        assert f"needs Python {EXCLUDES_RUNNING}" in res.output
        assert f"--python 3.{_MINOR - 1}" in res.output
        assert "Run `gflow update` to upgrade." not in res.output

    def test_json_carries_the_requirement(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(cli_update, "run_update", lambda **_k: _report())
        payload = json.loads(CliRunner().invoke(main, ["update", "--check", "--json"]).output)
        assert payload["blocked_by_python"] == EXCLUDES_RUNNING
        assert payload["reinstall_command"].startswith("uv tool install --python")

    def test_json_is_null_when_nothing_blocks(self, monkeypatch: pytest.MonkeyPatch) -> None:
        clear = _report(blocked_by_python=None, reinstall_command=None)
        monkeypatch.setattr(cli_update, "run_update", lambda **_k: clear)
        payload = json.loads(CliRunner().invoke(main, ["update", "--check", "--json"]).output)
        assert payload["blocked_by_python"] is None

    def test_terminal_panel_names_the_python_not_gflow_update(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setattr(cli, "_stderr_is_terminal", lambda: True)
        notice = uc.UpdateNotice(
            installed=__version__,
            latest="999.0.0",
            needs_python="[red]<3.99",  # markup characters must not be interpreted
        )
        cli._print_update_notice(notice)
        err = capsys.readouterr().err
        assert "<3.99" in err
        assert "gflow update --check" in err
        assert "Run gflow update to upgrade" not in err
