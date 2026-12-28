"""Local folders follow Flow collections, and files gone from Flow are flagged (#2332).

``<output_dir>/World/Props/<file>`` mirrors the collection ``World/Props``. Only files gflow
put in such a folder are moved later; nothing here deletes or overwrites a file.
"""

from __future__ import annotations

import errno
import os
import re
import unicodedata
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from gflow_cli.services.no_replace_rename import no_replace_rename

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

    from gflow_cli.data.repository import CatalogFile

log = structlog.get_logger(__name__)

_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f-\x9f]')
_RESERVED = re.compile(r"(?i)^(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])(\..*)?$")
_MAX_NAME_BYTES = 120
# Flow lists a new item seconds late, so a file this new is never flagged by absence.
_LISTING_LAG = timedelta(minutes=10)


def _capped(name: str, limit: int) -> str:
    return name.encode()[:limit].decode(errors="ignore").rstrip(". ")


def safe_folder_name(title: str) -> str:
    """One Flow collection title as one folder name, on Windows, macOS and Linux."""
    name = _UNSAFE.sub("_", unicodedata.normalize("NFC", title)).strip()
    name = _capped(name, _MAX_NAME_BYTES)
    if not name:
        return "_"
    if name.startswith("."):
        name = "_" + name[1:]
    if not _RESERVED.match(name):
        return name
    # Windows reserves "CON.anything" too, so the stem has to change, not the end.
    stem, dot, rest = name.partition(".")
    return _capped(f"{stem}_{dot}{rest}", _MAX_NAME_BYTES)


def clash_folder_name(title: str, collection_id: str) -> str:
    """The folder of a collection whose plain name belongs to a sibling."""
    suffix = f"~{collection_id[:4]}"
    return _capped(safe_folder_name(title), _MAX_NAME_BYTES - len(suffix)) + suffix


def mirror_dir(output_root: Path, segments: Sequence[str]) -> Path:
    """Create and return the folder for a collection; never one outside ``output_root``."""
    output_root.mkdir(parents=True, exist_ok=True)
    resolved_root = output_root.resolve()
    folder = output_root
    for title in segments:
        folder = folder / safe_folder_name(title)
        folder.mkdir(exist_ok=True)
        # A symlink inside the output directory may point anywhere.
        if not folder.resolve().is_relative_to(resolved_root):
            raise OSError(errno.EPERM, f"{folder} resolves outside the output directory")
    return folder


def _rename(source: Path, target: Path) -> None:
    """Rename without replacing; :class:`FileExistsError` when ``target`` is taken."""
    try:
        no_replace_rename(source, target)
    except OSError as exc:
        if exc.errno not in (errno.ENOSYS, errno.EINVAL):
            raise
        os.link(source, target)  # also refuses an existing target
        source.unlink()


def _move_without_replacing(source: Path, folder: Path) -> Path:
    """Move ``source`` into ``folder``, taking a numbered name when its own is taken."""
    for number in range(1, 1000):
        suffix = "" if number == 1 else f"_{number}"
        target = folder / f"{source.stem}{suffix}{source.suffix}"
        try:
            _rename(source, target)
        except FileExistsError:
            continue
        return target
    raise OSError(errno.EEXIST, f"no free name for {source.name} in {folder}")


def _record_move(repo: DataRepository, file: CatalogFile, source: Path, target: Path) -> None:
    """Store the new path; when that fails, put the file back where the catalog has it."""
    try:
        repo.set_mirrored_path(file.file_id, str(target))
    except Exception as exc:
        if target != source:
            try:
                _rename(target, source)
            except OSError:
                raise OSError(f"now at {target}, but the catalog kept the old path: {exc}") from exc
        raise


def _matches(file: CatalogFile, ids: set[str]) -> bool:
    return file.media_id.lower() in ids or file.workflow_id.lower() in ids


def move_local_files(
    db_path: Path,
    output_root: Path,
    profile_name: str,
    project_id: str,
    item_ids: Iterable[str],
    segments: Sequence[str],
    *,
    adopt: Sequence[Path] = (),
) -> dict[str, Any]:
    """Move these items' mirrored files (plus ``adopt``, fresh downloads) to ``segments``.

    Flow has already succeeded when this runs, so failures are reported, never raised.
    """
    moved: list[dict[str, str]] = []
    errors: list[str] = []
    ids = {i.lower() for i in item_ids if i}
    root = output_root.absolute()
    done: set[str] = set()
    adopted = {p.resolve() for p in adopt}
    if not db_path.exists():
        return {"moved": moved, "errors": errors}
    try:
        with DataStore.open(db_path) as store:
            repo = DataRepository(store)
            chosen = [
                f
                for f in repo.current_files(profile_name, project_id=project_id)
                if _matches(f, ids) and (f.mirrored or Path(f.path).resolve() in adopted)
            ]
            for file in chosen:
                if file.path in done:  # another record of a file already moved
                    continue
                source = Path(file.path)
                try:
                    if not source.is_file():
                        raise OSError(errno.ENOENT, "file is no longer there")
                    folder = mirror_dir(root, segments)
                    if source.parent.resolve() == folder.resolve():
                        target = source
                    else:
                        target = _move_without_replacing(source, folder)
                    _record_move(repo, file, source, target)
                    done.add(file.path)
                except Exception as exc:  # noqa: BLE001 - Flow succeeded; report and keep
                    errors.append(f"{source}: {exc}")
                    continue
                if target != source:
                    moved.append({"from": str(source), "to": str(target)})
    except Exception as exc:  # noqa: BLE001 - catalog unavailable: files stay
        errors.append(f"local catalog: {exc}")
    if errors:
        log.warning("collections.local_move_failed", errors=errors)
    return {"moved": moved, "errors": errors}


