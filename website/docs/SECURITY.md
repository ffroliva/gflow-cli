---
description: "gflow-cli security: the threat model for a local CLI that holds Google session cookies, how secrets are stored and redacted, and how to report a vulnerability."
---

# Security

## Threat model

`gflow-cli` is a single-user, local CLI. The threat model is therefore:

| Asset | Threat | Severity |
|---|---|---|
| Google session cookies (in `$GFLOW_CLI_HOME/profile_<name>/Default/Cookies`) | Theft → full access to user's Google account | **High** |
| HAR capture file (`GFLOW_CLI_HAR_PATH`, opt-in, off by default) | Contains live auth cookies + bearer tokens in plaintext — theft is equivalent to session cookie theft | **High** |
| Console/JSON output under `GFLOW_CLI_DEBUG_TRACEBACK` (opt-in, off by default) | Raw exception text may echo tokens/cookies present in error state, especially if piped to a shared/persistent system (CI logs, aggregators) | Medium–High (depends on destination) |
| Generated outputs (`$GFLOW_CLI_OUTPUT_DIR/...`) | Unwanted disclosure | Medium (depends on content) |
| Local database (`$GFLOW_CLI_HOME/gflow.db`) | Disclosure of prompt history and asset provenance | Low–Medium (depends on prompt content; use `GFLOW_CLI_HISTORY_PROMPTS=redacted` to reduce) |
| `.env` file with `GFLOW_CLI_LLM_API_KEY`, `GFLOW_CLI_GEMINI_TTS_API_KEY` or `GFLOW_CLI_GEMINI_MEDIA_API_KEY` | Theft → API quota theft, billing | Medium (High for a key with paid image access) |
| Project-internal logs | Leaking prompts / asset IDs | Low |

## What we don't do

- ❌ We don't store or transmit your Google password.
- Weekly usage totals with no identifier are uploaded after the interactive notice and, in the EU/EEA, explicit consent; turn them off with `gflow telemetry off`, `GFLOW_CLI_TELEMETRY=0`, or `DO_NOT_TRACK=1`. See the [usage data notice](TELEMETRY.md). Separately, a daily PyPI update check looks for new releases; set `GFLOW_CLI_UPDATE_CHECK=0` to disable it.
- ❌ We don't write secrets to logs (verified by `_post_json` redaction tests in `tests/api/test_client.py`; reCAPTCHA tokens and bearer-style fields are scrubbed before any DEBUG-level body emission).
- ❌ We don't enable insecure TLS or skip certificate validation anywhere.

## Where secrets live

### Google session

- **Location:** `$GFLOW_CLI_HOME/profile_<name>/Default/Cookies` (a SQLite file managed by Chromium).
- **Format:** Standard Chromium cookie store, encrypted at rest by Chromium with the OS keystore (`keychain` on macOS, `Credential Manager` on Windows, `kwallet`/`gnome-keyring` on Linux).
- **Access:** OS file permissions enforce single-user access. On POSIX, `chmod 0700` is applied to the profile dir at creation time. On Windows, `gflow auth login` applies an explicit restrict-to-current-user DACL to the profile dir (`icacls`: inheritance stripped, a single owner-only ACE, children reset to inherit it) — so the protection holds even when `GFLOW_CLI_HOME` points at a location with permissive inherited ACLs, not just under `%LOCALAPPDATA%`. Profiles created by earlier versions are hardened once on their next use (marker-gated sweep at browser launch). Best-effort: an ACL failure is logged and never blocks login.
- **Lifetime:** Persists until `gflow auth logout`, manual deletion, or session invalidation by Google.

### Google account email

- **Location:** `$GFLOW_CLI_HOME/profile_<name>/.gflow_account` — one file per profile, plaintext UTF-8.
- **Content:** The verified email address of the signed-in Google account (e.g. `you@gmail.com`). Written by `gflow auth login` on both auth strategies when an address can be read; a login that reads none removes any old file.
- **Sensitivity:** Low. The email is already visible to any process that can read Chromium cookies; it is not a credential. No passwords, tokens, or session artefacts are stored in this file.
- **Access:** Same OS file permissions as the profile dir (`chmod 0700` on POSIX). Visible only to the current user.

