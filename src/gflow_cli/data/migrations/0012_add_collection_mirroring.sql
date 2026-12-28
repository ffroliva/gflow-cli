-- #2332: local folders follow Flow collections.
--
-- mirrored: gflow put this file in a collection folder, so a later move or
-- rename may move it. out_of_sync_at: the item is gone from Flow while its
-- file is still on disk.

ALTER TABLE local_files ADD COLUMN mirrored INTEGER NOT NULL DEFAULT 0;

ALTER TABLE assets ADD COLUMN out_of_sync_at TEXT;
