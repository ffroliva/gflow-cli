"""One run of a manifest at a time, across processes (#1459, #1797)."""

from __future__ import annotations

import os
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from gflow_cli.errors import ConfigurationError
from gflow_cli.profile_lease import (
    _lock_nonblocking,  # pyright: ignore[reportPrivateUsage]
    _unlock,  # pyright: ignore[reportPrivateUsage]
)


def lock_file(manifest_path: Path) -> Path:
    return manifest_path.with_name(f".{manifest_path.stem}.lock")


@contextmanager
def run_lock(manifest_path: Path, owner: str, *, label: str = "Movie run") -> Generator[None]:
    """Hold the run lock of *manifest_path*, or raise ConfigurationError naming its holder.

    The lock is a file beside the manifest (two manifests in one folder run independently).
    Its kernel lock on byte 0 is released when its holder exits, so a crashed run never
    blocks a resume; the owner (a task id) is written after it for the refusal message.
    """
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_file(manifest_path), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            _lock_nonblocking(fd)
        except OSError:
            os.lseek(fd, 1, os.SEEK_SET)
            holder = os.read(fd, 128).decode("utf-8", "replace").strip() or "unknown"
            raise ConfigurationError(
                detail=(
                    f"{label} {manifest_path.parent.name}/{manifest_path.name} is already "
                    f"running (task {holder})."
                ),
                remediation_hint="Wait for that task to finish, or cancel it, then call again.",
            ) from None
        os.lseek(fd, 1, os.SEEK_SET)
        os.write(fd, owner.encode("utf-8")[:128].ljust(128))
        try:
            yield
        finally:
            _unlock(fd)
    finally:
        os.close(fd)
