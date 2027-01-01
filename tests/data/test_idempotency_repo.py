"""``cli_idempotency`` repository and migration 0013 (#2238)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from gflow_cli.data.idempotency_repo import CliIdempotencyRepository
from gflow_cli.data.store import DataStore

_KEY_ID = "a" * 64
_FINGERPRINT = "b" * 64


def test_claim_then_finish_round_trip(tmp_path: Path) -> None:
    db = tmp_path / "catalog.db"
    with DataStore.open(db) as store:
        repo = CliIdempotencyRepository(store)
        inserted, record = repo.claim(_KEY_ID, _FINGERPRINT)
        assert inserted is True
        assert record.status == "running"
        assert record.exit_code is None
        assert record.request_sha256 == _FINGERPRINT

        again, existing = repo.claim(_KEY_ID, _FINGERPRINT)
        assert again is False
        assert existing.key_id == _KEY_ID

        repo.finish(
            _KEY_ID,
            status="completed",
            exit_code=0,
            stdout='{"status":"ok"}\n',
            stderr="log",
        )
        _, finished = repo.claim(_KEY_ID, _FINGERPRINT)
        assert finished.status == "completed"
        assert finished.exit_code == 0
        assert finished.stdout == '{"status":"ok"}\n'
        assert finished.stderr == "log"


def test_discard_frees_the_key(tmp_path: Path) -> None:
    with DataStore.open(tmp_path / "catalog.db") as store:
        repo = CliIdempotencyRepository(store)
        repo.claim(_KEY_ID, _FINGERPRINT)
        repo.discard(_KEY_ID)
        inserted, _ = repo.claim(_KEY_ID, _FINGERPRINT)
        assert inserted is True


def test_migration_0013_creates_the_table(tmp_path: Path) -> None:
    db = tmp_path / "catalog.db"
    with DataStore.open(db) as store:
        tables = {
            row[0]
            for row in store.conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        versions = {
            row[0] for row in store.conn.execute("SELECT version FROM schema_migrations").fetchall()
        }
    assert "cli_idempotency" in tables
    assert "0013" in versions
    conn = sqlite3.connect(db)
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(cli_idempotency)")}
    finally:
        conn.close()
    assert columns == {
        "key_id",
        "request_sha256",
        "status",
        "exit_code",
        "stdout",
        "stderr",
        "created_at",
        "updated_at",
    }
