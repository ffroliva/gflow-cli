---
name: release-signing
description: "CI verifies SSH-signed release tags against the trusted signer list on develop."
---

Release tags must be annotated and signed with SSH. The release workflow runs
`scripts/ci/verify_release_tag.py` with `--signers-ref refs/remotes/origin/develop`.
The verifier reads `.github/allowed_signers` from that branch so a release tag
cannot supply its own list of trusted keys.

The local maintainer environment is configured for SSH signing as of 2026-05-20:

```bash
git config --global user.signingkey ~/.ssh/id_rsa.pub
git config --global gpg.format ssh
git config --global tag.gpgsign true
git config --global commit.gpgsign false   # only sign tags, not every commit
```

Register the SSH public key as a *Signing Key* at https://github.com/settings/keys for GitHub to display the "Verified" badge. CI checks the signature independently.

**Local verification.** Signing with `-s` can succeed even if `git tag -v vX.Y.Z` reports
`gpg.ssh.allowedSignersFile needs to be configured`. Configure the local file as follows.

```bash
# one line: <principals> <keytype> <keydata>  (principals = your signer email(s))
# file at C:/Users/<you>/.ssh/allowed_signers contains:
#   <maintainer-email>,<maintainer-email> ssh-rsa AAAAB3Nza...==
git config --global gpg.ssh.allowedSignersFile "C:/Users/<you>/.ssh/allowed_signers"
git tag -v vX.Y.Z   # → Good "git" signature for <maintainer-email> with RSA key SHA256:...
```

The principal MUST match the tagger email (`git cat-file -p <tag> | grep tagger`), which is `<maintainer-email>`.

**No CI auto-signing yet** — see [[phase-b-followups]] item E for the proposed sigstore `gitsign` keyless-signing follow-up. Until that lands, every release must be tagged on a machine with the above configuration.

**Procedure used for v0.7.0:**
1. After PR develop → main merges, checkout main locally and pull.
2. Bump pyproject + `__init__.py` + uv.lock.
3. Commit `chore(release): vX.Y.Z` locally.
4. `git tag -s vX.Y.Z -m "vX.Y.Z"`.
5. Push the tag: `git push origin vX.Y.Z` (the tag push DOES work even when direct push to main is blocked by branch protection; the tag carries the commit).
6. Open a PR `chore/release-vX.Y.Z → main` to land the bump commit on the branch (the tag already references it).

See also: [[branch-workflow]].
