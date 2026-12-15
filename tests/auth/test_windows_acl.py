"""Windows ACL hardening for profile dirs (issue #472).

POSIX mode bits are a no-op on Windows, so a profile created under a
world-readable ``GFLOW_CLI_HOME`` inherits that visibility. ``auth login``
hardens the dir before the browser runs; the client's launch path runs a
marker-gated sweep so pre-#472 profiles get hardened on first open.
Non-Windows platforms are a documented no-op (mode bits already cover them).
"""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from gflow_cli import auth as auth_mod
from gflow_cli import winsec
from gflow_cli.errors import SecurityError

# Raw OEM-codepage bytes: a non-ASCII username must never poison the parse —
# the SID cell is pure ASCII (0x81 is undefined in cp1252 and invalid UTF-8).
_FAKE_WHOAMI_BYTES = (
    b'BENUTZERINFORMATIONEN\r\n\r\n"desk\x81top\\m\x81ller","S-1-5-21-111-222-333-1001"\r\n'
)


def _fake_run_factory(calls: list[list[str]], *, icacls_fails: bool = False) -> Any:
    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append(argv)
        if argv[0].endswith("whoami.exe"):
            return subprocess.CompletedProcess(argv, 0, stdout=_FAKE_WHOAMI_BYTES, stderr=b"")
        if icacls_fails:
            raise subprocess.CalledProcessError(5, argv, stderr=b"Access is denied.")
        return subprocess.CompletedProcess(argv, 0, stdout=b"", stderr=b"")

    return fake_run


