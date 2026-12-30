---
description: "How gflow-cli signs in to Google Flow: one browser login, a reusable profile, headless renewal, several accounts, and how to revoke a saved session."
---

# Authentication

`gflow-cli` does **not** re-implement Google OAuth. Instead it piggybacks on Playwright's persistent context: you sign in once through a real Chromium window, and the resulting cookie jar is reused by every subsequent CLI invocation as the HTTP transport's session. The actual REST calls go to `aisandbox-pa.googleapis.com` over HTTPS — Playwright's `page.request` API auto-attaches the right cookies, so there is no token to extract or refresh manually.

This page documents the full lifecycle: capture, storage, reuse, refresh, multi-account, revocation.

## Why piggyback on a browser session

| Alternative considered | Why rejected |
|---|---|
| Re-implement Google's OAuth dance | Google's web SSO involves anti-automation challenges (CAPTCHA, device verification). A community SDK can't reliably ship that. |
| Extract the bearer token from cookies and use `httpx` directly | Tokens are short-lived and tied to a refresh flow we don't have. Re-implementing the refresh is brittle. |
| Use a service-account JSON | Flow doesn't currently support service accounts on the consumer tier. |
| Pure stored cookie jar (no Playwright) | Some Flow endpoints set additional `x-` headers based on Chromium fingerprint; matching them by hand is fragile. |
| **Playwright persistent context (chosen)** | Captures session once, reuses indefinitely, refreshes automatically on idle, auto-attaches every header Flow expects. One-time cost: a ~150 MB Chromium download. |

## High-level flow

```text
                                          ┌──────────────────────────┐
  $ gflow auth login   ──────────────────►│  Playwright launches a   │
                                          │  HEADED Chromium window  │
                                          └────────────┬─────────────┘
                                                       │
                                                       ▼
                              ┌──────────────────────────────────────┐
                              │  User signs into Google,             │
                              │  lands on labs.google/fx/tools/flow  │
                              └────────────┬─────────────────────────┘
                                           │
                                           ▼
                              ┌──────────────────────────────────────┐
                              │  Cookies + IndexedDB persist to       │
                              │  $GFLOW_CLI_HOME/profile_<name>/       │
                              │  (Chromium user-data-dir layout)      │
                              └────────────┬─────────────────────────┘
                                           │
                                           ▼
  $ gflow image t2i ...                    (later, headed by default)
                                           │
                                           ▼
                              ┌──────────────────────────────────────┐
                              │  Playwright launches system Chrome   │
                              │  on the same profile dir: headless   │
                              │  to mint the reCAPTCHA token for a   │
                              │  measured direct-HTTP request, headed│
                              │  for the UI surfaces (BROWSER_MODES).│
                              │  The profile's cookies go with each  │
                              │  request. No token plumbing needed.  │
                              └──────────────────────────────────────┘
```

## Session storage

### Default location (well-known per OS)

