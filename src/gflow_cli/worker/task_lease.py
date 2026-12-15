"""Per-task leases shared by queue execution and startup recovery."""

from __future__ import annotations

from pathlib import Path

from gflow_cli.profile_lease import ProfileLease


def task_lease(db_path: Path, task_id: str) -> ProfileLease:
    """Return the existing profile lease scoped to one task and database."""
    db_path = db_path.resolve()
    locks = db_path.with_name(f"{db_path.name}.task-locks")
    return ProfileLease(locks / task_id, lock_dir=locks)
