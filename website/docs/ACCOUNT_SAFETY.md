---
description: "How gflow-cli limits account risk when it automates Google Flow: human-like pacing, loud failures instead of retries, and honest reports when Google blocks."
---

# Account safety: gflow-cli and your Google account

> **The short answer.** gflow-cli automates Google Flow on your own Google
> account, and that carries real account risk that nothing on this page removes.
> What gflow-cli does is avoid looking like a bot *by not behaving like one*, fail
> loudly instead of hammering a surface that pushed back, and tell you the truth
> when Google blocks it. What it does **not** do is hide from Google.
>
> This page exists because everything below was already true and scattered across
> five files, so a reasonable person could not find it before deciding to install
> ([#602](https://github.com/ffroliva/gflow-cli/issues/602)).

Read [DISCLAIMER.md](https://github.com/ffroliva/gflow-cli/blob/develop/DISCLAIMER.md) first — it is the legal statement. This
page is the operational one.

## Two different things people mean by "will I get banned?"

They have different answers, so separate them:

| Risk | What it is | What it costs | How it shows up |
|---|---|---|---|
| **Rate limiting / quota** | Daily/per-minute model quota reached, or HTTP 429 throttling (including speech/transcription endpoints) | Nothing — you wait for the quota or throttle to reset (or switch models when a generation quota is hit) | Exit **4** (**40** with `GFLOW_CLI_EXIT_CODES=2`), `RateLimitError` |
| **A WAF / reCAPTCHA block** | Google's bot-scoring decided a *profile* looks automated | Nothing directly, but that profile is unusable until the score decays | Exit **10**, `WafRejectionError`, `PUBLIC_ERROR_UNUSUAL_ACTIVITY` |

Neither is an account ban. **We have never observed an account ban**, on any of
the test accounts, across the project's life. That is an honest observation and
**not** a guarantee — absence of evidence on a handful of accounts is weak
evidence of absence, and Google's terms are Google's to enforce.

The cost model matters too: **credits are only spent on Veo video.** Images and
composition operations bill against a per-model daily quota rather than credits,
so most failure modes cost you nothing but time — see the cost note in the
[README](https://github.com/ffroliva/gflow-cli/blob/develop/README.md#why-gflow-cli).

## What gflow-cli does to stay unremarkable

None of this is stealth. It is the difference between "software using a browser"
and "software that obviously is not a human".

**It uses system Chrome, and only where it must.** Every browser gflow starts is
system Chrome (`channel=chrome`) on the saved profile; a silent downgrade to bundled
Chromium is treated as a **fatal error**, not a fallback (#222). For the measured
request shapes, Chrome runs headless only to mint the reCAPTCHA token, and the request
goes to Flow over direct HTTP. The commands that still drive Flow's interface run it
headed, except `video extend` on flow.google.com, the page fallback of `media trash` /
`media restore`, the video download-menu upscales (4K unmeasured), image-to-image from one local `--ref` file in an existing project with `nano2` on an otherwise direct request, a credit-capped text-to-video of an explicit measured key, reference-to-video from one local image, and a `movie run` with no characters and no instruction cards, which run headless under `auto` (`GFLOW_CLI_TRANSPORT=ui_automation` keeps them headed); `GFLOW_CLI_BROWSER_VISIBILITY=headed` shows the window for every command. The
per-command list is in [BROWSER_MODES](BROWSER_MODES.md). The headless mint was
measured as accepted on two accounts on Windows
([spike](https://github.com/ffroliva/gflow-cli/blob/develop/docs/superpowers/spikes/2026-11-27-direct-video-and-headless-mint.md)); macOS,
Linux and accounts Flow serves on labs.google are unmeasured.

**Except credit reads.** On Windows and Linux, `gflow credits` and `gflow_get_credits` send
the profile's saved Google session from gflow's own HTTP client by default, with no browser
(see [KNOWN_ISSUES](KNOWN_ISSUES.md#the-direct-credits-read-uses-the-profiles-saved-google-session-outside-chrome)).
`GFLOW_CLI_WIRE_READS=0` turns it off.

**Every interaction delay is randomised.** Individual clicks, panel waits and
type actions are jittered by ±25% around their base value, specifically to break
the perfectly-uniform timing signature that deterministic Playwright automation
produces. This is always on and is not configurable.

**Submissions are paced.** Every multi-prompt path — `image batch`,
`image t2i` with `--prompts-file` / `--stdin` / multiple prompts, and `gflow run`
image batches — inserts a **random 0.5–1.5 s pause between submissions** by
default. This is the knob you can widen; see below. Note this is *between
prompts*, and is a different mechanism from the ±25% per-interaction jitter above.

**One project per run, not one per prompt.** Repeated `project.createProject`
calls between generations add to the bot-like signature, so multi-prompt runs
create a single shared project, and `--project` lets repeated runs reuse a standing
one — single-prompt `t2i`/`i2i`, multi-prompt `t2i`, and `gflow run` then create none.

**Each account gets its own isolated browser profile** under `GFLOW_CLI_HOME`.
The tool never touches your everyday Chrome profile, and profiles do not share
cookies or WAF heat.

**It refuses rather than retries.** A run that cannot do what you asked aborts
*before* submitting — unreachable UI arm (exit 28), selector drift (exit 23),
unavailable model (exit 23), tier refusal (exit 22). This matters for account
safety, not just correctness: a tool that retries into a wall raises the profile's
score every time. The tier-403 path documents this explicitly — **it must not
auto-retry, because retrying only inflates per-profile heat.** The one exception
is an unbilled `PUBLIC_ERROR_UNUSUAL_ACTIVITY` refusal on `direct_http`, which is
retried once from a fresh browser process as described below.

## What it deliberately does not do

- **No IP rotation, and no proxy unless you set one.** By default your requests come from
  your connection. [`GFLOW_CLI_BROWSER_PROXY`](CONFIGURATION.md#gflow_cli_browser_proxy)
  routes the browser through **one** proxy you choose, for networks where Google is
  reachable only that way. Google watches where a session comes from, so: sign in, renew
  and generate through the **same** proxy; point `HTTPS_PROXY` at the same exit, so
  gflow's own HTTP calls do not leave from a second IP; and remember that a shared or
  commercial proxy IP carries other people's reputation, which can trigger "Confirm it's
  you" checks or reCAPTCHA refusals on your account.
- **No fingerprint spoofing**, beyond the opt-in patched engine below. No canvas
  noise, no UA lying, no timezone games.
- **No stealth headless mode.** The headless browser announces itself as
  `HeadlessChrome` in its user agent; gflow does not hide that. The patchright option
  is not a headless disguise either.
- **No pretence that it is not automation.** It drives a browser; Google can see a
  browser being driven.
- **No ToS circumvention claim.** Automating Flow may violate Google's terms. That
  is your decision to make, on your account.

The reasoning is deliberate: evasion is an arms race with a party that has far
more information than we do, and a promise we could not keep. Modest, honest
pacing is defensible; a stealth feature that fails silently in six months is not.

## What you can tune

| Knob | When to reach for it |
|---|---|
| `--jitter 10-30` / [`GFLOW_CLI_JITTER_RANGE`](CONFIGURATION.md#gflow_cli_jitter_range) | After a 403, or before a large batch. Widens the between-submission pause. `--jitter 0` disables pacing entirely (don't) |
| `--project <id>` | Repeated runs (`t2i`, `i2i`, multi-prompt `t2i`, `gflow run`) — avoids project churn |
| [`GFLOW_CLI_BROWSER_ENGINE=patchright`](CONFIGURATION.md#gflow_cli_browser_engine) | Opt-in patched Playwright that avoids the `Runtime.enable` CDP leak, for stronger reCAPTCHA-Enterprise evasion on the **headed** path. Install separately (`pip install 'gflow-cli[patchright]'`). Not a headless unlock |
| `--profile <name>` | Spread work across profiles; a profile that has been driven hard is the "hottest" |

## Field data — what actually triggers a block

None of the numbers below are limits Google Flow publishes; they are observations
from individual profiles and vary by profile and session history.

**One profile (labs.google, [#241](https://github.com/ffroliva/gflow-cli/issues/241), 2026-07-05):**

- 3-prompt runs spread **30–60 min apart**: all passed.
- A burst of **~14 image submissions in ~10 minutes**: ended in a 403.
- After **~30 min cooldown**, individually paced calls (45–120 s apart) on that
  same profile and project: 4/4 passed.

**One user-reported profile (`flow.google.com`, `gflow-cli 0.120.0`, text-to-image, [#2284](https://github.com/ffroliva/gflow-cli/issues/2284), 2026-12-20 to 2026-12-21):**

- **Recovery took hours, not 30–60 minutes:** refused at 10:19:34 UTC
  (`PUBLIC_ERROR_UNUSUAL_ACTIVITY`, exit 10); still refused at 12:54:51 UTC
  (**2 h 35** later); a single-prompt, single-image probe succeeded at 13:55:09 UTC
  (**3 h 35** after the first refusal, 1 h after the second).
- **The tolerated rate dropped after a refusal:** at ~340–350 s between submits
  (about 5 per 30 min; the report calls it 4 per 30 min), 9 images passed (07:51–08:38 UTC), then 7 more passed before the
  8th submit (5th inside a 30-min window) was refused at 10:30:24 UTC. After
  a silence (reported as 3 h 33; the timestamps are 4 h 33 apart), one probe at
  15:03:12 UTC passed; 3 images ~5 min 45 apart
  passed (15:03, 15:09, 15:15 UTC), and the 4th at 15:20:33 UTC (4 images inside
  17 min) was refused. A rate that passed before a refusal was refused after it.
- **Working cadence reported since on that profile** (a single-profile data point,
  not a published or guaranteed limit): at least 600 s between submits, at most
  2 per 30 min, at most 4 per hour, and after a refusal at least 3 h 30 of silence
  followed by one single-image probe.

Flow's WAF reacts to **cumulative cadence**, not to any single request, and a
profile's tolerance can stay lower after a refusal than before it. Full guidance:
[DEBUGGING § WAF cadence](DEBUGGING.md#waf-cadence).

## When Google does push back

You will see `WafRejectionError` (exit 10) and `PUBLIC_ERROR_UNUSUAL_ACTIVITY`.
It is **per profile, not per account** — the same code path on a different
profile of the same account has succeeded the same day.

With `GFLOW_CLI_AGENT_CENTRIC_COMPOSER=1` a single-result run reports the same refusal as exit 10,
read from the agent channel's stream when that read succeeds (if the browser session for it cannot open, the
run can still end as exit 9), and asks to check the project and credit balance before running
again (`next_action: reconcile`): whether a refused channel send bills is not measured. Do not retry it
before the cooldown ends. The read was confirmed on one real refusal, on macOS; whether it changes how often
Flow refuses is not measured.

On the default `direct_http` transport, gflow retries an unbilled
`PUBLIC_ERROR_UNUSUAL_ACTIVITY` submit refusal **once**, from a new browser
process (`headless` under `auto` or `headless`, `headed` under `headed`; direct
`image upscale` under `auto` retries `headed`): a page Flow had refused stayed
refused for about 20 minutes in measurement, while a fresh browser process was
accepted. A second refusal is final (`charged: "no"`, `retryable: false`,
`next_action: "wait"`), which means **each refused direct submit can be sent
twice**. A run with several prompts continues after a refusal by default, so it can send two
submits per refused prompt; `--fail-fast` stops at the first one. There is **no setting to disable this single
refusal retry** while staying on `direct_http` (`GFLOW_CLI_TRANSPORT=ui_automation`
switches off direct HTTP altogether and drives Flow's UI instead, where a refused
submit is not retried). A `video upscale` with no scale given then tries the
download menu at 720p or the 270p GIF, never 1080p again, and keeps the refusal if
neither is offered ([#1911](https://github.com/ffroliva/gflow-cli/issues/1911)).

A refused **video upscale** may not be a bot check at all: on one account whose download menu
did not offer the scale, Flow refused every upscale request the same way, and waits of up to an
hour did not clear it. Check the clip's download options in Flow before waiting
([DIRECT_TRANSPORT § Refusals observed](https://github.com/ffroliva/gflow-cli/blob/develop/docs/DIRECT_TRANSPORT.md#refusals-observed)).

1. **Stop.** Each rejected request can raise the score further.
2. **Wait for recovery, then send one small probe.** Recovery time varies — it was
   ~30 min on one profile ([#241](https://github.com/ffroliva/gflow-cli/issues/241))
   and between 2 h 35 and 3 h 35 on another user-reported profile
   ([#2284](https://github.com/ffroliva/gflow-cli/issues/2284)) — so plan for
   hours rather than a fixed 30–60 minutes. When you resume, send **one** small
   probe first, and pace below the rate that triggered the refusal.
3. **Use the account in real Chrome** in the meantime — genuine human interaction
   lowers the score.
4. **Switch profile** if you need to keep working.
5. **Widen the jitter** when you resume.

Full entry, including the structlog signature to confirm it:
[KNOWN_ISSUES § batchGenerateImages HTTP 403](KNOWN_ISSUES.md).

## What we cannot tell you

- Whether Google will change its stance, its scoring, or its terms.
- Whether your account, workload or region behaves like our test accounts.
- Whether a WAF block ever escalates to an account action — **we have not seen
  it**, and we cannot promise it does not happen.

If account risk is unacceptable to you, the honest recommendation is not to use
this tool, or to use it on an account whose loss you could absorb. That
recommendation is not a formality.
