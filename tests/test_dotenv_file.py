"""Dotenv file adapter: read, quote, and atomic owner-only edits of one key (#1726)."""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path
from typing import Any

import pytest
from dotenv import dotenv_values

from gflow_cli import dotenv_file
from gflow_cli.errors import ConfigurationError, legacy_exit_code_for

CRLF_FILE = (
    b"# gflow settings\r\n"
    b"\r\n"
    b'export GFLOW_CLI_UI_MODE="agent" # inline note\r\n'
    b"GFLOW_CLI_MAX_CREDITS=5\r\n"
    b"GFLOW_CLI_LLM_MODEL='m 1'\r\n"
    b"# trailing comment\r\n"
)


def _write(path: Path, data: bytes) -> Path:
    path.write_bytes(data)
    return path


def _leftovers(directory: Path, keep: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir() if p != keep)


# S11 — only the key's line changes; every other byte and every line ending is kept.
def test_set_on_crlf_file_changes_only_that_line(tmp_path: Path) -> None:
    env = _write(tmp_path / ".env", CRLF_FILE)
    assert dotenv_file.write(env, ["GFLOW_CLI_MAX_CREDITS"], "GFLOW_CLI_MAX_CREDITS", "9") is True
    assert env.read_bytes() == CRLF_FILE.replace(b"CREDITS=5\r\n", b"CREDITS=9\r\n")


def test_set_matches_names_case_insensitively_and_removes_every_spelling(tmp_path: Path) -> None:
    env = _write(
        tmp_path / ".env",
        b"gflow_cli_daemon_token=a\nKEEP=1\nGFLOW_DAEMON_TOKEN=b\n",
    )
    names = ["GFLOW_CLI_DAEMON_TOKEN", "GFLOW_DAEMON_TOKEN"]
    dotenv_file.write(env, names, "GFLOW_DAEMON_TOKEN", "c")
    assert env.read_bytes() == b"GFLOW_DAEMON_TOKEN=c\nKEEP=1\n"


def test_unset_removes_every_matching_line_and_keeps_the_rest(tmp_path: Path) -> None:
    env = _write(tmp_path / ".env", CRLF_FILE)
    assert dotenv_file.write(env, ["GFLOW_CLI_UI_MODE"], "GFLOW_CLI_UI_MODE", None) is True
    assert env.read_bytes() == CRLF_FILE.replace(
        b'export GFLOW_CLI_UI_MODE="agent" # inline note\r\n', b""
    )


def test_set_keeps_the_blank_line_before_the_replaced_key(tmp_path: Path) -> None:
    env = _write(tmp_path / ".env", CRLF_FILE)
    dotenv_file.write(env, ["GFLOW_CLI_UI_MODE"], "GFLOW_CLI_UI_MODE", "classic")
    assert env.read_bytes() == CRLF_FILE.replace(
        b'export GFLOW_CLI_UI_MODE="agent" # inline note\r\n', b"GFLOW_CLI_UI_MODE=classic\r\n"
    )


# S12 —a new key in a file without a trailing newline uses the file's ending.
@pytest.mark.parametrize("ending", [b"\n", b"\r\n"])
def test_append_to_file_without_trailing_newline(tmp_path: Path, ending: bytes) -> None:
    env = _write(tmp_path / ".env", b"# c" + ending + b"A=1")
    dotenv_file.write(env, ["B"], "B", "2")
    assert env.read_bytes() == b"# c" + ending + b"A=1" + ending + b"B=2" + ending


def test_set_creates_missing_file_and_parent(tmp_path: Path) -> None:
    env = tmp_path / "home" / ".env"
    assert dotenv_file.write(env, ["A"], "A", "1") is True
    assert env.read_bytes() == b"A=1\n"