### Gemini API keys

- **Keys:** `GFLOW_CLI_GEMINI_MEDIA_API_KEY` pays for `--provider gemini` images;
  `GFLOW_CLI_GEMINI_TTS_API_KEY` is for speech; `GFLOW_CLI_LLM_API_KEY` is for the prompt tools.
- **Location:** environment variable, optionally loaded from a `.env` file in the directory where
  `gflow` runs or from `$GFLOW_CLI_HOME/.env` (the former wins; see
  [CONFIGURATION.md](CONFIGURATION.md#env-loading)). Treat both files as secrets.
- **In memory:** held in the settings object, never logged, and removed from Gemini API error text.
- **In transit:** HTTPS only. The media key is sent only to `generativelanguage.googleapis.com`;
  the LLM key is sent to the endpoint set in `GFLOW_CLI_LLM_BASE_URL`.
- **Stored by Google:** with `GFLOW_CLI_GEMINI_STORE` on (the default), Google keeps each image
  request and its result. See [USAGE.md](USAGE.md#images-through-the-gemini-api).
- **Rotate:** set a new value in `.env` and restart the CLI.

### Operational logs

- **Location:** stdout/stderr by default. No log file unless you redirect.
- **Content scrubbing:** Prompts, asset UUIDs, job IDs, profile names. No cookies, no tokens, no API keys.
- **Logs written before v0.123.0 can hold session cookies, a Bearer token and signed links** when a request made
  through the browser engine failed. Saved command output and MCP replies can hold them too.
  Run `gflow logs clean --file PATH` to find the values and add `--yes` to remove them, or delete the files, and do not share them. If one was shared, remove that session at
  <https://myaccount.google.com/device-activity> or change the Google password, then sign in to gflow again. Since v0.123.0 the engine's error keeps
  its reason and drops the part that quotes the request ([GHSA-55jr-fh48-3x3f](https://github.com/ffroliva/gflow-cli/security/advisories/GHSA-55jr-fh48-3x3f)).
  Since v0.124.0 signed links, Bearer tokens, Google session cookies and reCAPTCHA tokens are also removed from the
  page HTML quoted when a click fails, from server replies quoted in an error, and from the asset
  picker's debug files ([GHSA-7g97-pfw8-q5c4](https://github.com/ffroliva/gflow-cli/security/advisories/GHSA-7g97-pfw8-q5c4)). A secret in another format can remain, so read a debug file before you share it.
- The structured `error_unhandled` telemetry event is **always** SHA-256-hashed, regardless of any debug flag below — this guarantee is unconditional.
- **Google auth URLs are stripped before they reach a message** (v0.73.0). A typed
  `GFlowError`'s `detail` is printed raw to the console, shipped through structlog and
  emitted under `--json` — it is the artifact users are asked to paste into an issue — and
  Google's auth URLs carry `state`, `code_challenge`, `client_id` and challenge tokens
  (`TL=…`). `safe_page_url()` keeps scheme + host + path and drops query and fragment; the
  landing is still named, because knowing *where* the session stopped is the whole value of
  the message. Measured, not assumed: an identical real run went from five secret matches
  to zero.
- **Note the asymmetry this creates.** An *unhandled* exception is hashed (above); a
  **typed** one is not. Retyping a raise site therefore moves its text from hashed
  telemetry into plain output, so any DOM- or URL-derived content added to a `detail` must
  be an allowlist at the raise site. The log scrub below is a backstop for known formats only,
  and it does not cover the console message or `--json`.
- **Every log event is scrubbed as the last step before it is written**, text and JSON alike:
  Google session cookies and OAuth tokens, Bearer and Basic authorization, reCAPTCHA tokens, signed
  links, common provider API keys, AWS key ids, JWTs, and values named `token`, `api_key`,
  `password` or `secret`. The same rules clean the error text saved in the local catalog. A secret
  in a format no rule knows still passes, so read a log before you share it.

### Automatic incident bundles (`GFLOW_CLI_INCIDENT_CAPTURE`, default on)

- **Location:** `<GFLOW_CLI_HOME>/incidents/` only. Never uploaded, never
  auto-attached to bug reports; remote error surfaces (MCP/HTTP/worker) see
  an opaque `{id, capture_status}` — never the local path, artifact names,
  profile paths, or lock paths.
- **Two sensitivity tiers.** The automatic JSON artifacts are built from an
  explicit allowlist: structural DOM signals, host *categories* + canonical
  routes (query strings stripped, unknown hosts reduced to `other`), status
  codes, and text *lengths/categories* — no prompts, tokens, cookies,
  headers, bodies, signed URLs, raw titles, or raw error/console text, and
  no unsalted hashes of low-entropy values (equality inside one command uses
  a random per-command HMAC key that is never persisted). The
  `sensitive/screenshot.png` tier CAN show your account identity, prompts,
  and media — the manifest marks it `sensitive` and every operator surface
  says review-before-sharing.
- **Access:** POSIX directories are created `0700` and files `0600` from
  first creation (not post-write chmod). On Windows there is no POSIX mode
  bit — protection relies on the inherited per-user ACLs of
  `%LOCALAPPDATA%`; gflow does not claim `chmod` creates a restrictive DACL
  there.
- **Bounded:** ≤100 network records, ≤100 console records, ≤50 page errors,
  ≤3 bundles per command, ≤50 complete bundles / 250 MiB retained. Retention
  validates schema + ownership before deleting anything and never follows
  symlinks/junctions or touches unknown directories.
- **Raw HAR is never enabled or copied** by the incident recorder — it stays
  a separate, explicit opt-in (below).

### HAR capture (`GFLOW_CLI_HAR_PATH`, opt-in)

- **Location:** wherever you point the env var. Not created unless explicitly set.
- **Content:** full Playwright network traffic for the session — every request/response, including headers and cookies. This means live Flow session cookies and bearer tokens are written to the file in plaintext.
- **Access:** chmod'd `0600` on POSIX after Playwright finishes writing it (best-effort; no-op on Windows, which has no equivalent POSIX permission bit).
- **Handling:** treat exactly like a session-cookie leak (see "I committed a session by mistake" below) if a HAR file is ever shared, committed, or uploaded anywhere. Never attach one to a public bug report.

### Debug tracebacks (`GFLOW_CLI_DEBUG_TRACEBACK`, opt-in)

- **Effect:** unhandled (non-typed) exceptions print their real message + full traceback — to the console, and under `--json`, into the payload's `error.detail`/`error.traceback` fields — instead of the default generic placeholder.
- **Risk:** the real exception text may contain tokens/cookies present in exception state. `--json` output under this flag is a materially higher-risk surface than the console: a human watches the console live, but `--json` is designed to be piped into CI logs, log aggregators, and webhooks that persist or forward it unreviewed. Never pipe `--json` output under this flag to a shared/persistent system without redacting it first.
- **Unaffected:** the structured telemetry event (`error_unhandled`) stays hashed regardless of this setting — only what the operator/caller sees changes.

## Local data layer

`gflow-cli` maintains a local SQLite database at `<GFLOW_CLI_HOME>/gflow.db` (default) that records provenance for every new image and video operation.

### What is stored

| Field | Stored? |
|---|---|
| Profile name | Yes |
| Flow project ID, media ID, workflow ID, operation ID | Yes |
| Local file paths or cloud URIs of downloaded assets | Yes |
| Prompt text | Yes (default) — set `GFLOW_CLI_HISTORY_PROMPTS=redacted` to store hash only |
| Prompt SHA-256 hash | Yes (always) |
| Asset metadata: model, aspect ratio, dimensions, seed, timestamps | Yes |
| Signed CDN URLs | **Never** — stripped by `redact_metadata` before DB write |
| reCAPTCHA tokens | **Never** — stripped by `redact_metadata` before DB write |
| Authorization headers and cookies | **Never** — stripped by `redact_metadata` before DB write |

### Privacy controls

- **`GFLOW_CLI_HISTORY_PROMPTS=redacted`** — operation history keeps SHA-256 hashes of prompts and free-text failure details; Flow `PUBLIC_ERROR_*` codes and the job queue's own `error_json` copy stay readable (see [DATA_LAYER.md](DATA_LAYER.md)). A failed lookup can list an entire catalog. Hashing its detail keeps those names out of failure history.
- Usage counters are stored locally and weekly totals with no identifier can be uploaded after the notice and, in the EU/EEA, explicit consent. Turn uploads off with `gflow telemetry off`, `GFLOW_CLI_TELEMETRY=0`, or `DO_NOT_TRACK=1`; see the [full notice](TELEMETRY.md). The daily PyPI update check is separate and can be disabled with `GFLOW_CLI_UPDATE_CHECK=0`.
- `GFLOW_CLI_DB_PATH` lets you redirect the database to any path (e.g. an encrypted volume). A fresh path creates an empty database automatically.

### Redaction guarantee

The `OperationRecorder.redact_metadata` method explicitly strips `signedUrl`, `cdnUrl`, `token`, `recaptchaToken`, `authorization`, and `cookie` keys (case-insensitive, including nested structures) before any data reaches the database. This is covered by unit tests in `tests/data/test_recorder.py`.

### Database file permissions

gflow creates `gflow.db` readable and writable only by its owner: mode `0600` on POSIX, an ACL naming only the current user on Windows. On Windows, a new `gflow.db` and absent `-wal` and `-shm` sidecar files are created with that ACL already in place, so no other account can open them while they carry the directory's inherited permissions. The sidecars are created empty before SQLite connects and again, if absent, before its first write; SQLite reuses them (#1559). Any pre-existing database and `-wal`/`-shm` files are also tightened when gflow opens the database for writing. On Windows, a file gflow created with that ACL is not passed to `icacls` again (#2011); any other file is hardened once per process and again if it is replaced. If opening the database creates its directory on POSIX, that directory is `0700`. gflow never changes the permissions of an existing directory here, because `GFLOW_CLI_DB_PATH` can name one that other software uses. This is best-effort: a failure is logged and does not stop the command.

Limits:

- On Windows, a sidecar that SQLite creates itself carries the directory's inherited ACL until gflow restricts it: when gflow could not create it first, or when another connection's last close removes it between gflow's pass and SQLite's first write. The same window applies to a new `gflow.db` when gflow cannot create it owner-only and falls back to a plain create (logged as `data_store_db_create_failed`). A handle another account opens in that window keeps working after the ACL changes, so keep a `GFLOW_CLI_DB_PATH` database in a private directory.
- On Windows, permissions someone explicitly granted on an existing `gflow.db`, `-wal`, or `-shm` file are kept.
- Another account that shared the database through group, other, POSIX ACL or inherited Windows permissions loses access to it.
- On POSIX, a database file that another account owns stays accessible to that account. On macOS, ACLs inherited from the directory are kept.
- Use a directory that only your user can write to. An account that can write to it can replace the database or its name, and gflow then writes to the replacement.
- FAT/exFAT volumes and some network shares do not store these permissions.

Use full-disk encryption (FileVault / BitLocker / LUKS) if you store sensitive prompts and need at-rest protection.

## Cloud storage

When [`GFLOW_CLI_STORAGE_URI`](EXTERNAL_STORAGE.md) is set, generated asset
bytes are uploaded to the configured S3/GCS/MinIO bucket instead of local asset
files. This is explicit user configuration, not telemetry.

Security responsibilities for cloud storage:

- Keep AWS/GCS credentials out of Git and shell history. Prefer the provider's
  normal credential chain or short-lived environment variables.
- Lock bucket public access unless you intentionally need public outputs.
- Configure encryption, retention, lifecycle, and audit logging at the bucket
  layer. `gflow-cli` does not manage provider-side IAM policy.
- Treat object names and `cloud_uri` values as metadata. The local SQLite
  catalog stores those URIs so `gflow data media <media-id>` can find outputs.

`gflow-cli` still redacts Flow signed CDN URLs before writing metadata. Bucket
URIs are not signed Flow URLs; they are the durable output locations you asked
the CLI to write.

## CI / Repository security controls (v0.6.0a5+)

The following controls are active on this repository to prevent accidental leakage of personal data, session artefacts, or credentials:

| Control | Where | What it catches |
|---|---|---|
| **GitHub Secret Scanning + Push Protection** | GitHub Settings → Code security | OAuth tokens, API keys, Google credentials — blocked server-side before the commit lands |
| **`gitleaks` secret scan** | CI job `secrets-scan` (runs first, never skippable) | Entropy-based + regex detection of secrets across the full diff |
| **CodeQL** | `.github/workflows/codeql.yml` on pushes and pull requests to `develop` and `main`, and weekly | Insecure code patterns in Python, JavaScript/TypeScript and the workflows; `tests/` and `scripts/dev/spike_*.py` are not analysed |
| **`detect-secrets` baseline** | `.pre-commit-config.yaml` + `.secrets.baseline` | Catches high-entropy strings and keyword patterns at commit time |
| **Repo hygiene script** | CI step + pre-commit | Blocks tracked images (`*.jpg/jpeg`), CDP lock files, test_assets output dirs, hardcoded Windows paths in any `.py` file |
| **`.gitignore` hardening** | `.gitignore` | Last-resort catch-all for untracked files |
| **CODEOWNERS** | `.github/CODEOWNERS` | Ensures security-sensitive files (auth, CI, hygiene gate) always request maintainer review |
| **Dependabot** | `.github/dependabot.yml` | Weekly alerts + PRs for outdated Python and Actions deps. Routine minor/patch bumps are **grouped** into one PR per ecosystem; majors open individually, and security updates stay ungrouped so an advisory fix does not wait for the weekly batch |
| **Security fix merge** | `.github/workflows/security-fix-merge.yml`, every six hours | Merges a Dependabot pull request that fixes a known vulnerability in one package of the root `uv.lock`, once all its checks pass and the release is a day old. `scripts/ci/dependency_fixes.py` lists what stays open for a maintainer |
| **Security page check** | `scripts/ci/check_security_alerts.py`: release step 4c, and weekly in `deps-watch.yml` (code scanning) | An alert or draft advisory that waited 14 days without being fixed or dismissed with a reason |
| **Label sync** | `.github/workflows/labels.yml` | Keeps the labels `dependabot.yml` references (`dependencies`, `python`, `github-actions`) actually present — Dependabot can apply a label but never create one, and a missing label silently drops the label from every bump PR |
| **Least-privilege CI tokens + SHA-pinned actions** | every `.github/workflows/*.yml` | Each workflow's default `GITHUB_TOKEN` is scoped read-only (jobs elevate only what they need); every `uses:` action is pinned to a full commit SHA so a hijacked upstream tag cannot inject code — Dependabot's `github-actions` group keeps pins fresh |
| **Test-count floors** | CI test jobs via `scripts/ci/check_test_count.py` | A green build that ran nothing is not green: collection collapse (bad marker/`-k`, broken conftest) fails the job even when pytest exits 0 |
| **OpenSSF Scorecard self-run** | `.github/workflows/scorecard.yml` (weekly + on `develop` pushes) | Continuous supply-chain posture score, published publicly — see below |

### OpenSSF Scorecard

[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/ffroliva/gflow-cli/badge)](https://scorecard.dev/viewer/?uri=github.com/ffroliva/gflow-cli)

[OpenSSF Scorecard](https://scorecard.dev) is an automated audit of a repository's
**supply-chain security posture**, scored 0–10 across ~18 checks. Highlights of
what it measures here: CI token permissions (least privilege), whether actions
and dependencies are pinned to immutable revisions, branch protection, code
review practice, presence of SAST/fuzzing, dangerous workflow patterns, whether
releases are signed, and how actively the project is maintained.

The score is recomputed by our own SHA-pinned `scorecard.yml` workflow weekly
and on every `develop` push, with `publish_results: true` — so the badge above
and the [public viewer](https://scorecard.dev/viewer/?uri=github.com/ffroliva/gflow-cli)
always reflect the current state (the badge links there for the full
per-check breakdown). The run also uploads a SARIF report to the repository's
Security tab. Scoring wasn't enabled until *after* the least-privilege +
SHA-pinning hardening landed, so the published history starts from the
hardened state. The score is a posture indicator, not a guarantee — some
checks (e.g. CII Best Practices, fuzzing) are simply not pursued at this
project's scale.

### Known residual risk: git history

Commit `369fd1e` (2026-05-16) pushed artefacts that have since been removed from HEAD via `git rm --cached`. The data exposed was:

- Windows username (`your-user`) and Google profile name (`my-profile`) in script source files
- A CDP browser lock file (contained browser PID and port — no auth tokens)
- AI-generated JPG images (no PII)
- Flow UI element dumps in JSON (no auth tokens, UI text only)

**These commits remain in git history.** Any existing clone of the repo contains them. A `git filter-repo` history rewrite was decided against (fix-forward, see ADR #3 in `PLAN.md`) to avoid breaking forks and existing clones. The exposed data is PII (name, profile name) but not credentials — no Google tokens, passwords, or API keys were committed.

**To fully purge the history** (if your risk posture requires it):
```bash
# Install: pip install git-filter-repo
git filter-repo --path my-profile/ --invert-paths --force
git filter-repo --path-glob 'test_assets/smoke_*/' --invert-paths --force
git filter-repo --path-glob 'test_assets/debug_*/' --invert-paths --force
git push --force --all
# Notify all forks and ask them to re-clone.
```
Note: GitHub's fork network means forks created before this date may still hold the original objects. History rewrite does not remove data from existing forks.



For users on shared / multi-user / production-adjacent machines:

- [ ] **Enable full-disk encryption** (FileVault on macOS, BitLocker on Windows, LUKS on Linux). Protects session cookies if the machine is lost.
- [ ] **Use a dedicated Google account** for `gflow-cli` automation if your main account has sensitive data (Gmail, Drive, etc.). Compromising the session compromises the *whole* Google account, not just Flow.
- [ ] **Set `GFLOW_CLI_HOME` to a non-default path** if you want the session away from the standard `LOCALAPPDATA` / `~/.local/share` location for any reason (auditability, separate volumes).
- [ ] **Use `--profile sandbox`** for short-lived experiments. Easy to delete (`rm -rf $GFLOW_CLI_HOME/profile_sandbox`) without disturbing your main profile.
- [ ] **Rotate sessions monthly** by signing out of Google → re-running `gflow auth login`. Limits blast radius of an unnoticed session theft.
- [ ] **Pin a gflow-cli version** in production (`uv tool install gflow-cli==0.5.0a1`) and review release diffs before upgrading.
- [ ] **Keep the package up-to-date for security fixes.** Subscribe to GitHub Releases for `ffroliva/gflow-cli`.
- [ ] **Scan your repo for accidentally-committed profiles** before pushing: `git ls-files | grep -E "profile_|cookies\.json|\.env$"`.

## "I committed a session by mistake"

If a profile dir or `.env` containing real secrets ever lands in a Git repo:

1. **Rotate immediately** — go to <https://myaccount.google.com/security> → "Your devices" → Sign out the leaked session. Then `gflow auth login` to mint fresh cookies. Treat any Gemini API keys in the same `.env` as compromised; revoke and rotate at <https://aistudio.google.com/apikey>.
2. **Purge from history** — `git rm` is insufficient; the secret remains in the Git object store. Use `git filter-repo`:
   ```bash
   git filter-repo --path-glob 'profile_*/' --invert-paths --force
   git filter-repo --path '.env' --invert-paths --force
   git push --force --all
   ```
3. **Tell collaborators** they need to re-clone. Old clones still hold the leaked secret.
4. **If the repo is public**, assume the secret is permanently compromised (search engines and tools like GitHub's secret scanner index quickly). Step 1 is your only mitigation.

## `.gitignore` rules in this repo

The repository's [`.gitignore`](https://github.com/ffroliva/gflow-cli/blob/develop/.gitignore) excludes:

```
auth/                    # any project-local auth dir
profile_*/               # any Chromium profile (regardless of name)
*.cookies.json           # exported cookie jars
storage_state.json       # Playwright storage_state output
secrets.json             # generic secrets file (commonly used by other tools)
*.env                    # any .env file (the .env.template is committed; .env is not)
```

These are belt-and-braces protection for the case where a user puts profiles inside the repo dir. **Default profile location is outside the repo** (`$LOCALAPPDATA/ffroliva/gflow-cli/...`, `~/.local/share/gflow-cli/...`). The `.gitignore` is the second line of defence.

## Local files over MCP

Several MCP tools read a local file and may upload it to the signed-in Flow account. `gflow serve`
therefore reads inputs only from the output directory and the directories listed in
`GFLOW_CLI_MCP_INPUT_DIRS`, after resolving symlinks and `..`. `gflow mcp run` (stdio) is started by the
user on their own machine and applies the same rule only when that setting is set. See
[MCP.md § Local input files](MCP.md#local-input-files).

- List directories that hold only material intended for Flow, never a home directory.
- A prompt counts as an input when the `reverse-engineer` prompt tool is requested and the prompt
  names an image or video file: the same rule applies, and the queued job opens no other file.
  Network paths outside those directories are refused on stdio too, as for every other file input.
- The check runs when the tool is called. The job then records a SHA-256 of each local file it
  names, and the worker refuses it (exit 11, `charged: no`) before opening a browser or calling a
  provider if a file changed or disappeared while the job waited. Two gaps remain for a local user
  who can write inside a listed directory: a file replaced after that check, while the job is
  already running, and the images a movie manifest names (only the manifest itself is covered).
- Set `GFLOW_CLI_DAEMON_TOKEN` as well: confinement limits what a caller can read, not who may call.

## TLS / network

- All API calls use HTTPS to:
  - `https://aisandbox-pa.googleapis.com` (Flow REST surface)
  - `https://labs.google` (project create + asset URL redirects)
  - `https://generativelanguage.googleapis.com` (planned, official provider)
- No HTTP fallback, no `verify=False`, no custom CA bundles. Standard system trust store.
- Playwright's bundled Chromium handles cert pinning for Google domains as a real Chrome would.

## Dependencies

Audited with `pip-audit` in CI on every push. Major dependency surface:

- `playwright` — Microsoft, mature, security-reviewed, large user base. **Also the HTTP transport** (`page.request.post`) — auto-attaches Google session cookies; no separate `httpx`/`requests` runtime dep.
- `click` — Pallets, decade-old, stable.
- `rich` — Textualize, mature.
- `pydantic` / `pydantic-settings` — Pydantic, used by FastAPI ecosystem.
- `structlog` — Hynek Schlawack, mature.
- `tenacity` — Mature retry-helper, used widely in async-Python ecosystems.

No transitive dep with known CVEs at the time of v0.1.0 scaffold.

### Optional `patchright` engine — elevated supply-chain trust

The `gflow-cli[patchright]` extra (opt-in via `GFLOW_CLI_BROWSER_ENGINE=patchright`)
installs **Patchright**, a single-maintainer package that ships a **patched
Chromium driver**. Because that driver *is* the browser process that loads your
real Google session — it has direct access to session cookies, the OAuth Bearer
token, and SAPISID — it carries a higher blast radius than an ordinary Python
dependency: a compromised release could exfiltrate the full Google session.

Controls:

- **Optional-only** — never in the base `dependencies`; the default install pulls
  neither the package nor its driver.
- **Exact-pinned** (`patchright==1.64.4`) so a release cannot silently move the
  browser binary underneath you.
- **Security-review-required on bump** — a Patchright version change is treated
  like a browser-binary change, NOT a routine dependabot auto-merge. The exact
  pin alone does **not** enforce this: Dependabot's `uv` ecosystem rewrites a
  constraint standing in an update's way rather than respecting it (PR #465 did
  exactly that to playwright's upper bound). The enforcement is the explicit
  `ignore` entry in `.github/dependabot.yml`, guarded by
  `tests/test_playwright_pin.py::test_dependabot_ignores_driver_engine_bumps`.
- **Announced, not applied** — because Dependabot stays silent about driver
  releases, the weekly `driver-watch` job (`.github/workflows/deps-watch.yml`,
  `scripts/ci/driver_watch.py`) compares the playwright and patchright pins with
  PyPI and opens or updates one `driver-watch` issue per package when a release
  falls outside its pin, and closes it (as completed) once the pin admits the
  release. To decline a release, close its issue as **not planned**; the job does not
  reopen it. It never opens a PR or changes a pin.
- Default engine is `playwright` (Microsoft, security-reviewed); patchright is an
  experiment you opt into per the trade-off above.

## Reporting

| Issue type | How |
|---|---|
| **Security vulnerability** (RCE, auth bypass, secret leak in logs/output) | Report privately via GitHub's [private vulnerability reporting](https://github.com/ffroliva/gflow-cli/security/advisories/new) form. **Do not** open a public GitHub issue. |
| **Suspected supply-chain compromise** | Open a private GitHub Security Advisory at <https://github.com/ffroliva/gflow-cli/security/advisories/new>. |
| **Functional bug** (something just broke) | Public issue at <https://github.com/ffroliva/gflow-cli/issues> — include error output, OS, Python version. |
| **Documentation issue** (this page is wrong / unclear) | PR welcome. |

Acknowledgement target: **48 hours** for security reports. Initial fix or mitigation: **7 days** for high/critical, best-effort for medium/low.

## Disclosures

| Advisory | Severity | Problem | Fixed in |
|---|---|---|---|
| [GHSA-7g97-pfw8-q5c4](https://github.com/ffroliva/gflow-cli/security/advisories/GHSA-7g97-pfw8-q5c4) | Medium | Signed links and tokens can remain in error messages, logs and debug files | 0.124.0 |
| [GHSA-55jr-fh48-3x3f](https://github.com/ffroliva/gflow-cli/security/advisories/GHSA-55jr-fh48-3x3f) | High | Session cookies, a Bearer token and signed links in the log when a browser request fails | 0.123.0 |
| [GHSA-66mq-28hh-4f85](https://github.com/ffroliva/gflow-cli/security/advisories/GHSA-66mq-28hh-4f85) | Medium | A caller of `gflow serve` can make the server read and upload a local file | 0.122.0 |
| [GHSA-hqfj-4jww-76f2](https://github.com/ffroliva/gflow-cli/security/advisories/GHSA-hqfj-4jww-76f2) | High | Path traversal in the output paths of the MCP image and video tools | 0.92.0 |
| [GHSA-8cj7-455j-qc5q](https://github.com/ffroliva/gflow-cli/security/advisories/GHSA-8cj7-455j-qc5q) | High | `gflow serve` does not verify the configured daemon token | 0.75.0 |

## See also

- [DISCLAIMER](https://github.com/ffroliva/gflow-cli/blob/develop/DISCLAIMER.md) — legal scope & takedown policy
- [AUTHENTICATION](AUTHENTICATION.md) — full auth lifecycle
- [CONFIGURATION](CONFIGURATION.md) — secret-bearing env vars
