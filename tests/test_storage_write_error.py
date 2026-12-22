"""#1091: an output path gflow cannot write is a classified error, not "Unexpected error".

The raw ``OSError`` from ``storage._write_local`` used to reach the CLI's catch-all, which
told the user to file a bug for a run that had generated fine (#1035 salvaged it).
"""

from __future__ import annotations

import asyncio
import errno
import os
import stat
from pathlib import Path

import pytest

from gflow_cli import storage
from gflow_cli.errors import EXIT_CODE_MAP, ConfigurationError, is_retryable
from gflow_cli.storage import write_asset_async


def test_an_unwritable_output_path_raises_a_classified_error(tmp_path: Path) -> None:
    blocker = tmp_path / "not-a-dir"
    blocker.write_bytes(b"x")  # mkdir of a child fails with an OSError on every OS
    target = blocker / "sub" / "image.png"

    with pytest.raises(ConfigurationError) as info:
        asyncio.run(write_asset_async(target, b"png"))

    err = info.value
    assert isinstance(err.__cause__, OSError)
    assert err.detail.startswith("Could not write the output file (")
    assert str(tmp_path) not in err.detail  # the detail is persisted to the catalog
    assert "--out" in err.remediation_hint
    assert next(c for cls, c in EXIT_CODE_MAP.items() if isinstance(err, cls)) == 11
    assert not is_retryable(err)


def test_interrupted_local_write_keeps_existing_file_and_cleans_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2074: an interrupted write never truncates the existing file or leaves temp files."""
    target = tmp_path / "image.png"
    target.write_bytes(b"original-bytes")

    real_fdopen = os.fdopen

    def failing_fdopen(fd: int, mode: str = "r", *args: object, **kwargs: object) -> object:
        handle = real_fdopen(fd, mode, *args, **kwargs)  # type: ignore[call-overload]
        real_write = handle.write

        def boom_write(_data: bytes) -> int:
            real_write(b"partial")
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(handle, "write", boom_write)
        return handle

    monkeypatch.setattr(os, "fdopen", failing_fdopen)
    # The staged path, also where the platform would write in place.
    monkeypatch.setattr(storage, "_adopt_access", lambda *_args: True)

    with pytest.raises(ConfigurationError):
        asyncio.run(write_asset_async(target, b"replacement-bytes"))

    assert target.read_bytes() == b"original-bytes"
    assert [p.name for p in tmp_path.iterdir()] == ["image.png"]


def test_close_failure_still_unlinks_temp_and_keeps_existing_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Temp file is unlinked even when handle.close() raises on exit."""
    target = tmp_path / "image.png"
    target.write_bytes(b"original-bytes")

    real_fdopen = os.fdopen

    class _FailingCloseWrapper:
        def __init__(self, inner: object) -> None:
            self._inner = inner

        def write(self, data: bytes) -> int:
            return self._inner.write(data)  # type: ignore[attr-defined,no-any-return]

        def flush(self) -> None:
            self._inner.flush()  # type: ignore[attr-defined]

        def close(self) -> None:
            self._inner.close()  # type: ignore[attr-defined]
            raise OSError(28, "delayed flush error on close")

        def __enter__(self) -> _FailingCloseWrapper:
            return self

        def __exit__(self, *_exc: object) -> None:
            self.close()

    def failing_close_fdopen(fd: int, mode: str = "r", *args: object, **kwargs: object) -> object:
        return _FailingCloseWrapper(real_fdopen(fd, mode, *args, **kwargs))  # type: ignore[call-overload]

    monkeypatch.setattr(os, "fdopen", failing_close_fdopen)
    monkeypatch.setattr(storage, "_adopt_access", lambda *_args: True)

    with pytest.raises(ConfigurationError):
        asyncio.run(write_asset_async(target, b"replacement-bytes"))

    assert target.read_bytes() == b"original-bytes"
    assert [p.name for p in tmp_path.iterdir()] == ["image.png"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX file mode bits are not enforced on Windows")
def test_local_write_uses_umask_for_new_files_and_preserves_existing_mode(
    tmp_path: Path,
) -> None:
    old_umask = os.umask(0o022)
    try:
        fresh = tmp_path / "fresh.png"
        asyncio.run(write_asset_async(fresh, b"fresh"))
        assert stat.S_IMODE(fresh.stat().st_mode) == 0o644

        existing = tmp_path / "existing.png"
        existing.write_bytes(b"old")
        os.chmod(existing, 0o640)
        asyncio.run(write_asset_async(existing, b"new"))
        assert existing.read_bytes() == b"new"
        assert stat.S_IMODE(existing.stat().st_mode) == 0o640
    finally:
        os.umask(old_umask)


@pytest.mark.parametrize(("existing_mode", "expected"), [(0o640, 0o600), (None, 0o666)])
def test_staging_file_is_created_owner_only_when_it_replaces_a_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, existing_mode: int | None, expected: int
) -> None:
    """#2074: bytes replacing a file are staged owner-only; a new file gets the umask default."""
    monkeypatch.setattr(storage, "_existing_posix_mode", lambda _path: existing_mode)
    real_open = os.open
    created: list[int] = []

    def spy_open(path: str | Path, flags: int, mode: int = 0o777, **kwargs: int) -> int:
        if Path(path).name.startswith(".gflow-write-"):
            created.append(mode)
        return real_open(path, flags, mode, **kwargs)

    monkeypatch.setattr(os, "open", spy_open)

    asyncio.run(write_asset_async(tmp_path / "image.png", b"new"))

    assert created == [expected]


