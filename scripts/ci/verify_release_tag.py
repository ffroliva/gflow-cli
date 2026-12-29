#!/usr/bin/env python3
"""Refuse to publish from a tag that no trusted key signed.

``release.yml`` used to look for the words ``BEGIN SSH SIGNATURE`` in the tag. Any key, and any
text that holds those words, passed. This verifies the signature with ``ssh-keygen`` against
``.github/allowed_signers``.

The key list is read from a protected branch, not from the tagged commit, so deleting a key
revokes it for every commit and a tagged commit cannot bring its own list.

This cannot stop someone who may push both a tag and a changed workflow: a tag push runs the
workflow of the tagged commit. That needs a tag ruleset and reviewers on the ``pypi``
environment, which are repository settings (docs/GITHUB.md).

Usage: verify_release_tag.py TAG [--signers-ref refs/remotes/origin/develop]
Exit 0 trusted, 1 refused.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

SIGNERS = ".github/allowed_signers"


class RefusedError(Exception):
    """Why the tag must not be published."""


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed program, no shell
        ["git", *args],  # noqa: S607
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def verify(tag: str, signers_ref: str) -> None:
    """Return when a trusted key signed ``refs/tags/<tag>``; raise :class:`RefusedError` if not."""
    ref = f"refs/tags/{tag}"
    if _git("cat-file", "-t", ref).stdout.strip() != "tag":
        raise RefusedError(f"{tag} is missing or a lightweight tag. Create it with 'git tag -s'.")
    # A signed tag object keeps its signature under any ref name, so the name inside must match.
    header = _git("cat-file", "tag", ref).stdout.partition("\n\n")[0]
    named = re.search(r"^tag (.+)$", header, re.MULTILINE)
    if named is None or named[1] != tag:
        raise RefusedError(f"the tag object behind {tag} was signed under another name.")
    # Git resolves a short name to a tag before a branch, and anyone who may push a tag could
    # name one "origin/develop".
    if not signers_ref.startswith(("refs/remotes/", "refs/heads/")):
        raise RefusedError(f"--signers-ref must be a full branch ref (refs/...), not {signers_ref}")
    signers = _git("show", f"{signers_ref}:{SIGNERS}")
    if signers.returncode != 0:
        raise RefusedError(f"cannot read {SIGNERS} from {signers_ref}: {signers.stderr.strip()}")
    with tempfile.TemporaryDirectory() as folder:
        allowed = Path(folder, "allowed_signers")
        allowed.write_text(signers.stdout, encoding="utf-8")
        # Set here, not inherited: a runner's git config must not choose the verifier. A PGP
        # signature is refused, since the list holds SSH keys only.
        result = _git(
            "-c",
            "gpg.ssh.program=ssh-keygen",
            "-c",
            f"gpg.ssh.allowedSignersFile={allowed}",
            "-c",
            "gpg.ssh.revocationFile=",
            "-c",
            "gpg.minTrustLevel=fully",
            "-c",
            "gpg.program=false",
            "verify-tag",
            ref,
        )
    if result.returncode != 0:
        raise RefusedError(
            f"no key in {SIGNERS} ({signers_ref}) signed {tag}: {result.stderr.strip()}"
        )
    print(result.stderr.strip() or f"{tag}: good signature")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify a release tag's signature.")
    parser.add_argument("tag")
    parser.add_argument("--signers-ref", default="refs/remotes/origin/develop")
    args = parser.parse_args(argv)
    try:
        verify(args.tag, args.signers_ref)
    except RefusedError as exc:
        prefix = "::error::" if os.environ.get("GITHUB_ACTIONS") else "error: "
        print(prefix + " ".join(str(exc).split()), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
