# Spike record: the video upload consent key gates the dialog, read at page load (#1496)

**Date:** 2026-12-07 · **Runs:** 2, identical · **Cost:** 0 credits · **Script:**
[`scripts/dev/spike_video_upload_consent_key.py`](../../../scripts/dev/spike_video_upload_consent_key.py)
· **Surface:** flow.google.com, English UI, Windows, one account (headed Chrome)

## Question

The [2026-12-01 record](2026-12-01-video-upload-consent-storage.md) reports that Flow keeps
the video upload-rights acceptance only in the page's `localStorage`, under
`flow-video-upload-consent-dismissed`. #1496 proposes an owner opt-in under which gflow writes
that key before a video upload. Two things decide whether that works:

1. Is the key the whole gate, so that `true` suppresses `<flow-upload-consent-dialog>`?
2. When does the app read it: when the dialog is due, or once when the page boots?

## Method

Each arm drives the shipped upload path (`_mc_upload_video._upload`) in a fresh, empty project.
Every request to the video upload route (`/upload/v1/flow/upload/video/`) is aborted by
`page.route`, so no file is stored. The dialog is never clicked. A page reload between arms
closes an open dialog without answering it. The key's original value is restored at the end.
The readings were registered in the script's docstring before the first run.

| Arm | Key before the upload |
|---|---|
| A | `"false"`, set after the page loaded (control) |
| B | `"true"`, set after the page loaded |
| C | `"true"`, set and then the page reloaded |
| D | removed, then the page reloaded (what the app writes by itself) |

## Observation

Two runs, identical results:

| Arm | Dialog | Upload requests that left the page | Result |
|---|---|---|---|
| A | shown | 0 | exit-27 fail-fast, as today |
| B | **shown** | 0 | the value set after load was ignored |
| C | not shown | 13 (all aborted; the app retries a failed resumable upload) | the upload proceeded |
| D | — | — | the app writes `"false"` on load when the key is absent |

The value persists across a reload: the app does not overwrite a `"true"` it finds at boot.
The value is the string `"false"` / `"true"`. The same string `"false"` was found on disk in a
second profile's `Local Storage` LevelDB.

## Reading

Pre-registered row 2: **the key is the gate, and the app reads it only when it boots.** A
value written into an already-loaded page has no effect until the next load.

## Consequences for gflow

- An opt-in can work without clicking anything, so it needs no locale-dependent anchor.
- The value has to be in `localStorage` before Flow's scripts run: an init script on the
  browser context (runs before page scripts on every load), or a write followed by a reload.
- The acceptance persists in the profile. Writing `"true"` once accepts for every later run on
  that profile, whether or not the opt-in is still set.
- All video uploads go through `_mc_upload_video._upload` (`video extend`, `video edit`, and
  `video r2v --ref <clip>`, routed to edit), each on a browser page. Image consent is a
  separate, server-side account flag and is not covered.

## Open

- One account and one locale. The key name and the read-at-boot behaviour are the app's, not
  the account's, so a second account is a confirmation, not a precondition.
- Whether the upload succeeds end to end after `"true"` (the spike aborted it) is covered by
  the feature's e2e.