The session is **always stored outside the project tree** in a stable, user-local directory. `gflow-cli` resolves the path via [`platformdirs`](https://github.com/platformdirs/platformdirs) — same conventions used by `pip`, `poetry`, `uv`, `httpx`, etc.

| OS | Default profile dir |
|---|---|
| Windows | `%LOCALAPPDATA%\ffroliva\gflow-cli\profile_<name>\`  (e.g. `C:\Users\<you>\AppData\Local\ffroliva\gflow-cli\profile_default\`) |
| macOS | `~/Library/Application Support/gflow-cli/profile_<name>/` |
| Linux (XDG) | `$XDG_DATA_HOME/gflow-cli/profile_<name>/` (typically `~/.local/share/gflow-cli/profile_<name>/`) |

> ⚠️ **The session is NOT stored in the OS temp dir** (`/tmp`, `%TEMP%`). OS temp dirs get periodically reaped (boot-time cleanups, `tmpwatch`, `cleanmgr`), which would force you to re-login every reboot. We use the persistent user-data-dir instead — same place a regular Chromium profile lives.

### Override

Set `GFLOW_CLI_HOME` to put profiles anywhere you want:

```bash
# Linux/macOS
export GFLOW_CLI_HOME=/secure-volume/gflow-cli

# Windows (PowerShell)
$env:GFLOW_CLI_HOME = "D:\gflow-cli"
```

Resulting profile dir becomes `$GFLOW_CLI_HOME/profile_<name>/`.

### What's actually inside a profile dir

A profile dir is a full Chromium user-data-dir. The interesting files for `gflow-cli`:

```
profile_alex/
├── Default/
│   ├── Cookies              ← SQLite DB of cookies (incl. Google session)
│   ├── IndexedDB/           ← Flow's per-account state
│   ├── Local Storage/       ← Some Flow client config
│   └── Preferences          ← Chrome-level settings
├── .gflow_account           ← signed-in Google email (written by auth login)
├── .gflow_browser_strategy  ← "chrome" or "internal" (transport selector)
├── BrowserMetrics-spare.pma
└── (lots of other Chromium files we don't care about)
```

`.gflow_account` contains the plain email address (`alex@example.com`) and is
written by `gflow auth login` immediately after the session is verified. If no address can
be read from a verified session, the login still succeeds and any old file is removed. It is the
source of truth for "which Google account is this profile signed into?", surfaced by
`gflow auth list` and `profile_store.list_profiles()`.

**Treat this directory as a secret.** It contains active Google session credentials. See [SECURITY.md](SECURITY.md) for hardening.

### Why it must be `.gitignored`

Even though profiles live outside the repo by default, three scenarios can put them inside:

1. A user sets `GFLOW_CLI_HOME=.` from inside the repo (e.g. for a sandboxed dev session).
2. A test fixture writes a temporary profile to `tests/fixtures/profile_*/`.
3. Someone clones the repo into a path that already has a `gflow-cli/` folder with a profile.

`.gitignore` covers all three by excluding `auth/`, `profile_*/`, `*.cookies.json`, `storage_state.json`, `secrets.json` at the repository root. Never disable these rules. If you accidentally `git add` a profile, see [SECURITY § "I committed a session by mistake"](SECURITY.md#i-committed-a-session-by-mistake).

## Commands

### `gflow auth` (no subcommand)

The bare command does the right thing based on current state:

- **No profiles yet** → automatically launches `gflow auth login` to create one.
- **One or more profiles** → prints the inventory table (profile names, session present, last used, default marker, full path).

```text
$ gflow auth

Profiles in /home/you/.local/share/gflow-cli

  Default  Name          Google account          Session   Last used (UTC)        Profile dir
    ●      default       you@gmail.com            present   2026-05-09 14:42:18    /home/you/.local/share/gflow-cli/profile_default
           work          you@work.example.com     present   2026-05-08 09:11:02    /home/you/.local/share/gflow-cli/profile_work
           experiments   unknown                  missing   -                      /home/you/.local/share/gflow-cli/profile_experiments

Use `gflow auth use <name>` to set the default profile.
Use `gflow auth login --profile <name>` to add or refresh a profile.
```

### `gflow auth login`

Opens a headed browser, navigates to `https://labs.google/fx/tools/flow?hl=en`, and waits
for you to sign in. The CLI automatically detects success and persists the session to disk.

```bash
gflow auth login                   # default profile, auto browser
gflow auth login --profile work    # named profile (creates if missing)
gflow auth login --browser chrome  # force the chrome strategy (real Chrome + its profile marker)
```

> **Prefer `--browser chrome`.** Since 2026-10-22 labs.google's session URL answers HTTP
> 410 ([#1023](https://github.com/ffroliva/gflow-cli/issues/1023)), so every login is
> verified against Google's account page with the profile's saved cookies. A
> bundled-Chromium login (`--browser internal`, or `auto` on a machine without Chrome) runs
> that check too ([#1026](https://github.com/ffroliva/gflow-cli/issues/1026)). It is verified
> on Windows; on macOS it is expected to fail (not measured), and generation needs a
> chrome-strategy profile.

Re-running this command refreshes an expired session: it reuses the existing profile dir,
so you typically just have to click "Continue as <you>" on the Google account chooser.
For `AuthMissingError`, complete the Flow sign-in in that profile, then use
`gflow auth status --profile <name>` to verify the saved session.

#### First-run auto-naming

When no `--profile` flag is given and no profiles exist yet, `gflow auth login`
creates a profile with a temporary name of `default`. Once the session is verified
and the signed-in email is known, it **automatically renames** the profile to the
local-part of the email address (e.g. `profile_default` → `profile_alex`) and
updates `config.toml`'s `default_profile` pointer atomically.

The local-part is sanitized to a filesystem-safe name: any character outside
letters, digits, `-`, and `_` is replaced with `-`. So `alex.smith@gmail.com`
becomes `profile_alex-smith` and `user+flow@gmail.com` becomes `profile_user-flow`.
If nothing usable remains, the profile keeps the name `default`.

```text
$ gflow auth login
Launching real Chrome...
[OK] Flow session verified (alex@example.com).
Session saved. Profile dir: …/profile_alex
Renamed profile from default to alex (derived from Google account).
Set alex as default profile.
```

If a profile named after the email local-part already exists, the rename is skipped
and the profile keeps the name `default`.

#### `--account <email>`

Asserts that the login authenticates as one exact Google account. After the
session verifies, the CLI compares the verified email against `--account`
(case-insensitive) and fails with `FlowAccountChooserError` (exit 38) on a
mismatch — including when no verified email was recorded at all, since an
identity assertion that cannot read the identity must not pass.

A mismatch means the profile now holds the *other* account's session, so the
CLI also marks the profile (a `.gflow_account_mismatch` file in its directory
naming the required account). While the mark is there, every command and MCP
tool that generates, edits, reads or renews with the profile refuses it with the
same exit 38 before reading its cookies or opening a browser, so the wrong account
is never billed. `gflow auth status` and the MCP `gflow_auth_status` report the
mark (exit 38, the `flow-account-chooser` error) without probing the session, and
`gflow doctor` warns about it (exit 33). `gflow models` is the one reader that does
not refuse: it falls back to its saved snapshot or the built-in table, because the
model catalog does not depend on the account.

Re-run `gflow auth login --profile <name> --account <email>` while signed in as
the required account. A login clears the mark only once the profile holds the
account the mark names, or the account a new `--account` asserts; a plain
`gflow auth login` that signs in as someone else keeps the mark and exits 38 again.
If the mark cannot be written (a read-only profile directory), the login still
exits 38.

#### `--browser [auto|chrome|internal]`

| Value | Browser used | When to use |
|---|---|---|
| `auto` (default) | Real Chrome if installed; falls back to internal | First choice for most users |
| `chrome` | System Google Chrome, driven by Playwright (auto-closes) | Required for a chrome-strategy profile |
| `internal` | Playwright's bundled Chromium | Fallback when Chrome isn't installed |

Override with the env var: `GFLOW_CLI_AUTH_BROWSER=chrome gflow auth login`

`internal` now launches with the same anti-automation flags as `chrome` (it previously did
not, which was the configuration Google rejects). It stays a fallback rather than a
recommendation: a profile created by `internal` carries no `chrome` strategy marker, so
generation later opens it with bundled Chromium instead of your real Chrome.

**Why `chrome` bypasses bot detection:** what Google rejects is a browser that *advertises*
automation. Blink sets `navigator.webdriver = true` as a non-configurable native property
unless `--disable-blink-features=AutomationControlled` is passed, and Google redirects that
browser to `/v3/signin/rejected` (the "G12 block"). The `chrome` strategy launches your real
system Chrome through Playwright with that flag plus
`ignore_default_args=["--enable-automation"]`, `chromium_sandbox=True`, and
`no_viewport=True`, so `navigator.webdriver` is `false` and the sign-in proceeds normally.
The block itself is still live — re-measured 2026-09-08; see the G12 entry in
[KNOWN_ISSUES.md](KNOWN_ISSUES.md) for the numbers and their N=1 caveat.

**You don't close the browser — gflow does.** Because gflow owns that Chrome window, it
watches for the completed Flow sign-in and closes the window itself, then prints the
verified account. If you close the window yourself it still works: gflow verifies the
profile exactly the same way and does not treat a manual close as an error.

**What "watches for the sign-in" means, and why it has two signals.** The primary one is the
Flow session endpoint on `labs.google` — the cookie jar is never the authentication
decision, because a cookie can be present while the endpoint still rejects. But for an
account Google serves from `flow.google.com`, labs hands off without ever minting a session,
so that endpoint is an oracle that cannot answer: through v0.77.0 those logins held the
window open for the full timeout while this page promised the opposite
([#849](https://github.com/ffroliva/gflow-cli/issues/849)). gflow now also stops waiting when
the jar carries both halves of a migrated session — the `.google.com` SSO cookie *and* the
`flow.google.com` app-session cookie. That second signal ends a wait; it does not decide
anything. Verification still runs afterwards on what actually landed on disk, and it is still
the only thing that can call a login successful. It asks a server (My Account) and, only if
that request cannot complete, reads Flow's own signed-in workspace.

**A timeout is not a verdict either.** If neither signal fires, gflow closes the window and
*still* reads the profile before failing — "gflow verifies what's on disk either way" is the
promise the sign-in banner makes, and it now holds on every path. A sign-in that completed
while the detector was blind is reported as the success it is; one that really did not
happen keeps the timeout's own wording, which is the message that explains the wait.
If login returns `AuthLoginTimeoutError`, run it again and finish signing in
before the window closes. For `IdentityRecheckPendingError` (also exit 12),
complete Google's identity check until the Flow app opens.

**Automatic fallback, with nothing to choose.** If Playwright can't resolve a Chrome channel
on this machine (a Chromium-only Linux box, for instance), or Google rejects the browser
anyway, `gflow auth login` falls back to the earlier **Passive Capture** flow: Chrome
launched as a plain process with no automation flags and no debugging port, where you close
the window once the Flow editor has loaded and `gflow` extracts the verified session from the
profile. There is no flag and no prompt for this — the fallback simply happens.
If Google rejects the internal login browser (`AuthBrowserRejectedError`), install Google
Chrome and run `gflow auth login --browser chrome` again, keeping any `--profile NAME` you
passed; if Google rejects the automated Chrome launch too, that strategy falls back to the
Passive Capture flow described above.

**Behind a proxy.** Set [`GFLOW_CLI_BROWSER_PROXY`](CONFIGURATION.md#gflow_cli_browser_proxy)
before `gflow auth login`, so you sign in from the same IP you will generate from. Both
login paths use it, including the Passive Capture fallback (as Chrome's
`--proxy-server` switch). Use a proxy without credentials, such as a local Clash on
`http://127.0.0.1:7897`.

**Privacy guard:** The `chrome` strategy strictly refuses to use any profile directory
outside `GFLOW_CLI_HOME`. This protects your primary system Chrome profile from
accidental interference or data corruption.


**Profile open in another Chrome window.** If a Chrome window you opened yourself has this
profile's directory open, Chrome refuses gflow's launch. `gflow auth login`, credits and
generation then stop with exit 11 (`ProfileLockedError`) and say to close that window or
use another `--profile` ([#984](https://github.com/ffroliva/gflow-cli/issues/984),
[#1059](https://github.com/ffroliva/gflow-cli/issues/1059)).

### `gflow auth open`

Opens a headed browser on an **existing** profile without auto-closing, holding the profile's exclusive lock until you close the window or press `Ctrl-C`. For Flow's video upload-rights dialog, prefer [`gflow auth accept-upload-terms --profile <name>`](#accepting-flows-video-upload-terms); use `gflow auth open` for general one-time manual steps that live in the browser profile — such as completing an interstitial or manual inspection — without risking lock contention or macOS Keychain cookie loss ([#1787](https://github.com/ffroliva/gflow-cli/issues/1787), [#1788](https://github.com/ffroliva/gflow-cli/issues/1788)).

```bash
gflow auth open                                  # default profile, matching its saved strategy
gflow auth open --profile work                   # named profile
gflow auth open --url https://flow.google.com/   # explicit https:// landing URL
gflow auth open --browser internal               # force Playwright's bundled Chromium
```

A person must run it in a terminal: it exits 2, before it locks the profile or starts a browser, when stdin or stdout is not a terminal ([#2005](https://github.com/ffroliva/gflow-cli/issues/2005)).

Opening a profile in Chrome records Chrome as its browser, also when another one was recorded, so later commands use Chrome. `--browser internal` applies to that one window and records nothing; it is refused for a profile recorded for Chrome, which Playwright's Chromium must not open. When `CHROME_BINARY` is set, that browser opens whatever `--browser` says, and Chrome is recorded.

For Google's "Confirm it's you" screen, the measured way is [Chrome launched by hand on the profile directory](KNOWN_ISSUES.md#every-command-lands-on-flowgooglecomabout-exit-31-while-gflow-auth-status-says-the-session-is-fine); `gflow auth open` has not been measured for it.

Close the browser window (or press `Ctrl-C`) when finished so cookies and `localStorage` flush to disk and the profile lock is released before running other `gflow` commands. If `gflow` prints a teardown warning (browser close or driver stop timed out or failed), cookies and `localStorage` may not have flushed and a browser process may still hold the profile — close any remaining browser window for that profile before running another `gflow` command. The exit code does not report the warning: it is 0 after you close the window and 130 after `Ctrl-C`. Signing in to a different Google account in the opened window leaves `.gflow_account` stale; run `gflow auth login --profile <name>` when switching accounts so `.gflow_account` is refreshed.

A project create that runs in the browser on flow.google.com records Flow's home walkthrough as seen
in the profile's `localStorage` (`flow-home-walkthrough-seen`), so the tour no longer opens in that profile.

### `gflow auth status`

Reports where the profile lives, then **proves the session**: it probes the session with the profile's cookies (no credits; on flow.google.com this opens a short-lived headless browser) and exits `0` only when the session is verified — `1` otherwise. Handy for scripts: `gflow auth status && gflow run ...`.

```bash
$ gflow auth status
  profile: /home/you/.local/share/gflow-cli/profile_default
  exists: True
  cookies_present: True
  cookies_path: /home/you/.local/share/gflow-cli/profile_default/Default/Cookies
  browser_engine: playwright
Probing Flow session (may take up to ~2 min on a slow network)...
Flow session verified as you@example.com.
```

`cookies_present: True` confirms that the cookie file exists. Use the final probe
result to decide what to do. These five failures return CLI exit 1. The MCP twin
`gflow_auth_status` identifies each by its error type.

| Error type | MCP status | What to do |
|---|---|---|
| `auth-expired` | 401 | The session is dead. Run `gflow auth login --profile <name>`. |
| `verification-error` | 503, retryable | The probe could not reach the endpoint. Check connectivity and retry. |
| `profile-marker-missing` | 409 | A failed first login can leave the profile without its `.gflow_browser_strategy` marker. Run `gflow auth login --browser chrome --profile <name>` to recreate it ([#796](https://github.com/ffroliva/gflow-cli/issues/796)). |
| `cookie-store-unreadable` | 409 | Close Chrome windows using the profile and run `gflow auth login --profile <name>`. If login also reports an unreadable store, follow its recovery hint. Deleting `Default/Network/Cookies` signs the profile out ([#796](https://github.com/ffroliva/gflow-cli/issues/796)). |
| `profile-unavailable` | 409, retryable | The local Chrome launch or cookie read failed. See the exception class in `detail`, close Chrome windows using the profile, and retry. Login preserves the Chrome marker in this case ([#1400](https://github.com/ffroliva/gflow-cli/issues/1400)). |

If another gflow process or Chrome window holds the profile, the probe reports
`ProfileLockedError` (exit 11). Follow its hint for that holder. For another
gflow process, the hint identifies the owner and the `GFLOW_CLI_LEASE_WAIT_SECONDS` setting.
See [MCP.md](MCP.md) for the MCP response.

### `gflow auth renew`

Refreshes saved sessions **without signing in again**. Google rotates its session cookies, and
Flow re-mints its own session, only when a real browser visits the app. A profile left unused for
weeks therefore drifts towards an expired session even though nothing about the account changed.
`auth renew` opens the profile in a hidden browser and loads Flow. It then loads
`labs.google/fx/` and waits up to 20 s for the labs app to sign in again on its own: a stale labs
session reports `ACCESS_TOKEN_REFRESH_NEEDED`, and the page renews it through Google without a
prompt. This step mattered because `gflow credits` read its token from that labs session; since
2026-10-22 labs' session URL answers HTTP 410 for every account
([#1023](https://github.com/ffroliva/gflow-cli/issues/1023)), so the step finds nothing to
renew. `gflow credits` no longer needs it: it reads the balance from flow.google.com
([#795](https://github.com/ffroliva/gflow-cli/issues/795)).
The browser saves whatever cookies were rotated, and the
result is verified exactly like `gflow auth status`. It spends no credits.

```bash
gflow auth renew                    # the default profile
gflow auth renew --profile work     # one named profile
gflow auth renew --all --json       # every profile with a saved session
```

It exits `0` when every renewed profile verifies and `1` otherwise. An account that Flow sends to
its public `/about` page (see [KNOWN_ISSUES](KNOWN_ISSUES.md)) never finishes the labs sign-in,
so it needs `gflow auth login`. A profile counts as renewed only when labs.google was seen to
refresh it: if labs is unreachable or answers unreadably (a network that blocks `labs.google`,
say), the row is `labs_unverified` and the command exits `1` even though the Flow session
verifies. A profile another gflow process is using is skipped, not failed. A profile whose browser setting is not usable (an invalid `CHROME_BINARY`, say) is reported as `configuration_error` with the reason, the other profiles still renew, and the command exits `11`. A profile whose session check could not run on this machine is reported as `profile_unavailable` and fails the run (retry it). It cannot bring back a session Google has **revoked**
(a password change, "sign out of all devices", an identity re-check). That still needs
`gflow auth login`. Without `--profile` or `--all`, missing or ambiguous profiles exit `2` before
launching a browser; under `--json` or `-o json`, the failure is emitted as the standard
`no-profile` or `no-default-profile` JSON error payload. `gflow credits user|list --refresh` runs
the same renewal automatically for
a profile whose credits read fails with an expired session. Over MCP, that case is reached
through `gflow_get_credits(refresh=true)`; `auth renew` itself has no MCP tool.

With `-o id`, preflight refusals write their plain diagnostic to stderr and leave stdout empty.

### `gflow auth list`

Same output as bare `gflow auth` when profiles exist — useful when you want the table even from a script (no auto-login fallback).

```text
$ gflow auth list

Profiles in /home/you/.local/share/gflow-cli

  Default  Name       Google account          Session   Last used (UTC)        Profile dir
    ●      alex       alex@example.com          present   2026-05-28 10:14:22    …/profile_alex
           work       alice@work.example.com  present   2026-05-27 08:30:01    …/profile_work
           old        unknown                 missing   -                      …/profile_old
```

The **Google account** column shows the email address from `.gflow_account`. Profiles
created before develop post-v0.9.1 (before this feature shipped) will show `unknown`
until `gflow auth login` is re-run against them — every login that can read an address
writes the file.

`--json` includes `google_account` per entry:

```bash
$ gflow auth list --json | jq '.[] | {name, google_account}'
{"name": "alex", "google_account": "alex@example.com"}
{"name": "work", "google_account": "alice@work.example.com"}
{"name": "old",  "google_account": null}
```

### `gflow auth use <name>`

Sets `<name>` as the default profile. Persisted to `$GFLOW_CLI_HOME/config.toml`.

```bash
gflow auth use work
# Default profile set to work
# Persisted in /home/you/.local/share/gflow-cli/config.toml
```

After this, every command without `--profile` and without `GFLOW_CLI_PROFILE` resolves to `work`.

### Default profile resolution

Precedence (highest first):

1. **CLI flag** `--profile <name>`
2. **Env var** `GFLOW_CLI_PROFILE`
3. **`config.toml`** `default_profile` (set by `gflow auth use`)
4. **Auto** — if exactly one profile exists, it becomes the de-facto default.
5. **Fail** with `no-default-profile` if several profiles exist and none of (1)–(3) is set. Choose one with `--profile <name>` or set the default with `gflow auth use <name>`.

For `no-profile`, run `gflow auth list` to check the name. If the profile is
missing, create it with `gflow auth login --profile <name>`.

The first successful `gflow auth login` automatically sets the new profile as default (so a single-account user never sees "no default" friction).

### `gflow auth logout`

Deletes the profile dir and clears it as default if it was set. Confirms before destroying state — pass `--yes` to skip the prompt for scripts.

```bash
gflow auth logout                     # uses resolved default
gflow auth logout --profile work
gflow auth logout --profile work --yes  # no confirmation
```

### Accepting Flow's video upload terms

```bash
gflow auth accept-upload-terms --profile work
```

Before an account's first video upload, Flow asks the account owner to confirm they hold
the rights to use the video. gflow never accepts that confirmation on its own: when an
upload meets it, the command stops with exit 46 (`UploadConsentRequiredError`,
`next_action: "consent"`) and nothing is uploaded or spent.

The account owner records the acceptance once per profile with this command. It must run
in a terminal (stdin and stdout), prints what is affirmed, and asks for the profile name
to be typed back; there is no `--yes`, and no MCP tool can run it. It then opens Chrome on
flow.google.com, headed, and stores the acceptance where Flow keeps it: the
`flow-video-upload-consent-dismissed` value in the profile's `localStorage`. It reports
success only after a reload reads the value back.

- It applies to every later video upload by any gflow process on that profile (CLI,
  `gflow serve`, `gflow mcp run`, agents), with no further prompt.
- It is tied to the gflow profile, not to the Google account: another profile signed in
  to the same account needs its own run.
- It covers video only. The image confirmation follows the Google account; accept it once
  by uploading an image in Flow.
- gflow has no command to undo it yet. To undo it by hand, start Chrome with
  `--user-data-dir=<profile_dir>` (no gflow command using the profile), open
  flow.google.com, and remove that `localStorage` key in the developer tools.
- If an upload still stops with exit 46 after the command ran on that profile, Flow has
  changed where it keeps the acceptance; report it.

Agents must never run this command for the account owner, including through a terminal
emulator: the acceptance affirms the owner's rights to the content.

## Profile naming

### Convention

Use a short, stable identifier derived from the Google account you're signing in with.
The auto-rename on first login handles this for you: if you run `gflow auth login`
without `--profile`, the profile ends up named after your email local-part automatically.

For subsequent accounts, pass `--profile` explicitly:

```bash
gflow auth login --profile alice        # alice@example.com
gflow auth login --profile bob-work     # bob@work.example.com
gflow auth login --profile personal     # or any name you prefer
```

### Why avoid `default`

A profile named `default` is opaque — you can't tell which Google account it holds,
what locale it uses, or whether it's still valid just from the name. The auto-rename
handles the common case; if you find yourself with an old `default` profile you'd
like to rename, use:

```bash
gflow auth use default     # confirm it's the one you want to rename
gflow auth login           # re-runs login against the default; auto-renames on success
```

Or rename it manually:

```bash
# Verify the email first
gflow auth list

# Then re-login under a meaningful name
gflow auth login --profile alex
gflow auth logout --profile default --yes   # delete the old one
```

### One Google account, multiple profiles

Each `gflow auth login --profile <name>` creates an independent Chromium user-data-dir.
You can have multiple profiles pointing at the same Google account — they each hold their
own cookie jar and Flow project history. This is intentional: it lets you isolate
experiments, run a "clean" profile for testing, or keep a production profile separate
from a sandbox one.

`gflow auth list` surfaces the Google account for each profile, making duplicates visible:

```
Default  Name           Google account           Session
  ●      alex           alex@example.com           present
         sandbox        alex@example.com           present   ← same account, different dir
         work           alice@work.example.com   present
```

gflow does **not** enforce uniqueness across profiles — two profiles pointing at the same
account is valid and supported. The data layer (`gflow data`) keys records by
`profile_name`, so each profile builds its own independent generation history.

## Multiple accounts

Run any command with `--profile <name>` to use a different session:

```bash
gflow auth login --profile personal
gflow auth login --profile client-a
gflow auth login --profile client-b

gflow image t2i "test"          --profile personal
gflow image t2i "client work"   --profile client-a
```

Each profile is fully isolated (its own cookies, its own Flow project history). **Different profiles run fully in parallel** — each acquires its own cross-process `ProfileLease` on its own canonical directory, so concurrent `gflow` calls across profiles never contend. **The same profile can only ever have one active holder.** A cross-process advisory lock (`ProfileLease`, kernel `flock`/`msvcrt.locking`) enforces this fail-fast: a second call against an already-leased profile — whether it's another `gflow` invocation, the `gflow serve` daemon, or an MCP tool call — is rejected immediately with `ProfileLockedError` (exit code 11); it never blocks or waits for the lease to free up.

For automated multi-account work: a per-profile Page pool (`GFLOW_CLI_CONCURRENCY=N`, 1–16, shipped in v0.4.0a2) opens N Playwright Pages on one shared BrowserContext within a single profile, but no current CLI command drives more than one generation concurrently through it — the one caller that used to (a manifest-driven video batch runner) never worked and was removed. Cross-profile parallel runs remain "one shell per profile"; same-profile contention is a fast, typed rejection rather than a Chromium crash (see [KNOWN_ISSUES § Same profile can't be used in parallel](KNOWN_ISSUES.md#same-profile-cant-be-used-in-parallel)).

## Refresh / expiry

Google sessions don't have a fixed lifetime; they expire when:

- You change your Google password.
- You remove the device from your account at <https://myaccount.google.com/device-activity>.
- A long stretch of inactivity passes (typically months).
- You explicitly sign out from another device's session manager.

When this happens, the next REST call returns 401/403 and `gflow-cli` raises `AuthExpiredError` with a remediation hint:

```text
ERROR: Auth expired for profile 'default'.
Run: gflow auth login --profile default
```

Two cases look the same at that point and are fixed differently:

- **Stale, not revoked.** This is the common one: the profile has simply not been opened for a
  while. Google's cookies are still good but have not been rotated, and only a browser visit
  rotates them. Run [`gflow auth renew`](#gflow-auth-renew). It renews the session headlessly
  with no sign-in. (Until 2026-10-22 this case was labs' lapsed NextAuth token, and
  `gflow credits --refresh` renewed it; labs' session URL is gone now, see #1023.)
- **Revoked.** A password change, a removed device, or Google asking to "Confirm it's you" cannot
  be renewed from cookies. `auth renew` reports "could not be renewed" (or names Flow's public
  `/about` page). Re-running `gflow auth login` refreshes the cookies in place, and no other state
  is lost.

> **Renewal signs in headlessly** (until 2026-10-22; labs' session URL now answers 410, so
> this step finds nothing to renew). The labs re-sign-in runs Google's OAuth hop in a headless
> browser, which identifies itself as `HeadlessChrome` (only `navigator.webdriver` is hidden).
> Generation runs headed by default, so this is the one Google sign-in gflow does headless.
> It worked on 7 of 7 recoverable profiles on 2026-10-14. If Google ever starts challenging it,
> fall back to `gflow auth login`. Note that `gflow_get_credits(refresh=true)` lets an agent
> trigger a renewal on every expired profile.

## Chromium downgrade guard

Chrome profiles are not backward-compatible: opening a profile with an **older**
Chromium major version than the one that last wrote it triggers Chromium's
downgrade cleanup, which can leave the newer store — session cookies included —
unreadable. That surfaces later as a mystery logout after a gflow/Playwright
downgrade (or a Chrome-strategy profile silently falling back to an older
bundled Chromium).

Every bundled-Chromium open of a persisted profile (the generation client, the
UI-automation transport, the experimental transports, and the headless
verification probe) first compares the profile's `Last Version` file against
the active engine's bundled Chromium (`playwright`, or `patchright` when
selected) and **refuses to open on a major-version downgrade** (`ProfileEngineDowngradeError`, exit 11) with
an error naming both versions:

```text
ERROR: Profile at ~/.gflow/profile_default was last written by Chromium 150.x,
but the installed Playwright bundled Chromium is older (149.x). ...
```

Remedies: upgrade so the bundled Chromium is at least the profile's version
(`gflow update`, then `playwright install chromium`), or re-create
the profile with `gflow auth login` — login is deliberately *not* guarded, it
re-mints the session and rewrites the profile, making it the recovery path.
The guard is best-effort: profiles under the `chrome` strategy (real Google
Chrome opens them) and any unreadable/unknown version skip the check. One
surface nuance: the headless verification probe is fail-closed by contract, so
a refusal there is reported as a verification failure rather than exit 11 —
the version details still land in the structured log
(`browser_manager.profile_engine_downgrade`).

## Session verification (cookie-store fast path)

Since v0.17.0, profile verification (run by `gflow auth login --browser chrome` after
capture) is handled by `gflow_cli.auth.verification.verify_flow_profile`, which probes
Flow's `/fx/api/auth/session` endpoint **directly from the Chrome cookie store** via
`browser_cookie3` + `httpx` — no browser launch needed (contributed in PR #168 by
@3mora2). Two hardening behaviors:

- **Encrypted/locked store fallback** — if the cookie store can't be read (e.g.
  Windows DPAPI decryption fails, or the store is locked by a running Chrome), the
  verifier falls back to a marker-gated Playwright probe. The chrome marker is written
  before verification so the fallback can find the profile; on failure only a
  *speculative* marker write is rolled back — a previously-verified profile survives a
  transient probe failure.
- **Transient-error retry** — HTTP 429/503/504 and network errors retry with
  exponential backoff before the verifier gives up.
- **macOS skips `browser_cookie3`** ([#1396](https://github.com/ffroliva/gflow-cli/issues/1396)) —
  on macOS, `browser_cookie3` fetches "Chrome Safe Storage" from the Keychain and raises a
  password prompt on every read, so the cookie-store read goes through the profile's own
  Playwright context instead. This is why `GFLOW_CLI_WIRE_READS` defaults to `false` on macOS.

The outcome is the same `AUTHENTICATED` / no-session decision documented under
[`gflow auth status`](#gflow-auth-status); only the transport is faster. Cookie
extraction lives in `gflow_cli.auth.cookies`.

## Threat model & limits

| Threat | Mitigation |
|---|---|
| Session file leaked to a public repo | `.gitignore` excludes profile dirs at every layer. Recommended belt-and-braces: keep the gflow-cli home outside the repo (default location via `platformdirs` already does this) and run `git status` before any commit. Automatic in-repo detection is on the backlog (not yet scheduled). |
| Multi-user shared machine | Profiles live under each user's home dir; OS file permissions (`0700` on POSIX, ACL on Windows) prevent cross-user reads by default. |
| `gflow-cli` itself becomes malicious | The package is open-source under MIT; pin a version (`uv tool install gflow-cli==0.57.0`) and review release diffs before upgrading. |
| Stolen laptop | Anyone with disk access has your session. Use full-disk encryption (FileVault, BitLocker, LUKS). Consider a dedicated `--profile sandbox` for short-lived experiments. |
| Sharing a profile between machines | Technically works (copy the profile dir), but Google may flag the device-fingerprint mismatch as suspicious. Re-login on the new machine instead. |

For deeper guidance see [SECURITY.md](SECURITY.md).

## FAQ

**Q: Can I use `gflow-cli` without a browser at all?**
A: Only for `auth login`. Sign-in needs Chromium so you can solve any 2FA/CAPTCHA challenge interactively, which needs a display once. After that, the measured image and video request shapes start Chrome headless only to mint the reCAPTCHA token and go to Flow over direct HTTP, with no display. The commands that still drive Flow's interface (edit, character create, reference-to-video with more than one reference and others) open a headed window and need a display, or a virtual one such as Xvfb; `video extend` on flow.google.com drives it headless. The per-command list is [BROWSER_MODES](BROWSER_MODES.md); the setting is [CONFIGURATION.md § `GFLOW_CLI_HEADLESS`](CONFIGURATION.md#gflow_cli_headless). macOS and Linux are unmeasured for the headless mint.

**Q: Does this support Google Workspace SSO?**
A: Yes — sign in normally during `auth login`. Whatever your IdP flow looks like in the browser, that's what you'll go through. The captured cookies are the same.

**Q: What about MFA / passkeys?**
A: Handled by the browser during `auth login`. You'll do the MFA challenge once; subsequent CLI calls reuse the cookies.

**Q: How do I rotate a session?**
A: Sign out of your Google account from the browser (any browser), then run `gflow auth login` again. The old cookies are now invalid; new ones replace them.

**Q: What happens when My Account cannot be reached during `auth status`?**
A: On the migrated host, verification first asks My Account. If that request cannot complete, it reads `https://flow.google.com/` in the same cookie context and accepts the session only if the visible project-creation control, or the home page's projects tab (the home opens on its other tab when Flow last showed that one, where no creation control renders), renders on that exact origin and path. An HTML 200, saved cookies, a public landing page or an identity challenge never authenticate. The probe clicks nothing and submits nothing.