def mark_out_of_sync(db_path: Path, profile_name: str, item_ids: Iterable[str]) -> None:
    """Flag items Flow no longer has, when their file is still on disk."""
    ids = {i.lower() for i in item_ids if i}
    _set_flags(db_path, profile_name, None, lambda f: True if _matches(f, ids) else None)


def clear_out_of_sync(db_path: Path, profile_name: str, item_ids: Iterable[str]) -> None:
    ids = {i.lower() for i in item_ids if i}
    _set_flags(db_path, profile_name, None, lambda f: False if _matches(f, ids) else None)


def apply_listing(
    db_path: Path,
    profile_name: str,
    project_id: str,
    *,
    present: Iterable[str],
    archived: Iterable[str],
    complete: bool,
) -> None:
    """Reconcile one project's flags with a listing Flow actually answered.

    A trashed item is flagged and a listed one cleared. Absence flags only on a complete,
    non-empty listing: a partial or unreadable one proves nothing.
    """
    verdict = _listing_verdict(present, archived, complete)
    _set_flags(db_path, profile_name, project_id, verdict)


def apply_listing_to(
    repo: DataRepository,
    profile_name: str,
    project_id: str,
    *,
    present: Iterable[str],
    archived: Iterable[str],
    complete: bool,
) -> None:
    """:func:`apply_listing` on an open catalog (the ``data sync`` sweep)."""
    _apply(repo, profile_name, project_id, _listing_verdict(present, archived, complete))


def mark_project_gone(repo: DataRepository, profile_name: str, project_id: str) -> None:
    _apply(repo, profile_name, project_id, lambda _f: True)


def _listing_verdict(
    present: Iterable[str], archived: Iterable[str], complete: bool
) -> Callable[[CatalogFile], bool | None]:
    seen = {i.lower() for i in present}
    trashed = {i.lower() for i in archived}
    cutoff = (datetime.now(UTC) - _LISTING_LAG).isoformat()

    def verdict(file: CatalogFile) -> bool | None:
        if _matches(file, trashed):
            return True
        if _matches(file, seen):
            return False
        return True if complete and seen and file.created_at < cutoff else None

    return verdict


def _set_flags(
    db_path: Path,
    profile_name: str,
    project_id: str | None,
    verdict: Callable[[CatalogFile], bool | None],
) -> None:
    """Best effort: a catalog problem never fails the Flow operation that led here."""
    try:
        if not db_path.exists():
            return
        with DataStore.open(db_path) as store:
            _apply(DataRepository(store), profile_name, project_id, verdict)
    except Exception as exc:  # noqa: BLE001
        log.warning("collections.out_of_sync_update_failed", error=str(exc))


def _apply(
    repo: DataRepository,
    profile_name: str,
    project_id: str | None,
    verdict: Callable[[CatalogFile], bool | None],
) -> None:
    flag: set[str] = set()
    clear: set[str] = set()
    for file in repo.current_files(profile_name, project_id=project_id):
        result = verdict(file)
        if result is True and os.path.isfile(file.path):
            flag.add(file.asset_id)
        elif result is False:
            clear.add(file.asset_id)
    repo.set_out_of_sync(flag, flagged=True)
    repo.set_out_of_sync(clear, flagged=False)


def list_out_of_sync(db_path: Path, profile_name: str, project_id: str) -> list[dict[str, str]]:
    """Files of one project that Flow no longer has."""
    if not db_path.exists():
        return []
    with DataStore.open(db_path) as store:
        return [
            {"media_id": f.media_id, "local_path": f.path, "since": f.out_of_sync_at}
            for f in DataRepository(store).current_files(profile_name, project_id=project_id)
            if f.out_of_sync_at and os.path.isfile(f.path)
        ]


def settle_reupload(db_path: Path, profile_name: str, path: Path, new_media_id: str) -> None:
    """A flagged file was uploaded again: its file now belongs to the new item.

    The old record's copy is retired so a later read cannot flag it again, and the new one
    inherits "mirrored" so it follows the chosen collection.
    """
    try:
        resolved = path.resolve()
        with DataStore.open(db_path) as store:
            repo = DataRepository(store)
            files = repo.current_files(profile_name)
            if all(f.media_id != new_media_id for f in files):
                return  # the new item was not recorded: keep the old record of this file
            old = [f for f in files if f.out_of_sync_at and Path(f.path).resolve() == resolved]
            # The same id back again (Flow deduplicated it): nothing to retire.
            repo.set_out_of_sync(
                [f.asset_id for f in old if f.media_id == new_media_id], flagged=False
            )
            old = [f for f in old if f.media_id != new_media_id]
            for file in old:
                repo.supersede_file(file.file_id)
                repo.set_out_of_sync([file.asset_id], flagged=False)
            if any(f.mirrored for f in old):
                for file in files:
                    if file.media_id == new_media_id:
                        repo.set_mirrored_path(file.file_id, file.path)
    except Exception as exc:  # noqa: BLE001 - the upload succeeded
        log.warning("collections.reupload_settle_failed", error=str(exc))