def test_the_posix_acl_is_copied_before_the_bytes_are_staged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A replaced file keeps its access ACL, set while the staging file is still empty."""
    target = tmp_path / "image.png"
    target.write_bytes(b"old")
    staged_size: list[int] = []

    def fake_getxattr(path: Path, name: str) -> bytes:
        assert (path, name) == (target, "system.posix_acl_access")
        return b"acl"

    def fake_setxattr(path: Path, name: str, value: bytes) -> None:
        assert (name, value) == ("system.posix_acl_access", b"acl")
        staged_size.append(path.stat().st_size)

    monkeypatch.setattr(storage, "_existing_posix_mode", lambda _path: 0o660)
    monkeypatch.setattr(os, "chown", lambda *_args: None, raising=False)
    monkeypatch.setattr(os, "getxattr", fake_getxattr, raising=False)
    monkeypatch.setattr(os, "setxattr", fake_setxattr, raising=False)

    asyncio.run(write_asset_async(target, b"new"))

    assert staged_size == [0]
    assert target.read_bytes() == b"new"


@pytest.mark.parametrize(
    ("call", "error"),
    [
        ("chown", PermissionError(errno.EPERM, "not the owner")),
        ("getxattr", PermissionError(errno.EACCES, "denied")),
    ],
    ids=["ownership", "unreadable-acl"],
)
def test_a_file_whose_access_cannot_be_taken_over_is_written_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, call: str, error: OSError
) -> None:
    """Replacing it would publish the bytes under another owner or without its ACL."""
    target = tmp_path / "image.png"
    target.write_bytes(b"old")
    inode = target.stat().st_ino

    def refuse(*_args: object) -> None:
        raise error

    monkeypatch.setattr(storage, "_existing_posix_mode", lambda _path: 0o640)
    monkeypatch.setattr(os, "chown", lambda *_args: None, raising=False)
    monkeypatch.setattr(os, call, refuse, raising=False)

    asyncio.run(write_asset_async(target, b"new"))

    assert (target.read_bytes(), target.stat().st_ino) == (b"new", inode)
    assert [p.name for p in tmp_path.iterdir()] == ["image.png"]


def test_an_inherited_acl_is_removed_when_the_replaced_file_has_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A default ACL on the folder must not add grants the replaced file did not have."""
    target = tmp_path / "image.png"
    target.write_bytes(b"old")
    removed: list[str] = []

    def no_acl(*_args: object) -> bytes:
        raise OSError(errno.ENODATA, "no ACL")

    def remove(path: Path, name: str) -> None:
        removed.append(f"{path.suffix} {name}")

    monkeypatch.setattr(storage, "_existing_posix_mode", lambda _path: 0o640)
    monkeypatch.setattr(os, "chown", lambda *_args: None, raising=False)
    monkeypatch.setattr(os, "getxattr", no_acl, raising=False)
    monkeypatch.setattr(os, "removexattr", remove, raising=False)

    asyncio.run(write_asset_async(target, b"new"))

    assert removed == [".tmp system.posix_acl_access"]
    assert target.read_bytes() == b"new"


@pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW"), reason="POSIX open flag")
def test_the_in_place_write_does_not_follow_a_link_swapped_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In a shared folder the file's owner can swap it for a link after it was inspected."""
    target = tmp_path / "image.png"
    target.write_bytes(b"old")
    victim = tmp_path / "victim"
    victim.write_bytes(b"keep")

    def swap_then_refuse(*_args: object) -> bool:
        target.unlink()
        target.symlink_to(victim)
        return False

    monkeypatch.setattr(storage, "_existing_posix_mode", lambda _path: 0o640)
    monkeypatch.setattr(storage, "_adopt_access", swap_then_refuse)

    with pytest.raises((ConfigurationError, OSError)):
        asyncio.run(write_asset_async(target, b"new"))

    assert victim.read_bytes() == b"keep"


def test_the_in_place_write_creates_a_target_that_vanished(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file removed after it was inspected must not cost the output."""
    target = tmp_path / "image.png"

    def refuse(*_args: object) -> None:
        raise PermissionError(errno.EPERM, "gone")

    monkeypatch.setattr(storage, "_existing_posix_mode", lambda _path: 0o640)
    monkeypatch.setattr(os, "chown", refuse, raising=False)

    asyncio.run(write_asset_async(target, b"new"))

    assert target.read_bytes() == b"new"


def _refuse_replace_over(monkeypatch: pytest.MonkeyPatch, target: Path) -> None:
    """Make ``os.replace`` onto *target* fail as Windows does for a file held open."""
    real_replace = os.replace

    def replace(src: str | Path, dst: str | Path) -> None:
        if Path(dst) == target:
            raise PermissionError(13, "Access is denied")
        real_replace(src, dst)

    monkeypatch.setattr(storage, "_WINDOWS", True)
    monkeypatch.setattr(os, "replace", replace)


def test_refused_replace_copies_over_the_existing_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "image.png"
    target.write_bytes(b"original-bytes")
    _refuse_replace_over(monkeypatch, target)

    asyncio.run(write_asset_async(target, b"replacement-bytes"))

    assert target.read_bytes() == b"replacement-bytes"
    assert [p.name for p in tmp_path.iterdir()] == ["image.png"]


def test_held_staging_file_does_not_fail_a_written_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2074: a scanner holding the temp file does not turn a written output into an error."""
    target = tmp_path / "image.png"
    target.write_bytes(b"original-bytes")
    _refuse_replace_over(monkeypatch, target)
    real_unlink = Path.unlink

    def unlink(path: Path, missing_ok: bool = False) -> None:
        if path.name.startswith(".gflow-write-"):
            raise PermissionError(13, "held by another process")
        real_unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)

    asyncio.run(write_asset_async(target, b"replacement-bytes"))

    assert target.read_bytes() == b"replacement-bytes"


def test_a_platform_that_cannot_read_the_acl_writes_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """macOS has ``chown`` and no ``getxattr``: a replaced file would lose its ACL."""
    target = tmp_path / "image.png"
    target.write_bytes(b"old")
    inode = target.stat().st_ino
    monkeypatch.setattr(storage, "_existing_posix_mode", lambda _path: 0o640)
    monkeypatch.setattr(os, "chown", lambda *_args: None, raising=False)
    monkeypatch.delattr(os, "getxattr", raising=False)

    asyncio.run(write_asset_async(target, b"new"))

    assert (target.read_bytes(), target.stat().st_ino) == (b"new", inode)
    assert [p.name for p in tmp_path.iterdir()] == ["image.png"]


def test_a_writable_file_in_a_folder_that_refuses_new_files_is_written_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "image.png"
    target.write_bytes(b"old")
    inode = target.stat().st_ino
    real_open = os.open

    def refuse_staging(path: Path, flags: int, mode: int = 0o777, **kwargs: int) -> int:
        if Path(path).name.startswith(".gflow-write-"):
            raise PermissionError(errno.EACCES, "denied")
        return real_open(path, flags, mode, **kwargs)

    monkeypatch.setattr(storage, "_existing_posix_mode", lambda _path: 0o640)
    monkeypatch.setattr(os, "open", refuse_staging)

    asyncio.run(write_asset_async(target, b"new"))

    assert (target.read_bytes(), target.stat().st_ino) == (b"new", inode)