# S13 — dotenv_values (what Settings uses) reads back exactly the value written.
@pytest.mark.parametrize(
    "value",
    [
        "",
        "plain",
        "with space",
        "hash # here",
        "#start",
        "it's",
        'say "hi"',
        "$HOME and $PATH",
        "${unclosed",
        "back\\slash\\",
        "\\'mixed\\\\'",
        "https://user:p%40ss@proxy:8080",
        "C:\\Users\\me\\gflow",
        "~/gflow",
        " lead and trail ",
        "ünïcode",
        "a=b",
    ],
)
def test_quoted_value_round_trips_through_dotenv_values(tmp_path: Path, value: str) -> None:
    env = tmp_path / ".env"
    dotenv_file.write(env, ["K"], "K", value)
    assert dotenv_values(env, encoding="utf-8")["K"] == value
    assert dotenv_file.read(env) == {"K": value}


@pytest.mark.parametrize("value", ["abc", "a-b_c.d/e:f@g,h+i=j%k", "-1", "0.5"])
def test_quote_leaves_safe_values_bare(value: str) -> None:
    assert dotenv_file.quote(value) == value


# S5 — CR, LF and NUL cannot be represented on one dotenv line.
@pytest.mark.parametrize("value", ["a\nb", "a\rb", "a\x00b"])
def test_quote_refuses_line_breaks_and_nul(value: str) -> None:
    with pytest.raises(ValueError, match="CR, LF or NUL"):
        dotenv_file.quote(value)


# python-dotenv expands ${NAME} even inside single quotes and has no escape for it.
@pytest.mark.parametrize("value", ["${HOME}", "x${GFLOW_UNSET_FOR_TEST}y", "${A:-b}"])
def test_quote_refuses_interpolation_references(value: str) -> None:
    with pytest.raises(ValueError, match=r"\$\{NAME\}"):
        dotenv_file.quote(value)


def test_write_refuses_line_break_and_leaves_file_untouched(tmp_path: Path) -> None:
    env = _write(tmp_path / ".env", CRLF_FILE)
    with pytest.raises(ValueError, match="CR, LF or NUL"):
        dotenv_file.write(env, ["A"], "A", "x\ny")
    assert env.read_bytes() == CRLF_FILE
    assert _leftovers(tmp_path, env) == []


def test_read_missing_file_is_empty(tmp_path: Path) -> None:
    assert dotenv_file.read(tmp_path / "absent" / ".env") == {}


def test_read_returns_keys_and_raw_values(tmp_path: Path) -> None:
    env = _write(tmp_path / ".env", CRLF_FILE + b"BARE\r\n")
    assert dotenv_file.read(env) == {
        "GFLOW_CLI_UI_MODE": "agent",
        "GFLOW_CLI_MAX_CREDITS": "5",
        "GFLOW_CLI_LLM_MODEL": "m 1",
        "BARE": None,
    }


def test_read_expands_references_as_settings_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SOME_ENV", "from-env")
    env = _write(tmp_path / ".env", b"A=x\nB=${A}y\nC=${SOME_ENV}\n")
    assert dotenv_file.read(env) == dotenv_values(env)
    assert dotenv_file.read(env)["B"] == "xy"


# S14 — a crash before the replace leaves the original intact and no temp file.
def test_failed_replace_keeps_original_and_removes_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _write(tmp_path / ".env", CRLF_FILE)

    def crash(src: Any, dst: Any) -> None:
        raise OSError(5, "simulated crash")

    monkeypatch.setattr(dotenv_file.os, "replace", crash)
    with pytest.raises(ConfigurationError) as info:
        dotenv_file.write(env, ["GFLOW_CLI_MAX_CREDITS"], "GFLOW_CLI_MAX_CREDITS", "9")
    assert legacy_exit_code_for(info.value) == 11
    assert str(env) in info.value.detail
    assert env.read_bytes() == CRLF_FILE
    assert _leftovers(tmp_path, env) == []


def test_replace_is_retried_once_on_permission_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _write(tmp_path / ".env", b"A=1\n")
    real = os.replace
    calls: list[str] = []

    def flaky(src: Any, dst: Any) -> None:
        calls.append(str(src))
        if len(calls) == 1:
            raise PermissionError(13, "locked")
        real(src, dst)

    monkeypatch.setattr(dotenv_file.os, "replace", flaky)
    monkeypatch.setattr(dotenv_file.time, "sleep", lambda _s: None)
    dotenv_file.write(env, ["A"], "A", "2")
    assert len(calls) == 2
    assert env.read_bytes() == b"A=2\n"


