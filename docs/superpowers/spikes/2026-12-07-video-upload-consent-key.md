# Spike record: the video upload consent key gates the dialog, read at page load (#1496)

**Date:** 2026-12-07 · **Runs:** 3 of arms A-D, 1 of arms E-F, results identical across runs ·
**Cost:** 0 credits · **Script:**
[`scripts/dev/spike_video_upload_consent_key.py`](../../../scripts/dev/spike_video_upload_consent_key.py)
· **Surface:** flow.google.com, English UI, Windows, one account (headed Chrome)

## Question

The [2026-12-01 record](2026-12-01-video-upload-consent-storage.md) reports that Flow keeps
the video upload-rights acceptance only in the page's `localStorage`, under
`flow-video-upload-consent-dismissed`. #1496 proposes recording the account owner's
acceptance in a gflow profile by writing that key. Three things decide whether that works:

1. Is the key the whole gate, so that `"true"` suppresses `<flow-upload-consent-dialog>`?
2. When does the app read it: when the dialog is due, or once when the page boots?
3. Can it be written from Flow's home page, with no project open?

## Method

Arms A-D and F drive the shipped upload path (`_mc_upload_video._upload`) in a fresh, empty
project. Every request to the video upload route (`/upload/v1/flow/upload/video/`) is aborted
by `page.route`, so no file is stored. The dialog is never clicked. A page reload between arms
closes an open dialog without answering it. The key's original value is restored at the end.
The readings were registered in the script's docstring before each run.

| Arm | Key before the upload |
|---|---|
| A | `"false"`, set after the page loaded (control) |
| B | `"true"`, set after the page loaded |
| C | `"true"`, set and then the page reloaded |
| D | removed, then the page reloaded (what the app writes by itself) |
| E | on `https://flow.google.com/` (no project): removed + reload, then `"true"` + reload |
| F | back in the project editor after E, then an upload |

## Observation

| Arm | Dialog | Upload requests that left the page | Result |
|---|---|---|---|
| A | shown | 0 | exit-27 fail-fast, as today |
| B | **shown** | 0 | the value set after load was ignored |
| C | not shown | 13 (all aborted; the app retries a failed resumable upload) | the upload proceeded |
| D | — | — | the project editor writes `"false"` on load when the key is absent |
| E | — | — | the home page writes **nothing** when the key is absent; a `"true"` written there survives a reload |
| F | not shown | 12 (all aborted) | a value written on the home page is honoured by the editor |

The value is the string `"false"` / `"true"`, and the app never overwrites a `"true"` it finds
at boot. Separately, a byte search of one other profile's `Default/Local Storage/leveldb`
files found the key with the value `"false"` (a manual check, not part of the script).

## Reading

The key is the gate, and the app reads it only when it boots (pre-registered row 2). The home
page does not boot the code that owns the key, but `localStorage` is shared across the origin,
so a value written there applies to the next editor load. The reading registered for arm E
alone ("E writes nothing: the command must open a project") was incomplete: it did not
foresee arm F, and arm F is the arm that decides where the command can write.

## Consequences for gflow

- The acceptance can be recorded without clicking anything, so no locale-dependent anchor is
  needed.
- The value has to be in `localStorage` before the editor loads. Writing it from the home page
  and reloading satisfies that and needs no project.
- "Flow wrote its default" is not a usable check on the home page (arm E), so a renamed key
  cannot be detected there. A renamed key shows up instead as the dialog returning on the next
  upload, which the existing detection reports.
- The acceptance persists in the profile until the key is cleared.
- Video uploads go through `_mc_upload_video._upload`, called by `video extend` and
  `video edit`, each on a browser page. `video r2v` refuses a clip as a reference (#1540), so
  it uploads images only. Image consent is a separate, server-side account flag and is not
  covered.

## Open

- One account and one locale. The key name and the read-at-boot behaviour belong to the app,
  not the account, so a second account would confirm the result but is not required.
- Persistence after the browser closes, and a successful upload end to end after `"true"`,
  are covered by the feature's e2e.
