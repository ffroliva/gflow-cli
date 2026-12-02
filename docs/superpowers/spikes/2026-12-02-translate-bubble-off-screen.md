# Spike: Chrome's Translate bubble during off-screen generation runs (#1695)

**Date:** 2026-12-02 · **Cost:** $0 (temporary profiles, no account, a local page)

## Question

On a Windows whose Chrome language is not English, an off-screen generation run opens
Chrome's "Translate this page?" bubble at the top-left of the desktop, although gflow
passes `Translate` in its `--disable-features` switch. Which launch setting keeps the
bubble closed?

## Method

`scripts/dev/spike_translate_bubble.py` launches system Chrome 158 through Playwright with
gflow's generation arguments (headed, `--window-position=-30000,-30000`, `locale="en-US"`,
`Accept-Language: en-US`, the merged `--disable-features` switch) on a fresh temporary
profile. The Chrome UI language is forced to `zh-CN` through the profile's `Local State`
(`intl.app_locale`), which reproduces a Chinese Windows on an English one. Each arm loads
an English or a Portuguese page from `127.0.0.1`, waits six seconds, and lists the visible
top-level windows owned by the script's own Chrome processes (Win32 `EnumWindows`). A
window on a monitor other than the off-screen main window is the bubble. Every run starts
and ends with the unchanged launch as a positive control.

## Results

Four runs; the later runs added arms, so the counts differ per arm.

| Arm | Page | Bubble on screen |
|---|---|---|
| gflow's launch unchanged (control) | English | yes, 10/10 (including the first launch of the merge arm), at `(0, 0, 298, 101)`, title `翻译此页？` |
| gflow's launch unchanged (control) | Portuguese | yes, 3/3 |
| `--lang=en-US` | English | no, 4/4 |
| `--lang=en-US` | Portuguese | **yes**, 3/3 (`Translate this page?`) |
| `translate.enabled: false` in `Default/Preferences` | English | no, 4/4 |
| `translate.enabled: false` in `Default/Preferences` | Portuguese | no, 3/3 |
| pref merged into a profile Chrome had already written (34 keys) | English | first launch yes, after the merge no, 2/2 |
| `--disable-translate` | English | yes, 1/1 |
| `--disable-features` with `TranslateUI,TranslateRanker` added | English | yes, 1/1 |

In every arm that set the preference, Chrome still held `translate.enabled: false` after it
exited, and it kept every other key it had written.

## Findings

- `--disable-features=Translate` (and adding `TranslateUI` / `TranslateRanker`) does not
  stop the bubble on Chrome 158; `--disable-translate` does not either.
- `--lang=en-US` stops it only when the page is English. A non-English page, such as Flow
  under `GFLOW_CLI_LOCALE=pt-BR`, still gets the bubble.
- The profile preference `translate.enabled: false` stops it for both pages, on a new
  profile and on one Chrome has already written, and Chrome keeps it.

## Decision

Before each generation launch, with the profile lease held, gflow merges
`translate.enabled: false` into the profile's `Default/Preferences`
(`browser_manager.disable_translate_offer`). Login launches do not write it; their window is
visible. The preference stays in the profile, so after a generation run a login on the same
profile does not offer translation either.

## Verification

`tests/e2e/test_translate_bubble_e2e.py` (`e2e_auth`, $0, Windows) runs the standalone
generation launch on a throwaway profile with a `zh-CN` Chrome UI against Flow's English
page: no bubble with the fix, and the bubble in a control arm that removes it.

## Not measured

macOS and Linux, a real (not forced) Chinese Windows, the bundled Chromium channel, and the
patchright engine.
