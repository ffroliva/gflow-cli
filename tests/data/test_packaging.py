import os
import shutil
import subprocess
import tarfile
import zipfile
from importlib import resources
from pathlib import Path

import pytest

_GIT_ENV_OVERRIDES = frozenset(
    {
        "GIT_DIR",
        "GIT_INDEX_FILE",
        "GIT_WORK_TREE",
        "GIT_COMMON_DIR",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    }
)


def _copy_tracked_files(repo_root: Path, dest: Path) -> None:
    """Copy git-tracked files into an isolated directory for building."""
    git_env = {k: v for k, v in os.environ.items() if k not in _GIT_ENV_OVERRIDES}
    raw = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=repo_root,
        env=git_env,
        check=True,
        capture_output=True,
    ).stdout
    for rel in raw.decode("utf-8").split("\0"):
        if not rel:
            continue
        src = repo_root / rel
        if not src.is_file():
            continue
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)


def test_migration_resource_is_discoverable() -> None:
    migration = resources.files("gflow_cli.data.migrations").joinpath("0001_initial.sql")
    assert migration.is_file()


@pytest.mark.integration
@pytest.mark.needs_network  # `uv build` fetches the hatchling build backend
def test_built_distributions_contain_sql_migrations(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    src_dir = tmp_path / "src"
    _copy_tracked_files(repo_root, src_dir)
    # .gitignore hides the scratch dirs too, so with those lines the sdist exclude rule is never
    # tested. The rest stays: a pattern that drops the migrations must fail this test.
    ignore = src_dir / ".gitignore"
    kept = [x for x in ignore.read_text("utf-8").splitlines() if x not in ("tmp/", "out/")]
    ignore.write_text("\n".join(kept), encoding="utf-8")
    for scratch_dir in ("tmp", "out"):
        sentinel = src_dir / scratch_dir / "sentinel.txt"
        sentinel.parent.mkdir(parents=True, exist_ok=True)
        sentinel.write_text("scratch", encoding="utf-8")
    dist_dir = tmp_path / "dist"
    subprocess.run(
        ["uv", "build", "--wheel", "--sdist", "--out-dir", str(dist_dir)],
        cwd=src_dir,
        check=True,
    )
    wheel = next(dist_dir.glob("gflow_cli-*.whl"))
    with zipfile.ZipFile(wheel) as archive:
        assert "gflow_cli/data/migrations/0001_initial.sql" in archive.namelist()
    sdist = next(dist_dir.glob("gflow_cli-*.tar.gz"))
    with tarfile.open(sdist) as archive:
        assert any(
            name.endswith("src/gflow_cli/data/migrations/0001_initial.sql")
            for name in archive.getnames()
        )
        # A checkout under .worktrees/ is matched by our own .gitignore, and hatchling then
        # drops every .gitignore pattern, so the sdist swept up tmp/ -- including files that
        # parallel tests delete mid-build (FileNotFoundError). Scratch dirs never ship.
        scratch = [n for n in archive.getnames() if n.split("/")[1:2] in (["tmp"], ["out"])]
        assert scratch == [], f"scratch files in the sdist: {scratch[:5]}"
