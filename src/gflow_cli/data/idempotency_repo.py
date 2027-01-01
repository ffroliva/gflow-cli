"""CLI ``--idempotency-key`` records in the local catalog (#2238).

The CLI half of #2238. Unlike the MCP tools (which key a worker-queue row), a CLI
generation command runs in-process without a queue row, so the keyed attempt and its
recorded outcome live in this small table. ``key_id`` is the SHA-256 of the caller's key;
the raw key is never stored. The primary key is what decides a race between two processes
that share one ``GFLOW_CLI_HOME``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast

from gflow_cli.data.store import DataStore
from gflow_cli.errors import DataStoreError

_ROUTE = "data.cli_idempotency"


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


@dataclass(frozen=True)
class IdempotencyRecord:
    key_id: str
    request_sha256: str
    status: str  # "running" | "completed" | "failed"
    exit_code: int | None
    stdout: str
    stderr: str
    created_at: str
    updated_at: str


_COLUMNS = "key_id, request_sha256, status, exit_code, stdout, stderr, created_at, updated_at"
_Row = tuple[str, str, str, int | None, str, str, str, str]


def _row_to_record(row: _Row) -> IdempotencyRecord:
    return IdempotencyRecord(
        key_id=row[0],
        request_sha256=row[1],
        status=row[2],
        exit_code=row[3],
        stdout=row[4],
        stderr=row[5],
        created_at=row[6],
        updated_at=row[7],
    )


class CliIdempotencyRepository:
    """Claim, finish and discard CLI idempotency rows in one ``DataStore``."""

    def __init__(self, store: DataStore) -> None:
        self._store = store

    def claim(self, key_id: str, request_sha256: str) -> tuple[bool, IdempotencyRecord]:
        """Insert a ``running`` row unless ``key_id`` already has one.

        Returns ``(inserted, record)``: ``inserted`` is True for the caller that won the
        row; False means an earlier or concurrent call owns it. The immediate transaction
        plus the primary key make two processes agree on exactly one winner.
        """
        now = _utc_now()
        with self._store.transaction(immediate=True):
            cursor = self._store.conn.execute(
                """
                INSERT INTO cli_idempotency(
                    key_id, request_sha256, status, exit_code, stdout, stderr,
                    created_at, updated_at
                )
                VALUES (?, ?, 'running', NULL, '', '', ?, ?)
                ON CONFLICT(key_id) DO NOTHING
                """,
                (key_id, request_sha256, now, now),
            )
            inserted = cursor.rowcount == 1
            row = self._store.conn.execute(
                f"SELECT {_COLUMNS} FROM cli_idempotency WHERE key_id = ?",  # noqa: S608 - constants and ? only
                (key_id,),
            ).fetchone()
        if row is None:
            raise DataStoreError(detail="idempotency row missing after claim", route=_ROUTE)
        return inserted, _row_to_record(cast("_Row", row))

    def finish(
        self,
        key_id: str,
        *,
        status: str,
        exit_code: int,
        stdout: str,
        stderr: str,
    ) -> None:
        """Record the ended command's outcome so a repeat replays it."""
        now = _utc_now()
        with self._store.transaction(immediate=True):
            self._store.conn.execute(
                """
                UPDATE cli_idempotency
                SET status = ?, exit_code = ?, stdout = ?, stderr = ?, updated_at = ?
                WHERE key_id = ?
                """,
                (status, exit_code, stdout, stderr, now, key_id),
            )

    def discard(self, key_id: str) -> None:
        """Drop a row for a call refused before it could submit anything."""
        with self._store.transaction(immediate=True):
            self._store.conn.execute("DELETE FROM cli_idempotency WHERE key_id = ?", (key_id,))
