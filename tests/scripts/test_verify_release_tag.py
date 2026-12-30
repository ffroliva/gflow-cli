"""Release tags are published only when a trusted key signed them (real keys, real git)."""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "verify_release_tag", ROOT / "scripts" / "ci" / "verify_release_tag.py"
)
assert _spec is not None and _spec.loader is not None
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)

needs_keygen = pytest.mark.skipif(shutil.which("ssh-keygen") is None, reason="needs ssh-keygen")
Git = Callable[..., str]


def _key(folder: Path, name: str) -> Path:
    path = folder / name
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", name, "-f", str(path)], check=True
    )
    return path


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Git:
    """A repository whose ``trusted`` branch lists one key; HEAD is a commit after it."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    folder = tmp_path / "repo"
    folder.mkdir()
    monkeypatch.chdir(folder)

    def git(*args: str, stdin: str | None = None) -> str:
        # Git tag objects require LF even when the test runs on Windows.
        return (
            subprocess.run(
                ["git", *args],
                check=True,
                capture_output=True,
                input=stdin.encode() if stdin else None,
            )
            .stdout.decode()
            .strip()
        )

    git("init", "-q", "-b", "trusted")
    git("config", "user.name", "Releaser")
    git("config", "user.email", "releaser@example.com")
    git("config", "gpg.format", "ssh")
    git("config", "gpg.ssh.program", "ssh-keygen")
    trusted = _key(tmp_path, "trusted")
    _key(tmp_path, "stranger")
    signers = folder / script.SIGNERS
    signers.parent.mkdir()
    public = trusted.with_suffix(".pub").read_text(encoding="utf-8")
    signers.write_text(f'releaser@example.com namespaces="git" {public}', encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "signers")
    git("checkout", "-qb", "release")
    return git


def _sign(git: Git, tmp_path: Path, tag: str, key: str) -> None:
    git("-c", f"user.signingkey={tmp_path / key}", "tag", "-s", tag, "-m", tag)


def _run(tag: str) -> int:
    return script.main([tag, "--signers-ref", "refs/heads/trusted"])


@needs_keygen
def test_a_tag_signed_by_a_listed_key_passes(repo: Git, tmp_path: Path) -> None:
    _sign(repo, tmp_path, "v1.0.0", "trusted")
    assert _run("v1.0.0") == 0


@needs_keygen
def test_a_tag_signed_by_another_key_is_refused(
    repo: Git, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _sign(repo, tmp_path, "v1.0.0", "stranger")
    # The check this replaced accepted it.
    assert "BEGIN SSH SIGNATURE" in repo("cat-file", "-p", "v1.0.0")
    assert _run("v1.0.0") == 1
    assert "allowed_signers" in capsys.readouterr().err


@needs_keygen
def test_signature_words_in_an_unsigned_tag_are_refused(repo: Git) -> None:
    repo(
        "tag", "-a", "v1.0.0", "-m", "-----BEGIN SSH SIGNATURE-----\nx\n-----END SSH SIGNATURE-----"
    )
    assert _run("v1.0.0") == 1


@needs_keygen
def test_a_tag_named_like_the_branch_cannot_supply_the_key_list(
    repo: Git, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Git resolves a short name to a tag before a branch, and the workflow fetches every tag."""
    repo("update-ref", "refs/remotes/origin/develop", "trusted")
    public = (tmp_path / "stranger.pub").read_text(encoding="utf-8")
    Path(script.SIGNERS).write_text(f"releaser@example.com {public}", encoding="utf-8")
    repo("commit", "-qam", "own key")
    repo("tag", "origin/develop")
    _sign(repo, tmp_path, "v1.0.0", "stranger")
    assert script.main(["v1.0.0"]) == 1
    assert script.main(["v1.0.0", "--signers-ref", "origin/develop"]) == 1
    assert "refs/" in capsys.readouterr().err


@needs_keygen
def test_a_key_list_in_the_tagged_commit_is_ignored(repo: Git, tmp_path: Path) -> None:
    public = (tmp_path / "stranger.pub").read_text(encoding="utf-8")
    Path(script.SIGNERS).write_text(f"releaser@example.com {public}", encoding="utf-8")
    repo("commit", "-qam", "trust me")
    _sign(repo, tmp_path, "v1.0.0", "stranger")
    assert _run("v1.0.0") == 1


@needs_keygen
def test_a_signed_tag_object_under_another_name_is_refused(repo: Git, tmp_path: Path) -> None:
    _sign(repo, tmp_path, "v1.0.0", "trusted")
    repo("update-ref", "refs/tags/v2.0.0", repo("rev-parse", "refs/tags/v1.0.0"))
    assert _run("v1.0.0") == 0
    assert _run("v2.0.0") == 1


@needs_keygen
def test_a_changed_tag_is_refused(repo: Git, tmp_path: Path) -> None:
    _sign(repo, tmp_path, "v1.0.0", "trusted")
    raw = subprocess.run(
        ["git", "cat-file", "tag", "v1.0.0"], check=True, capture_output=True, text=True
    ).stdout
    forged = repo("mktag", stdin=raw.replace("\n\nv1.0.0\n", "\n\nv1.0.0 changed\n"))
    repo("update-ref", "refs/tags/v1.0.0", forged)
    assert _run("v1.0.0") == 1


@needs_keygen
@pytest.mark.parametrize("make", [("tag", "v1.0.0"), ("tag", "-a", "v1.0.0", "-m", "x"), ()])
def test_lightweight_unsigned_and_missing_tags_are_refused(
    repo: Git, make: tuple[str, ...]
) -> None:
    if make:
        repo(*make)
    assert _run("v1.0.0") == 1


@needs_keygen
def test_a_missing_key_list_is_refused(repo: Git, tmp_path: Path) -> None:
    _sign(repo, tmp_path, "v1.0.0", "trusted")
    assert script.main(["v1.0.0", "--signers-ref", "refs/heads/no-such-branch"]) == 1


def test_the_release_verifies_the_tag_before_it_builds_or_publishes() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8"))
    runs = [
        str(s.get("run", s.get("uses"))) for s in workflow["jobs"]["build-and-publish"]["steps"]
    ]
    check = next(i for i, run in enumerate(runs) if "scripts/ci/verify_release_tag.py" in run)
    assert check < runs.index("uv build")
    assert check < next(i for i, run in enumerate(runs) if "gh-action-pypi-publish" in run)


@needs_keygen
def test_the_committed_key_list_parses(tmp_path: Path) -> None:
    lines = (ROOT / script.SIGNERS).read_text(encoding="utf-8").splitlines()
    entries = [line for line in lines if line and not line.startswith("#")]
    assert entries
    for entry in entries:
        key = tmp_path / "key.pub"
        key.write_text(entry[entry.index("ssh-") :] + "\n", encoding="utf-8")
        subprocess.run(["ssh-keygen", "-lf", str(key)], check=True, capture_output=True)