# S15 — every write uses a fresh random temp name in the same directory; last writer wins.
def test_temp_names_are_random_and_last_writer_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = tmp_path / ".env"
    real = os.replace
    sources: list[Path] = []

    def record(src: Any, dst: Any) -> None:
        sources.append(Path(src))
        real(src, dst)

    monkeypatch.setattr(dotenv_file.os, "replace", record)
    dotenv_file.write(env, ["A"], "A", "1")
    dotenv_file.write(env, ["A"], "A", "2")
    assert len({s.name for s in sources}) == 2
    assert all(s.parent == tmp_path for s in sources)
    assert env.read_bytes() == b"A=2\n"
    assert _leftovers(tmp_path, env) == []


# S16 — POSIX: the written file is 0600 whatever the umask or the previous mode.
@pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits")
def test_written_file_is_0600_on_posix(tmp_path: Path) -> None:
    env = _write(tmp_path / ".env", b"A=1\n")
    env.chmod(0o644)
    old = os.umask(0o022)
    try:
        dotenv_file.write(env, ["A"], "A", "2")
    finally:
        os.umask(old)
    assert stat.S_IMODE(env.stat().st_mode) == 0o600


# S17 — Windows: the DACL grants only the current user.
@pytest.mark.skipif(sys.platform != "win32", reason="Windows DACLs")
def test_written_file_is_owner_only_on_windows(tmp_path: Path) -> None:
    from tests.data.test_store import _assert_single_user_acl, _win_current_user

    env = _write(tmp_path / ".env", b"A=1\n")
    dotenv_file.write(env, ["A"], "A", "2")
    _assert_single_user_acl(env, _win_current_user())
    assert env.read_bytes() == b"A=2\n"


