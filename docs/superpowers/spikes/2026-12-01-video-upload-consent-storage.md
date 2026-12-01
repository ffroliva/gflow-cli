# Spike record: where Flow keeps the video upload consent (#1540)

**Date:** 2026-12-01 · **Cost:** 0 credits · **Source:** a contributor observation reported on
[#1540](https://github.com/ffroliva/gflow-cli/issues/1540); not re-measured by the maintainers.

## Question

Flow holds an account's first upload behind a one-time "rights to use this <image|video>"
confirmation, `<flow-upload-consent-dialog>`, which gflow never accepts (#719). For images the
acceptance follows the Google account. Does the video acceptance follow it too, or does a gflow
profile that has never accepted it meet the dialog even when the same account accepted it in
another browser?

## Observation (as reported)

The report on #1540 describes a $0 DOM, network and bundle inspection on flow.google.com
(Omni 1.2 Flash, a local `.mp4` and `.jpg` attached in Main Composer Ingredients, billed
`batchexecute` requests aborted before they were sent):

- The image consent is persisted server-side as an account consent flag, so it follows the
  Google account.
- The video consent sends no request. It is stored only in the page's `localStorage`, under the
  key `flow-video-upload-consent-dismissed` (boolean, default `false`, set to `true` when the
  user agrees).
- Both are rendered by the custom element `<flow-upload-consent-dialog>`.

The contributor's pull request (#1674) also reports a $0 check of the fail-fast: on a copy of a
profile with only `localStorage['flow-video-upload-consent-dismissed']` cleared, the dialog
returned on the next video upload.

## Consequences for gflow

- A gflow profile has its own browser storage, so accepting the video consent in an everyday
  Chrome does not carry over. The remediation for exit 27 on a video upload first asks the
  user to accept it once in Chrome started on the gflow profile directory (with
  `--password-store=basic` on macOS and Linux, the store gflow seals the profile's cookies
  with, #222; Chrome ignores the flag on Windows), while no gflow command, `gflow serve` or
  `gflow mcp run` is using that profile.
- The upload driver detects `<flow-upload-consent-dialog>` by element and fails at once with
  exit 27 when it opens before any upload request has left the page
  (`src/gflow_cli/api/transports/_mc_upload_consent.py`).
- gflow neither clicks the dialog nor writes the `localStorage` key: either would affirm, on
  the account owner's behalf, that they hold the rights to the content (#719).

## Open

The storage location rests on the contributor's observations. The offline tests cover the
fail-fast and the remediation text; only a maintainer repetition of the cleared-key check is
outstanding.
