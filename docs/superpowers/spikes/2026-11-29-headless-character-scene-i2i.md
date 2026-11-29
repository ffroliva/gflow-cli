# Spike: characters, scenes and local-reference i2i in a headless browser (#1554)

**Date:** 2026-11-29 · **Account:** one, served flow.google.com · Windows 11, Chrome stable

Each surface was run through the real CLI with `GFLOW_CLI_BROWSER_VISIBILITY` (or
`--browser-visibility`) set to `headless`, then `headed` as the control. Readings were
pre-registered in the scripts' docstrings: same result in both modes means headless is safe; a
failing headed control means headless is unmeasured.

## Characters ([`scripts/dev/spike_headless_character.py`](../../../scripts/dev/spike_headless_character.py))

| Step | Headless | Headed (control) |
|---|---|---|
| `character create --image <jpg>` | exit 23, `UiSelectorDriftError`: the character editor did not respond (click timeout) | the same |
| `character create --face-prompt` | exit 7: "Flow RPCs have been deprecated and disabled" | the same |
| `character list --json` | exit 0, empty list (the project holds no character) | the same |
| `character show` / `rm` | exit 11, not found (nothing was created) | the same |

Creation fails in the control, so headless is **unmeasured** for every character command. The
create defect is [#1587](https://github.com/ffroliva/gflow-cli/issues/1587). `list` matched,
but on an empty project, which exercises no parsing; it stays headed with the rest.

## Scenes ($0)

| Step | Headless | Headed (control) |
|---|---|---|
| `scene create <workflow>` | exit 3, HTTP 410: no access token in `/fx/api/auth/session` | the same |
| `scene show --scene <id>` | exit 3, the same 410 | the same |

Both read the labs.google session token Google retired for every account; the surface cannot be
driven on flow.google.com in either mode
([#639](https://github.com/ffroliva/gflow-cli/issues/639)). Headless is **unmeasured**; scenes
stay headed.

## `image i2i --ref <local file>` (image quota, 0 credits)

`gflow image i2i "the same cube, painted blue" --ref <jpg> --project <existing> --json`, model
`nano2`, count 1:

| Run | Headless | Headed (control) |
|---|---|---|
| 1 | exit 0, `route: ui`, `visibility: headless`, 1 image, 55 s | exit 0, `route: ui`, `visibility: headed`, 1 image, 39 s |
| 2 | exit 0, the same, 52 s | exit 0, the same, 59 s |

Same behaviour. The file was the project's own generated image, so the CLI resolved it to an
in-project reference that keeps its local path, and Flow's UI attached it.

A newly drawn file takes another path: the live e2e
(`tests/e2e/test_local_ref_headless_bdd.py`) shows it uploaded over the wire and generated
directly (`route: direct`), so before this change such a run launched a headed browser it did
not need.

Both shapes join the measured headless UI surfaces: every reference comes from a local file, in
an existing project, on a request that would otherwise go direct. Mixed references, characters,
a new project and other models are not measured and stay headed.

## Not measured

macOS, Linux, a second account, accounts Flow serves on labs.google. A new file whose direct
upload fails falls back to Flow's file-upload dialog in the same headless browser; that
attach path was not observed (the measured UI path is the in-project picker).
