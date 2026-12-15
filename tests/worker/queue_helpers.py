from __future__ import annotations

from gflow_cli.worker.queue import QueueRepository, QueueTask


def claim_and_release_task(repo: QueueRepository, task_id: str, claimant: str) -> QueueTask | None:
    """Leave a claimed row behind as if its worker had crashed."""
    with repo.hold_task(task_id, claimant) as task:
        return task
