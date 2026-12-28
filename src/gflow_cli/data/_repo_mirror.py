"""``DataRepository`` table group: mirrored files and the out-of-sync flag (#2332)."""

# pyright: reportPrivateUsage=false
# The shared helpers are private to the data package; this module is one of its parts.

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from gflow_cli.data._repo_base import RepositoryBase, _utc_now

if TYPE_CHECKING:
    from collections.abc import Iterable


@dataclass(frozen=True)
class CatalogFile:
    """A current local file of one asset.

    ``listed_kind`` is true for the kinds measured to be in Flow's project listing. Some
    character images are missing from it; an edit, an extended clip and a scene are unmeasured.
    """

    file_id: str
    asset_id: str
    media_id: str
    workflow_id: str
    project_id: str
    path: str
    sha256: str | None
    created_at: str
    mirrored: bool
    out_of_sync_at: str | None
    listed_kind: bool = True


class MirrorRepo(RepositoryBase):
    def current_files(
        self, profile_name: str, *, project_id: str | None = None
    ) -> list[CatalogFile]:
        """Current on-disk catalog files of a profile, optionally of one project."""
        rows = self._store.conn.execute(
            """
            SELECT lf.id AS file_id, a.id AS asset_id, a.flow_media_id, a.flow_workflow_id,
                   a.flow_project_id, lf.path, lf.sha256, lf.created_at, lf.mirrored,
                   a.out_of_sync_at,
                   EXISTS (
                       SELECT 1 FROM operation_assets oa JOIN operations o ON o.id = oa.operation_id
                        WHERE oa.asset_id = a.id AND oa.role = 'output'
                          AND o.mode IN ('upload_image', 't2i', 'i2i', 't2v', 'i2v', 'r2v')
                   ) AS listed_kind
              FROM local_files lf
              JOIN assets a ON a.id = lf.asset_id
             WHERE a.profile_name = :profile
               AND (:project IS NULL OR a.flow_project_id = :project)
               AND lf.storage_provider IS NULL
               AND lf.superseded_at IS NULL
             ORDER BY lf.created_at, lf.id
            """,
            {"profile": profile_name, "project": project_id},
        ).fetchall()
        return [
            CatalogFile(
                file_id=str(r["file_id"]),
                asset_id=str(r["asset_id"]),
                media_id=str(r["flow_media_id"]),
                workflow_id=str(r["flow_workflow_id"] or ""),
                project_id=str(r["flow_project_id"] or ""),
                path=str(r["path"]),
                sha256=r["sha256"],
                created_at=str(r["created_at"]),
                mirrored=bool(r["mirrored"]),
                out_of_sync_at=r["out_of_sync_at"],
                listed_kind=bool(r["listed_kind"]),
            )
            for r in rows
        ]

    def set_mirrored_path(self, file_id: str, path: str) -> None:
        """Record a file's new path, also on other current records of the same file."""
        with self._store.transaction(immediate=True):
            self._store.conn.execute(
                """
                UPDATE local_files SET path = :path
                 WHERE storage_provider IS NULL AND superseded_at IS NULL
                   AND (profile_name, path) =
                       (SELECT profile_name, path FROM local_files WHERE id = :id)
                """,
                {"path": path, "id": file_id},
            )
            self._store.conn.execute("UPDATE local_files SET mirrored = 1 WHERE id = ?", (file_id,))

    def set_out_of_sync(self, asset_ids: Iterable[str], *, flagged: bool) -> None:
        """Flag (keeping the first time) or clear assets."""
        sql = (
            "UPDATE assets SET out_of_sync_at = COALESCE(out_of_sync_at, ?) WHERE id = ?"
            if flagged
            else "UPDATE assets SET out_of_sync_at = ? WHERE id = ?"
        )
        value = _utc_now() if flagged else None
        with self._store.transaction(immediate=True):
            for asset_id in asset_ids:
                self._store.conn.execute(sql, (value, asset_id))

    def replace_files(
        self, *, superseded: list[str], unflagged: list[str], mirrored: list[str]
    ) -> None:
        """Retire old records and hand their state to the new ones, all or nothing."""
        with self._store.transaction(immediate=True):
            for file_id in superseded:
                self._store.conn.execute(
                    "UPDATE local_files SET superseded_at = ? WHERE id = ?", (_utc_now(), file_id)
                )
            for asset_id in unflagged:
                self._store.conn.execute(
                    "UPDATE assets SET out_of_sync_at = NULL WHERE id = ?", (asset_id,)
                )
            for file_id in mirrored:
                self._store.conn.execute(
                    "UPDATE local_files SET mirrored = 1 WHERE id = ?", (file_id,)
                )

    def downloaded_projects(self, profile_name: str) -> list[str]:
        """Projects with a current local file, newest download first: what a sync checks."""
        files = reversed(self.current_files(profile_name))
        return list(dict.fromkeys(f.project_id for f in files if f.project_id))
