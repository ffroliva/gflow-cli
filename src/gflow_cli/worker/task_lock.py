"""Cross-process per-task file locks for live queue jobs (#2050).

A worker or MCP handler acquires a task's kernel advisory lock before (or
atomically with) transitioning its queue row to ``processing`` and holds it
until the task reaches a terminal state. Startup crash recovery probes the same
lock non-blockingly and skips any row whose owner is still alive; when a
process crashes, the OS releases the kernel lock immediately so recovery
settles the orphaned row on the next start.

Like :class:`gflow_cli.profile_lease.ProfileLease`, ``release()`` unlocks and
closes the file descriptor without unlinking the lock file so two processes
can never lock different inodes for the same task.
"""

from __future__ import annotations

import errno
import hashlib
import os
import sys
import threading
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from gflow_cli.errors import SecurityError
from gflow_cli.profile_lease import lock_nonblocking, unlock_file

if TYPE_CHECKING:
    from types import TracebackType

__all__ = ["TaskLock", "task_lock_path", "try_task_lock"]

# Documented kernel lock contention errnos across POSIX flock and Windows
# msvcrt.locking. Any other OSError (e.g. EFBIG, ENOSPC, EIO) propagates so
# callers never misclassify an I/O failure as a live task lock.
_CONTENTION_ERRNOS: frozenset[int] = frozenset(
    e
    for e in (
        errno.EACCES,
        errno.EAGAIN,
        getattr(errno, "EWOULDBLOCK", errno.EAGAIN),
        getattr(errno, "EDEADLOCK", errno.EACCES),
    )
)

# Process-local guard mirroring ProfileLease: guarantees same-process callers
# (e.g. an in-process recovery probe while an async task runs) observe lock
# contention deterministically across platforms.
_active_locks: set[Path] = set()
_active_guard = threading.Lock()


def task_lock_path(db_path: Path, task_id: str) -> Path:
    """Canonical lock-file path for *task_id* beside *db_path*."""
    canonical_db = db_path.expanduser().resolve()
    digest = hashlib.sha256(task_id.encode("utf-8")).hexdigest()[:32]
    return canonical_db.parent / f".{canonical_db.name}.task-locks" / f"{digest}.lock"


def _open_and_lock(lock_path: Path) -> int | None:
    """Open *lock_path* safely and take a non-blocking kernel lock, or return ``None``."""
    dir_mode = 0o777 if sys.platform == "win32" else 0o700
    lock_path.parent.mkdir(mode=dir_mode, parents=True, exist_ok=True)
    if lock_path.is_symlink():
        raise SecurityError(
            f"refusing to follow a symlinked task lock path: {lock_path}",
            remediation_hint="Remove the symlink at the task lock path and retry.",
        )

    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(lock_path, flags, 0o600)
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        if os.fstat(fd).st_size == 0:
            # Windows msvcrt.locking requires byte 0 to exist.
            os.write(fd, b"\0")
            os.lseek(fd, 0, os.SEEK_SET)
        try:
            lock_nonblocking(fd)
        except OSError as exc:
            if exc.errno in _CONTENTION_ERRNOS:
                os.close(fd)
                return None
            raise
    except BaseException:
        os.close(fd)
        raise
    return fd


class TaskLock:
    """Non-blocking exclusive lock for a single queue task across processes."""

    #: Mirrors ProfileLease: release() unlocks and closes without unlinking so
    #: concurrent openers always converge on the same inode.
    release_does_not_unlink_lock_file: bool = True

    def __init__(self, lock_path: Path, fd: int) -> None:
        self.lock_path = lock_path
        self._fd: int | None = fd

    @classmethod
    def try_acquire(cls, db_path: Path, task_id: str) -> TaskLock | None:
        """Acquire the per-task lock without waiting, or return ``None`` if held."""
        lock_path = task_lock_path(db_path, task_id)
        with _active_guard:
            if lock_path in _active_locks:
                return None
            _active_locks.add(lock_path)

        try:
            fd = _open_and_lock(lock_path)
        except BaseException:
            with _active_guard:
                _active_locks.discard(lock_path)
            raise

        if fd is None:
            with _active_guard:
                _active_locks.discard(lock_path)
            return None
        return cls(lock_path, fd)

    def release(self) -> None:
        """Release the kernel lock and unregister without unlinking the lock file."""
        if self._fd is None:
            return
        fd, self._fd = self._fd, None
        try:
            try:
                unlock_file(fd)
            finally:
                os.close(fd)
        finally:
            with _active_guard:
                _active_locks.discard(self.lock_path)

    def __enter__(self) -> TaskLock:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.release()


@contextmanager
def try_task_lock(db_path: Path, task_id: str) -> Generator[TaskLock | None]:
    """Context manager yielding an acquired :class:`TaskLock`, or ``None`` when held."""
    lock = TaskLock.try_acquire(db_path, task_id)
    try:
        yield lock
    finally:
        if lock is not None:
            lock.release()
