-- #2238: CLI `--idempotency-key` outcomes.
--
-- One row per caller key. key_id is sha256 of the key, so the raw key is never stored.
-- status is 'running' while the command executes (a crash leaves it running, so a repeat
-- never resubmits), then 'completed' or 'failed' with the exit code and captured output.

CREATE TABLE cli_idempotency (
  key_id TEXT PRIMARY KEY,
  request_sha256 TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('running', 'completed', 'failed')),
  exit_code INTEGER,
  stdout TEXT NOT NULL DEFAULT '',
  stderr TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