# S18 — owner-only cannot be applied: fail closed, exit 11, original intact.
def test_owner_only_failure_refuses_and_keeps_original(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _write(tmp_path / ".env", CRLF_FILE)

    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError("current user SID unavailable")

    if sys.platform == "win32":
        monkeypatch.setattr(dotenv_file.winsec, "create_owner_only_file", refuse)
    else:
        monkeypatch.setattr(dotenv_file.os, "open", refuse)
    with pytest.raises(ConfigurationError) as info:
        dotenv_file.write(env, ["A"], "A", "1")
    assert legacy_exit_code_for(info.value) == 11
    assert str(env) in info.value.detail
    assert "owner-only" in info.value.detail
    assert env.read_bytes() == CRLF_FILE
    assert _leftovers(tmp_path, env) == []


# S19 — a symlinked target is refused, naming the path.
def test_symlink_target_is_refused(tmp_path: Path) -> None:
    real = _write(tmp_path / "real.env", b"A=1\n")
    link = tmp_path / ".env"
    try:
        link.symlink_to(real)
    except OSError:
        pytest.skip("symlinks unavailable on this host")
    with pytest.raises(ConfigurationError) as info:
        dotenv_file.write(link, ["A"], "A", "2")
    assert legacy_exit_code_for(info.value) == 11
    assert str(link) in info.value.detail
    assert real.read_bytes() == b"A=1\n"
    assert link.is_symlink()


# S20 — POSIX: a file owned by another user is refused.
@pytest.mark.skipif(sys.platform == "win32", reason="POSIX ownership")
def test_file_owned_by_another_uid_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _write(tmp_path / ".env", b"A=1\n")
    real_stat = os.stat
    other = os.getuid() + 1  # type: ignore[attr-defined,unused-ignore]

    def foreign(path: Any, *args: Any, **kwargs: Any) -> Any:
        result = real_stat(path, *args, **kwargs)
        if Path(path) == env:
            fields = list(result)
            fields[stat.ST_UID] = other
            return os.stat_result(fields)
        return result

    monkeypatch.setattr(dotenv_file.os, "stat", foreign)
    with pytest.raises(ConfigurationError) as info:
        dotenv_file.write(env, ["A"], "A", "2")
    assert legacy_exit_code_for(info.value) == 11
    assert str(env) in info.value.detail
    assert env.read_bytes() == b"A=1\n"


# S21 — unreadable, non-UTF-8, or an unwritable location: exit 11 with the path.
def test_non_utf8_file_is_refused_with_the_path(tmp_path: Path) -> None:
    env = _write(tmp_path / ".env", b"GFLOW_CLI_LLM_API_KEY=\xff\xfesecret\n")
    for call in (lambda: dotenv_file.read(env), lambda: dotenv_file.write(env, ["A"], "A", "1")):
        with pytest.raises(ConfigurationError) as info:
            call()
        assert legacy_exit_code_for(info.value) == 11
        assert str(env) in info.value.detail
        assert "UTF-8" in info.value.detail
        assert "secret" not in info.value.detail
        assert info.value.remediation_hint != ConfigurationError._default_remediation
    assert env.read_bytes() == b"GFLOW_CLI_LLM_API_KEY=\xff\xfesecret\n"


def test_unreadable_path_is_refused_with_the_path(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.mkdir()
    with pytest.raises(ConfigurationError) as info:
        dotenv_file.read(env)
    assert legacy_exit_code_for(info.value) == 11
    assert str(env) in info.value.detail


def test_unwritable_location_is_refused_with_the_path(tmp_path: Path) -> None:
    blocker = _write(tmp_path / "home", b"not a directory")
    env = blocker / ".env"
    with pytest.raises(ConfigurationError) as info:
        dotenv_file.write(env, ["A"], "A", "1")
    assert legacy_exit_code_for(info.value) == 11
    assert str(env) in info.value.detail


# S45 — unset of an absent key or an absent file is a no-op that creates nothing.
def test_unset_absent_file_creates_nothing(tmp_path: Path) -> None:
    env = tmp_path / "home" / ".env"
    assert dotenv_file.write(env, ["A"], "A", None) is False
    assert not env.parent.exists()


def test_unset_absent_key_leaves_file_untouched(tmp_path: Path) -> None:
    env = _write(tmp_path / ".env", CRLF_FILE)
    before = env.stat().st_mtime_ns
    assert dotenv_file.write(env, ["NOPE"], "NOPE", None) is False
    assert env.read_bytes() == CRLF_FILE
    assert env.stat().st_mtime_ns == before


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX writes through the creating fd")
def test_temp_file_is_written_through_its_descriptor_not_reopened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _write(tmp_path / ".env", CRLF_FILE)

    def guarded(file: Any, *args: Any, **kwargs: Any) -> Any:
        if str(file).endswith(".tmp"):
            raise AssertionError("the temp file was reopened by path")
        return open(file, *args, **kwargs)

    monkeypatch.setattr(dotenv_file, "open", guarded, raising=False)
    assert dotenv_file.write(env, ["GFLOW_CLI_MAX_CREDITS"], "GFLOW_CLI_MAX_CREDITS", "9")
    assert b"GFLOW_CLI_MAX_CREDITS=9\r\n" in env.read_bytes()


def test_failed_temp_cleanup_does_not_mask_the_write_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _write(tmp_path / ".env", CRLF_FILE)

    def denied(*_args: Any, **_kwargs: Any) -> None:
        raise PermissionError(13, "denied")

    monkeypatch.setattr(dotenv_file.os, "replace", denied)
    monkeypatch.setattr(dotenv_file.time, "sleep", lambda _s: None)
    monkeypatch.setattr(Path, "unlink", denied)
    with pytest.raises(ConfigurationError) as info:
        dotenv_file.write(env, ["GFLOW_CLI_MAX_CREDITS"], "GFLOW_CLI_MAX_CREDITS", "9")
    assert legacy_exit_code_for(info.value) == 11