def test_noop_off_windows(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(sys, "platform", "linux")

    def _boom(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("no subprocess may run off Windows")

    monkeypatch.setattr(subprocess, "run", _boom)
    assert winsec.restrict_dir_to_current_user(tmp_path) is False
    assert winsec.ensure_profile_hardened(tmp_path) is False


def test_windows_two_step_icacls_contract(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    calls: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", _fake_run_factory(calls))
    assert winsec.restrict_dir_to_current_user(tmp_path) is True

    whoami = next(c for c in calls if c[0].endswith("whoami.exe"))
    harden, reset = (c for c in calls if c[0].endswith("icacls.exe"))
    # Security controls use absolute System32 paths — never a PATH lookup.
    assert "System32" in whoami[0] and "System32" in harden[0]
    # Step 1: strip inheritance on the dir, grant ONLY the current user by SID
    # (parsed from raw OEM bytes — locale/codepage-safe).
    assert str(tmp_path) in harden
    assert "/inheritance:r" in harden
    assert "/grant:r" in harden
    assert "*S-1-5-21-111-222-333-1001:(OI)(CI)F" in harden
    assert "/t" not in harden  # verified empirically: /t here breaks file access
    # Step 2: reset children recursively so they inherit the single ACE.
    assert str(tmp_path / "*") in reset
    assert "/reset" in reset
    assert "/t" in reset


def test_icacls_failure_is_swallowed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Hardening is best-effort — a broken icacls must never fail the caller."""
    monkeypatch.setattr(sys, "platform", "win32")
    calls: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", _fake_run_factory(calls, icacls_fails=True))
    assert winsec.restrict_dir_to_current_user(tmp_path) is False


def test_ensure_is_marker_gated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    calls: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", _fake_run_factory(calls))
    assert winsec.ensure_profile_hardened(tmp_path) is True
    assert (tmp_path / winsec.ACL_MARKER).exists()
    n = len(calls)
    # Second call: one stat, zero subprocesses.
    assert winsec.ensure_profile_hardened(tmp_path) is False
    assert len(calls) == n


def test_ensure_writes_no_marker_on_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A failed hardening must stay retryable — no marker."""
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(subprocess, "run", _fake_run_factory([], icacls_fails=True))
    assert winsec.ensure_profile_hardened(tmp_path) is False
    assert not (tmp_path / winsec.ACL_MARKER).exists()


@pytest.mark.skipif(sys.platform != "win32", reason="real icacls only exists on Windows")
def test_real_icacls_round_trip(tmp_path: Path) -> None:
    """On a real Windows host: hardening succeeds and the dir stays usable."""
    target = tmp_path / "profile_acl"
    target.mkdir()
    (target / "Cookies").write_bytes(b"x")
    assert winsec.restrict_dir_to_current_user(target) is True
    # Still fully usable by the current user afterwards — the naive /t form
    # failed exactly this read (PermissionError), which is why two steps.
    (target / "after.txt").write_text("ok", encoding="utf-8")
    assert (target / "Cookies").read_bytes() == b"x"


@pytest.mark.asyncio
async def test_login_hardens_profile_dir_before_strategy_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order: list[str] = []

    def fake_ensure(path: Path) -> bool:
        order.append(f"harden:{path.name}")
        return True

    class FakeStrategy:
        async def login(self, pdir: Path, *, headless: bool = False) -> None:
            order.append("strategy")

    class FakeFactory:
        def create(self, browser: str) -> FakeStrategy:
            return FakeStrategy()

    monkeypatch.setattr(auth_mod, "ensure_profile_hardened", fake_ensure)
    monkeypatch.setattr(auth_mod, "AuthStrategyFactory", FakeFactory)
    await auth_mod.login("aclprof")
    assert order == ["harden:profile_aclprof", "strategy"]


@pytest.mark.asyncio
async def test_login_rejects_traversal_profile_name_before_any_mkdir(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A traversal name must fail BEFORE mkdir or any ACL rewrite — the
    strategies' own boundary checks run too late to guard those."""
    from gflow_cli.config import get_settings

    touched: list[str] = []
    monkeypatch.setattr(
        auth_mod, "ensure_profile_hardened", lambda p: touched.append(str(p)) or True
    )
    with pytest.raises(SecurityError):
        await auth_mod.login("x/../../evil")
    assert touched == []
    assert not (get_settings().home.parent / "evil").exists()


def test_create_owner_only_file_refuses_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(OSError, match="Windows only"):
        winsec.create_owner_only_file("gflow.db-wal")


def test_create_owner_only_file_passes_the_user_sid(monkeypatch: pytest.MonkeyPatch) -> None:
    created: list[tuple[str, str]] = []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(winsec, "_current_user_sid", lambda: "S-1-5-21-1-2-3-1001")
    monkeypatch.setattr(winsec._win_owner_only, "create", lambda p, s: created.append((p, s)))
    winsec.create_owner_only_file("gflow.db-wal")
    assert created == [("gflow.db-wal", "S-1-5-21-1-2-3-1001")]


def test_create_owner_only_file_reports_a_missing_sid_as_oserror(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_sid() -> str:
        raise subprocess.CalledProcessError(1, ["whoami.exe"])

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(winsec, "_current_user_sid", no_sid)
    with pytest.raises(OSError, match="SID unavailable"):
        winsec.create_owner_only_file("gflow.db-wal")


def _pretend_windows_creates(monkeypatch: pytest.MonkeyPatch, calls: list[list[str]]) -> None:
    """Windows with the native owner-only create stubbed to a plain exclusive create."""

    def create(path: str, _sid: str) -> os.stat_result:
        with Path(path).open("xb") as file:
            return os.fstat(file.fileno())

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(winsec, "_current_user_sid", lambda: "S-1-5-21-1-2-3-1001")
    monkeypatch.setattr(winsec._win_owner_only, "create", create)
    monkeypatch.setattr(subprocess, "run", _fake_run_factory(calls))


def test_a_file_created_owner_only_needs_no_icacls(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The create already sets the owner-only DACL, so hardening it again is skipped (#2011)."""
    calls: list[list[str]] = []
    _pretend_windows_creates(monkeypatch, calls)
    wal = str(tmp_path / "gflow.db-wal")
    winsec.create_owner_only_file(wal)
    assert winsec.harden_files_once((wal,)) is True
    assert calls == []


def test_a_created_file_replaced_later_is_still_hardened(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[list[str]] = []
    _pretend_windows_creates(monkeypatch, calls)
    wal = tmp_path / "gflow.db-wal"
    winsec.create_owner_only_file(str(wal))
    replacement = tmp_path / "other"
    replacement.write_bytes(b"")
    replacement.replace(wal)  # another file now holds the name
    assert winsec.harden_files_once((str(wal),)) is True
    assert [argv[1] for argv in calls if argv[0].endswith("icacls.exe")] == [str(wal)]


def test_creation_without_a_file_identity_leaves_hardening_enabled(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[list[str]] = []
    _pretend_windows_creates(monkeypatch, calls)

    def create_without_identity(path: str, _sid: str) -> None:
        with Path(path).open("xb"):
            pass

    monkeypatch.setattr(winsec._win_owner_only, "create", create_without_identity)
    wal = str(tmp_path / "gflow.db-wal")
    winsec.create_owner_only_file(wal)
    assert winsec.harden_files_once((wal,)) is True
    assert [argv[1] for argv in calls if argv[0].endswith("icacls.exe")] == [wal]


def test_a_failed_create_is_not_recorded_as_hardened(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[list[str]] = []
    _pretend_windows_creates(monkeypatch, calls)
    wal = tmp_path / "gflow.db-wal"
    wal.write_bytes(b"frames")
    with pytest.raises(FileExistsError):
        winsec.create_owner_only_file(str(wal))
    assert winsec.harden_files_once((str(wal),)) is True
    assert [argv[1] for argv in calls if argv[0].endswith("icacls.exe")] == [str(wal)]


def test_ephemeral_creates_keep_the_acl_cache_bounded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Random temp files (dotenv, model catalog) must not grow _file_acl_cache without bound."""
    calls: list[list[str]] = []
    _pretend_windows_creates(monkeypatch, calls)
    evicted = tmp_path / "evicted.db"
    hot = tmp_path / "hot.db"
    winsec.create_owner_only_file(str(evicted))
    winsec.create_owner_only_file(str(hot))

    # Simulate ephemeral staging files that are created once, renamed, and never hardened again.
    counter = 0

    def fake_temp_create(_path: str, _sid: str) -> Any:
        nonlocal counter
        counter += 1
        return SimpleNamespace(
            st_mode=stat.S_IFREG | 0o600,
            st_dev=1,
            st_ino=counter,
            st_ctime_ns=counter,
            st_birthtime_ns=counter,
        )

    monkeypatch.setattr(winsec._win_owner_only, "create", fake_temp_create)

    for i in range(200):
        winsec.create_owner_only_file(str(tmp_path / f".staging.{i:04x}.tmp"))
    # Touching hot keeps it resident ahead of older temp entries.
    assert winsec.harden_files_once((str(hot),)) is True
    for i in range(200, 320):
        winsec.create_owner_only_file(str(tmp_path / f".staging.{i:04x}.tmp"))

    assert len(winsec._file_acl_cache) <= 256
    assert winsec.harden_files_once((str(hot),)) is True
    assert calls == []
    # Evicting an old entry is fail-safe: it simply runs icacls again.
    assert winsec.harden_files_once((str(evicted),)) is True
    assert [argv[1] for argv in calls if argv[0].endswith("icacls.exe")] == [str(evicted)]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows native CreateFileW handle")
def test_win_owner_only_closes_handle_if_open_osfhandle_raises(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A non-OSError from open_osfhandle must still close the exclusive handle."""
    import msvcrt

    from gflow_cli import _win_owner_only

    sid = winsec._current_user_sid()
    target = tmp_path / "leaked.db-wal"

    def boom(_handle: int, _flags: int) -> int:
        raise ValueError("unexpected handle conversion failure")

    monkeypatch.setattr(msvcrt, "open_osfhandle", boom)
    with pytest.raises(ValueError, match="unexpected handle conversion failure"):
        _win_owner_only.create(str(target), sid)
    # CreateFileW uses dwShareMode=0, so a leaked handle blocks unlinking with PermissionError.
    target.unlink()
    assert not target.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows native CreateFileW handle")
def test_win_owner_only_returns_none_and_closes_handle_on_metadata_oserror(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Metadata OSErrors degrade to None without leaving the exclusive handle open."""
    import msvcrt

    from gflow_cli import _win_owner_only

    sid = winsec._current_user_sid()

    first = tmp_path / "no-fd.db-wal"

    def no_fd(_handle: int, _flags: int) -> int:
        raise OSError("CRT fd table full")

    with monkeypatch.context() as ctx:
        ctx.setattr(msvcrt, "open_osfhandle", no_fd)
        assert _win_owner_only.create(str(first), sid) is None
    first.unlink()

    second = tmp_path / "no-stat.db-wal"

    def no_stat(_fd: int) -> os.stat_result:
        raise OSError("fstat unavailable")

    with monkeypatch.context() as ctx:
        ctx.setattr(os, "fstat", no_stat)
        assert _win_owner_only.create(str(second), sid) is None
    second.unlink()
