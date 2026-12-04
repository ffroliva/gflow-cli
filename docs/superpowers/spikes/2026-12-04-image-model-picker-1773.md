# 2026-12-04 — #1773: the image model picker on flow.google.com build 20261203.00_p0

**Question.** #1773 reports that `image i2i --model nano2.1` with two local `--ref` files
exits 1 with a Playwright `TimeoutError` in `SettingsPaneMixin._select_image_model`: after
the settings pane's model picker is clicked, no `[role='menuitem']` becomes visible within
5 s. Did the picker's menu change on that Flow build?

**Instrument.** `scripts/dev/spike_image_model_picker_1773.py` drives the production path
(`FlowApiClient.generate_image`) and replaces `_select_image_model` with a probe that lists
the pane's `arrow_drop_down` buttons, clicks the first as gflow does, and records role
counts, `aria-expanded` and `elementFromPoint` before the click and 0.5 s, 2 s and 5 s
after. It then aborts before submit. Cost: $0, no quota. Raw output stays in the gitignored
`scripts/dev/_spike_out/`.

**Observed** (one profile served flow.google.com, `gflow doctor` reporting build
`boq_labs-ai-sandbox-frontend_20261203.00_p0`, the reporter's build):

| Reading | Before click | 0.5 s / 2 s / 5 s after |
|---|---|---|
| `arrow_drop_down` buttons in the pane | 1 (`mat-mdc-menu-trigger`, `aria-haspopup="menu"`) | — |
| `aria-expanded` on the picker | `false` | `true` |
| `[role='menu']` | 0 | 1 visible |
| `[role='menuitem']` | 0 | 3 visible: Nano Banana Pro, Nano Banana 2 Lite, Nano Banana 2.1 |
| `menuitemradio` / `option` / `listbox` | 0 | 0 |
| `elementFromPoint` over the picker | the picker's own content | the menu's CDK backdrop |

The production CLI, with the reporter's command shape (two local `--ref` files, `9:16`),
bound `--model nano-pro` and then `--model nano2.1` through the menu
(`migrated.image_model_selected` both times) and saved both images. A run whose model is
already bound skips the menu (`migrated.image_model_already_selected`).

**Verdict.** On this build and account the selectors are current: the picker is the only
`arrow_drop_down` button in the pane and its menu renders `[role='menuitem']` entries
within 0.5 s. The report does not reproduce here, which settles nothing about the
reporter's session: an account in another cohort may render a different pane.

**What the code did prove.** `_select_image_model` let the menu wait's `TimeoutError`
escape unwrapped (exit 1, `charged: maybe`), where the video twin `_select_model` already
raised `UiSelectorDriftError`. Both picker clicks were bare `click()` calls rather than
`_click`, which reports occlusion and visibility when a click expires. Both are fixed; the
failure now exits 23, names the picker's current label, and still produces the incident
bundle.

**What would settle it.** The reporter's incident bundle `ui.json` (the structural DOM of
the pane at the failure), or a run of the spike script on the affected account.

**Root cause, from #1772.** The #1772 reporter (account locale `id`, same Flow version)
read the pane at the failure: it renders the image aspect as
`button.mat-mdc-menu-trigger.aspect-ratio-menu-trigger` (`aria-haspopup="menu"`,
`arrow_drop_down`) **before** the model picker, and its menu holds
`[role='menuitemradio']` ratio items. `_visible_model_picker` took the first
`arrow_drop_down` button in the pane, clicked the aspect trigger, and waited for a
`[role='menuitem']` that never comes. The pane read above, on an account served the radio
variant, has one `arrow_drop_down` button, which is why it does not reproduce here. The
fix excludes `.aspect-ratio-menu-trigger` from the picker and chooses the aspect from the
dropdown by its ratio token when the dropdown is present. The dropdown variant remains
unobserved on any account available here.
