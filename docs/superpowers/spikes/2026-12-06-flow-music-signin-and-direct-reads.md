# Flow Music: sign-in from a gflow profile and reads without a browser (#1539)

**Question.** Can a gflow Chrome profile, already signed in to Google, sign in to Flow Music,
and can the session it yields be used without a browser? This is Task 5 of the
[audio spikes plan](../plans/2026-12-05-audio-spikes/PLAN.md); the reads are the read-only part
of Task 7.

**Method.** [`scripts/dev/spike_flow_music_signin.py`](../../../scripts/dev/spike_flow_music_signin.py),
readings pre-registered in its docstring. It runs on a probe profile, 2026-12-05/06, headed,
under the profile's lease. A person clicked "Sign in with Google" once (run 5). A second run
(run 6) started already signed in and needed no interaction. The script records navigations
without their queries, request paths and statuses, session lifetimes, booleans and top-level
JSON keys. No token, cookie value or key is written. Runs 1–4 found nothing because of
problems in the script, not in Flow Music: a listener on one tab only, a sign-in made in a
different browser, a window closed early, and a cancelled run.

## Observed

**Sign-in (run 5):**

| t (s) | Step |
|---|---|
| 13.1 | `GET sb.flowmusic.app/auth/v1/authorize` → 302 |
| 13.4 | `accounts.google.com/v3/signin/accountchooser` |
| 16.0 | `accounts.google.com/signin/oauth/v3/consent` |
| 18.7 | `GET sb.flowmusic.app/auth/v1/callback` → 302 |
| 18.8 | `www.flowmusic.app/auth` |
| 19.4 | `POST sb.flowmusic.app/auth/v1/token` → 200 |

- About 5.4 s on Google's pages. The account chooser and the consent screen were both shown,
  although the same Google account had already signed in to Flow Music from another browser.
- The session is stored in two cookies on `www.flowmusic.app`, `sb-sb-auth-token.0` and `.1`.
  They are not HttpOnly and hold one value: `base64-` followed by base64url JSON, 4,751
  characters in all. Nothing is stored in localStorage or IndexedDB.
- The session JSON holds `access_token`, `token_type: bearer`, `expires_in: 3600`,
  `expires_at`, `refresh_token`, `provider_token`, `provider_refresh_token` and `user`;
  `user.app_metadata.provider` is `google`.
- The Supabase `apikey` header is sent with every `sb.flowmusic.app` request. It is the
  project's public client key.

**Reads with no browser (run 6, Python `httpx`, the session taken from the profile):**

| Request | Bearer token | Cookies only |
|---|---|---|
| `GET sb.flowmusic.app/auth/v1/user` (plus `apikey`) | **200** | — |
| `GET www.flowmusic.app/__api/billing/credits` | **200**, keys `add_token_transactions`, `data` | 401 |
| `GET www.flowmusic.app/__api/models` | **200**, key `models` | 403 |

**Renewal with no browser (run 7, `--refresh`):**

| Step | Result |
|---|---|
| `POST sb.flowmusic.app/auth/v1/token?grant_type=refresh_token` (plus `apikey`) | **200**; new `access_token` (3,600 s) and a **rotated** `refresh_token`; reply keys `access_token`, `expires_at`, `expires_in`, `refresh_token`, `token_type`, `user` (no `provider_token` fields) |
| Rotated session written back into the profile's two cookies in the site's format (`base64-` base64url, 3,180-character chunks) | read back from the profile as the new session |
| `GET /__api/billing/credits` with the read-back token | **200** |

## Reading

- **Flow's credentials do not carry over, but the gflow profile can sign in once.** Flow Music
  uses its own Supabase session. One interactive Google sign-in, an account choice and a
  consent, is needed per profile. Pre-registered row: "a consent or account-chooser screen".
  Whether a later sign-in from the same profile is silent is unmeasured, and with a refresh
  token it may never be needed.
- **`/__api/` is REST authenticated by the Bearer token alone,** and it works outside the
  browser. Pre-registered rows "step 1 is 200" and "step 2 is 200 with a bearer". No anti-bot
  token was involved in these reads.
- **The session renews with no browser and stays in the profile.** Pre-registered rows "step 3
  is 200 with a new refresh token" and "rotated session written back reads again". Because the
  refresh token rotates, whatever renews it must store the new session; a copy left behind
  becomes stale.
- **The session carries Google OAuth tokens** (`provider_token`, `provider_refresh_token`), so
  stored sessions need the same owner-only protection as Flow's cookies, and they must never be
  logged.

## Not measured

- How long the refresh token lives, and whether reusing an old one revokes the session (not
  provoked).
- Whether anything needs the `provider_token` fields, which a refresh does not return; the
  write-back kept the earlier ones.
- The generation request, job polling, download and their auth (Task 7).
- Whether a repeat sign-in from the same profile skips the chooser and consent.
- What `/__api/models` lists and the shape of the credit records: measured in the
  [generation-wire spike](2026-12-06-flow-music-generation-wire.md).
