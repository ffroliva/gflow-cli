# Project Status

> Where gflow-cli is in its lifecycle, by release. Updated on every signed tag.
>
> **Status: beta** (PyPI classifier `Development Status :: 4 - Beta`) from the first release after v0.102.1. Each release entry below keeps the label it shipped with.

## Current release

**v0.126.0 — beta.** Flow Music songs are made with Lyria 4, and the weekly telemetry report names where two broad exit codes come from.

**Changed.**
- **`gflow audio generate` and MCP `gflow_generate_audio` make Flow Music songs with Lyria 4** (#2376), at the same 5 Flow Music credits a song. A song is no longer than about 5 minutes; a longer request is looped. A cost gflow cannot confirm is reported as unknown.
- **The weekly telemetry report shows where exits 11 and 23 are raised**, as code names only (exception classes, gflow-cli functions and, where relevant, a third-party package). Queued jobs, multi-prompt batches, and some start-up, `--json` and MCP failures are not covered yet.

Full ledger: [LIVE_VERIFICATION_v0.126.0](LIVE_VERIFICATION_v0.126.0.md).

<details><summary>v0.125.0 — Flow collections, guided setup, repeatable MCP requests</summary>

**v0.125.0 — beta.** Flow collections that local folders follow, a guided installer, and MCP requests that can be repeated without generating twice.

**Security.**
- **Logs are scrubbed of known credential formats as a last step**, whichever part of gflow wrote them. A secret in a format gflow does not know can remain.
- **An MCP job refuses a local file that was replaced while it waited**, and a release is published only from a tag signed by a listed key.

**Added.**
- **`gflow collection`** and its MCP twins, `--collection` on image commands and `image upload`, and local folders that follow the collection.
- **Guided installers and `gflow setup`** for Windows, macOS and Linux.
- **`idempotency_key`** on the MCP generation tools: a repeated request gets the recorded outcome (#2238). Measured on Flow with images; the video tools offline only. The CLI's single-request generation commands take the same key as `--idempotency-key` (offline-verified).
- **`gflow video seam`** (#2171) and word timings with `gflow voice tts --timings` (#2102).

**Changed.**
- **`nano3` can go over direct HTTP at all five classic aspect ratios**, with no reference or with one or two.

**Fixed.**
- **`media trash` and `media restore` work on uploaded images**, and an image inside a collection works as an `image i2i` reference.
- **`--duration` and the output count on right-to-left Flow pages** (#2333): the settings only; a finished video is not measured, so #2333 stays open.

Full ledger: [LIVE_VERIFICATION_v0.125.0](LIVE_VERIFICATION_v0.125.0.md).

</details>

<details><summary>v0.124.0 — ElevenLabs narration and MCP tasks</summary>

**v0.124.0 — beta.** ElevenLabs text-to-speech, MCP tasks as the 2026 protocol defines them, and secrets removed from more diagnostic text.

**Security.**
- **Signed links and tokens are removed from more error messages, log lines and debug files.** A secret in a format gflow does not know can remain, so read a debug file before sharing it.

**Added.**
- **ElevenLabs in `gflow voice tts`** and MCP `gflow_voice_tts`, with a required credit limit and the expected cost shown before sending (#2103).

**Changed.**
- **MCP background jobs are tasks for clients that declare the Tasks extension** (#1105). `tasks/get` and `tasks/cancel` refuse other clients, which should use `wait=true`.

**Fixed.**
- **A reCAPTCHA refusal on the agent-centric composer exits 10** instead of ending as a timeout. Not measured on real Flow with the released code; #2226 stays open.
- **Paid narration is not billed twice for one file**, and running out of ElevenLabs credits exits 37 (#2103).

Full ledger: [LIVE_VERIFICATION_v0.124.0](LIVE_VERIFICATION_v0.124.0.md).

</details>

<details><summary>v0.123.0 — request secrets kept out of the log, refused downloads explained</summary>

**v0.123.0 — beta.** A security and fix release: a failed browser request no longer writes the Google session to the log, refused downloads say why, and errors stop advising a second paid generation.

**Security.**
- **The browser engine's errors no longer quote request headers and links**, so session cookies, the Bearer token and signed links stay out of the log and the output ([GHSA-55jr-fh48-3x3f](https://github.com/ffroliva/gflow-cli/security/advisories/GHSA-55jr-fh48-3x3f)). `gflow logs clean` finds and removes them in logs saved by earlier versions, and `gflow doctor` checks Claude Desktop's.

**Changed.**
- **`image i2i` with `nano3` sends 2 to 5 captioned references over direct HTTP** at 3:4, count 1 (#2142).
- **An unexpected error names its class and a signature** and says how to report it (#2279).

**Fixed.**
- **A refused download link carries a `reason`**, and more of Google's image hosts are accepted (#2279).
- **A refused or interrupted image download no longer advises generating again** (#2275), and a lost connection is a network error, exit 6 (#2271).
- **Uncaptioned images of the same project work as `video i2v` frames** (#2280), and `media restore` restores a character's image (#2201).

Full ledger: [LIVE_VERIFICATION_v0.123.0](LIVE_VERIFICATION_v0.123.0.md).

</details>

<details><summary>v0.122.0 — retired models, reconcile and prompt history</summary>

**v0.122.0 — beta.** The models Flow has retired are gone, `gflow reconcile` settles a job whose outcome was lost, `gflow serve` reads local files only from allowed directories, and prompt history can be read back.

**Security.**
- **`gflow serve` reads local input files only from the output directory and the directories in `GFLOW_CLI_MCP_INPUT_DIRS`.** A client that passes files from elsewhere needs their directory listed.

**Added.**
- **`gflow reconcile <id>`**, MCP `gflow_reconcile_task`: reads the Flow project once and records the outcome it proves (#1199).
- **Prompt history** in `gflow data media` and MCP `gflow_show_media` (#2237), **`gflow request-key`**, **`--env-file`** (#2084) and **Python 3.14**.

**Removed.**
- **`omni-flash`, `veo-fast`, `veo-quality`, `nano-pro` and `image4`** are refused before submit (exit 11, `charged: no`) with a replacement named; `nano-pro` still works with `--provider gemini` (#2068).

**Fixed.**
- **A paid clip that cannot be moved to `--out-file` is kept and recorded**, and an ambiguous edit price is refused (#2066).
- **Older images can be upscaled from Flow's download menu**, and `gflow update` stops before it breaks a Windows `uv tool` install in use (#2208).

Full ledger: [LIVE_VERIFICATION_v0.122.0](LIVE_VERIFICATION_v0.122.0.md).

</details>

<details><summary>v0.121.0 — concurrency, download and local-write fixes</summary>

**v0.121.0 — beta.** A fix release: database and download safety under concurrency, `gflow auth open` refusing callers outside a terminal, faster failure on Flow's agent-composer error row, atomic replacement of local output files, `video extend --ref` with a local image, and `image i2i` with an uncaptioned image of the same project.

**Fixed.**
- **Processes creating a new database at the same time no longer fail with `database is locked`** (#2010).
- **`gflow data download` keeps earlier versions** of a file instead of replacing them (#2060).
- **Queued `out_file` delivery is confined and video edit browser errors are typed** (#2066).
- **`gflow auth open` exits 2 outside a terminal**, and the advice for Google's "Confirm it's you" screen puts Chrome launched by hand first (#2005).
- **A single-image or single-video run stops waiting on Flow's agent-composer error row** (#2168).
- **Local output writes replace existing files atomically** where the platform allows it, with related Gemini API metadata fixes (#2074).
- **`video extend --ref` with a local image waits until the upload is listed** (#1581).
- **`image i2i` sends an uncaptioned same-project image over direct HTTP**, and a character image slot with no local file is recorded in its project (#2111).

Full ledger: [LIVE_VERIFICATION_v0.121.0](LIVE_VERIFICATION_v0.121.0.md).

</details>

<details><summary>v0.120.0 — MCP client setup, free and Flow Music audio, image resolution, pptx export</summary>

**v0.120.0 — beta.** `gflow mcp setup` configures every supported client it finds, `gflow audio generate` takes free Openverse sounds and Google Flow Music, image commands gain `--resolution 1k|2k`, 8K upscale and an editable `.pptx` export, and project creation, rename and generation are handled on more of flow.google.com's layouts (the agent-centric composer and collapsible rail changes are not reproduced live).

**Added.**
- **`gflow mcp setup` adds Codex and Claude Code targets** (#2162); without `--target` it configures every supported client found on the machine and writes the full path to `gflow`.
- **`gflow audio generate` takes `source = "openverse"` (free library sounds, #1797) and `source = "flow-music"` (Google Flow Music, #1539).**
- **`--resolution 1k|2k` on `image t2i` / `image i2i`, `image upscale --scale 8k`, and `gflow image pptx`** (layered SVG to an editable PowerPoint deck), each with its MCP twin.

**Changed.**
- **`gflow mcp setup` without `--target` no longer means Claude Desktop only**; pass `--target claude-desktop` for the previous behaviour.

**Fixed.**
- **`gflow auth status` prints its fields as they are**, with no Rich markup, emoji codes or inserted line breaks.
- **`video extend` and `video chain` refuse to prompt off a terminal**: without `--yes` they stop with exit 2 before any generation.
- **Command metadata marks `image upscale` as `spends_credits: true`** (#2131).
- **Gemini API image targets and recovery edge cases** (#2073): a hard link to the stored image, a directory at the nested path and an existing declared-suffix file are handled, with `declared_suffix_*` warnings.
- **MCP file inputs and `out_file` / `out_dir` refuse UNC, device and NT-namespace network paths** before touching the filesystem (#2118).
- **Flow's agent-centric composer and home walkthrough** are handled in project creation, rename, direct generation, `video edit --count` and `video r2v` with several local references (#2145, #2124, #2109); no account available here is served those layouts, so this is not reproduced live (see the ledger).
- **A retried `gflow character create` keeps its resumed slots** (#2111), and **sign-in names the AppArmor sandbox restriction** when Chromium cannot start (#2114).

Full ledger: [LIVE_VERIFICATION_v0.120.0](LIVE_VERIFICATION_v0.120.0.md).

</details>

<details><summary>v0.119.0 — browser selection, full-size direct image, first-run notice</summary>

**v0.119.0 — beta.** `CHROME_BINARY` selects the browser for sign-in and generation, a direct text-to-image saves the full-size image, and new projects get past Flow's first-run notice on flow.google.com.

**Added.**
- **`CHROME_BINARY` selects the browser for sign-in and for generation** (#2033), so Chromium, Helium, Brave and Vivaldi users can name the browser they have; a value that is not a file is exit 11.

**Changed.**
- **The `playwright` pin moves to 1.66** (#2087), and opening the database on Windows no longer starts `icacls` for files gflow created owner-only (#2011).

**Fixed.**
- **A direct `gflow image t2i` saves the full-size image instead of a 512 px preview (#2086).**
- **New projects on flow.google.com get past Flow's first-run notice (#2030, #2110).** Both
  migrated project creation and the browser transport's gallery click path use the same
  bounded, structural dismissal before selecting or clicking a New project control.
- **`gflow data usage` counts generated character images (#2043).**
- **The worker application's startup recovery (`gflow_cli.ui.app`) no longer settles a job another process is running (#2050)**; post-create character refusals report `charged: "maybe"` (#2042); two more browser-engine timeouts are typed (#2014); the headed window stays hidden on macOS.

Full ledger: [LIVE_VERIFICATION_v0.119.0](LIVE_VERIFICATION_v0.119.0.md).

</details>

<details><summary>v0.118.1 — project creation on the redesigned home</summary>

**v0.118.1 — beta.** Creating a project works again on flow.google.com's redesigned home, which had stopped `gflow project create` and every generation without `--project` on accounts whose home opens on its quick-flows tab.

**Added.**
- **The website has a cookbook catalog**, with one page per recipe (#2089).

**Fixed.**
- **`gflow project create`, and every generation without `--project`, work on flow.google.com's redesigned home (#2092).** The home opens on the tab Flow last showed and renders the project grid, with the New project button, for the projects tab only; gflow selects the projects tab when the button is not showing. `gflow auth status` accepts the tab as the signed-in workspace too, and still clicks nothing.
- **Documentation flowcharts have larger text (#2083).**
- **A CRLF checkout serves the documentation with LF line endings (#1983, #2017)**, so `gflow docs` and the MCP documentation resources count the bytes the committed file has.

Full ledger: [LIVE_VERIFICATION_v0.118.1](LIVE_VERIFICATION_v0.118.1.md).

</details>

<details><summary>v0.118.0 — Gemini API images, multi-clip video edit, per-pool image usage</summary>

**v0.118.0 — beta.** Images can also be generated through Google's Gemini API with the user's own key, `video edit` produces several clips, the catalog counts images per Flow daily-limit pool, and refusals name what happened.

**Added.**
- **Gemini API image provider** (`--provider gemini`, MCP `provider="gemini"`), billed by Google to `GFLOW_CLI_GEMINI_MEDIA_API_KEY`; no Flow profile or browser. The default stays Flow.
- **`gflow data usage` / `gflow_image_usage`** counts images per Flow daily-limit pool (#2000).
- **`gflow video edit --count` / `gflow_edit_video(count=1..4)`** (#1948).
- **`gflow auth open`** opens an existing profile's browser for one-time steps (#1788).
- **Nine more image aspect ratios** (#1967), four `creative-director` image styles, and a warning when the image model in use is being retired (#2048).

**Changed.**
- **The website has a new design**, and the project is named `gflow (gflow-cli)`.
- **`movie run` reports `charged: "maybe"`** when another scene of the run may have billed (#1968).

**Fixed.**
- **`video edit` of an existing clip works again on flow.google.com (#1996)** and follows its clips when the submit reply cannot be read (#2041).
- **Flow's per-model daily quota is its own error, `model-quota-reached` (#1999);** a model the account may not use is a typed refusal (#2055).
- **Video `--out-file` relocation keeps staged clips when a copy fails, and queued video checks `out_file` on every path (#2036).**
- **Untyped errors raised before a submit report `charged: "no"` (#1968).**

Full ledger: [LIVE_VERIFICATION_v0.118.0](LIVE_VERIFICATION_v0.118.0.md).

</details>

<details><summary>v0.117.0 — newer image wire, image layers and SVG, timeout recovery</summary>

**v0.117.0 — beta.** Image generation accepts Flow's newer image wire, Nano Banana 3 can split an image into layers and generate layered SVG, and several flow.google.com failures recover instead of timing out.

**Added.**
- **`gflow image layers` / `gflow_decompose_image_layers` and `gflow image svg` / `gflow_generate_svg_layers`** (Nano Banana 3, `b7qELb` / `NY6MHc`) on flow.google.com; they need a paid Google AI plan, spend 0 Veo credits, and exit 11 with nothing charged when Flow refuses the model.

**Changed.**
- **A command that creates its own project no longer reads it back before submitting (#1931).**

**Fixed.**
- **`image t2i` / `image i2i` accept Flow's `Z9cAtf` submit and `iFxMud` result wire beside `ogiZ0b` (#1954, #1955, #1957).** Offline-tested from the reported traffic; not live-verified, because no account available to the maintainers is served that wire. The `ogiZ0b` path was verified live.
- **A prompt that a late Flow dialog swallowed is typed again (#1939)**, or the command stops with exit 23 before submitting.
- **Character slot images download from the project's `Zzl0ze` media URL when the labs media route refuses (#1940).**
- **Video upscale:** a refusal before rendering reports `charged: no`; a throttle is a rate limit (exit 4); a transient 1080p/720p failure is `next_action: retry`.

Full ledger: [LIVE_VERIFICATION_v0.117.0](LIVE_VERIFICATION_v0.117.0.md).

</details>

<details><summary>v0.116.0 — Nano Banana 3, direct references and upscales, upload terms</summary>

**v0.116.0 — beta.** Nano Banana 3 joins the image models, more image references and both upscales go over direct HTTP, and the account owner can record Flow's video upload terms once per profile.

**Added.**
- **Nano Banana 3 (`nano3`, #1922)** for text-to-image and image-to-image, with its catalog family mapped for retirement dates.
- **More image references by id over direct HTTP (#933, #1906, #1922).** An image UUID from the same or another project can go direct with the default `nano2` at one of the five classic measured aspects (one reference, or 2 to 4 captioned ones at 9:16, count 1), and with `nano2-lite`, `nano-pro` or `nano3` at 9:16, count 1; dropdown aspects require the UI and UUIDs that cannot use it exit 36; an unknown id exits 32.
- **`gflow auth accept-upload-terms` (#1496)** records Flow's one-time video upload terms in a profile, from a terminal only; an upload stopped by that confirmation exits 46.
- **`gflow voice tts` and `gflow_voice_tts`** synthesise speech with no Flow credits; `gflow audio narrate` is deprecated.
- **`character create --face-prompt` on flow.google.com**, with `--format-prompt` and `--locale` (#1587, #1908).
- **`data sync --names` backfills captions and presence on flow.google.com.**
- **`gflow audio generate PLAN` and `gflow_generate_audio` (#1797)** generate sound effects from a TOML plan through ElevenLabs (`ELEVENLABS_API_KEY`), capped by `--max-credits`; they spend ElevenLabs credits, not Flow's.
- **The weekly telemetry upload carries four coarse buckets** (`gen_bucket`, `active_days`, `surface`, `media_mix`); no prompt, id or exact count (#1860).

**Changed.**
- **`gflow image upscale` and `gflow video upscale` go over direct HTTP** for the measured shapes; token-free video reads run with no browser while the direct read is on, and a twice-refused default video upscale continues in the download menu (#1911).
- **The short video aliases `omni` and `flash` select Omni 1.2 Flash.**
- **`data sync --names --json` on flow.google.com reports `mode: "titles_and_media"`.**

**Fixed.**
- **Every command that takes `--tool` refuses an unknown tool, option or style while it parses (#1846),** exit 2, before a browser starts.
- **A project rename no longer waits 120 s when Flow drops the typed title**, a blank body prompt no longer spends image quota, and Flow's changelog dialog and bonus-credit promo no longer block clicks.
- **`gflow voice tts` retries an Edge stream that drops mid-way** (edge-tts 7.4), and the pinned Playwright reinstall command names 1.65.3 (#1871).

Full ledger: [LIVE_VERIFICATION_v0.116.0](LIVE_VERIFICATION_v0.116.0.md).
</details>

<details><summary>v0.115.0 — name rule, unkept titles reported, direct project create</summary>

**v0.115.0 — beta.** Names are checked before anything reaches Flow, every command that creates or renames a project reports a title Flow did not keep, and a standalone project create can skip the browser.

**Added.**
- **Direct project creation, off by default (#1798).** With `GFLOW_CLI_WIRE_WRITES=1` and the default `direct_http` transport, unless `GFLOW_CLI_FLOW_HOST=labs.google`, `gflow project create` sends Flow's own create RPC with no browser. A stop before the send or a definite refusal (an HTTP 4xx other than 429, RPC codes all 3, 7 or 16) falls back to the browser; a throttle (HTTP 429, RPC code 8) is reported with no fallback; a reply lost after the send exits 7 with `next_action: reconcile` and is never retried through the browser. `--json` names the `route`.
- **Name rule (#1808).** Project titles and character names are validated on every CLI and MCP surface that creates or renames one, before anything reaches Flow (lookups refuse only an empty name); a refused name exits 2 and spends nothing.
- **`gflow data sync --names` on flow.google.com (#1799)** reads titles from Flow's paged project list with no browser.
- **OpenAI-compatible `GET /v1/models` and `POST /v1/images/edits` on `gflow serve` (#1830).** Clients that list models see the four Flow image models; `client.images.edit` runs image-to-image with the uploaded files as references (a `mask` is refused, since Flow has no inpainting).
- **`gflow feedback [INCIDENT_ID]` and `gflow_feedback` (#1803)** draft a GitHub issue from the newest local incident bundle and send nothing.
- **A daily `flow-changelog` job (#1800)** opens one issue per new entry on flow.google.com/changelogs.

**Changed.**
- **`gflow data sync --names` on flow.google.com (#1799)** no longer exits 7: it syncs titles and exits 0, or 1, 3, 4, 6, 7, 8 or 11 with `charged: no`, and its `--json` summary is `mode: "titles"`. A script that branches on exit 7 or on the labs fields for that host needs updating.
- **A usage error found while a generation runs (#1754)**, such as an unknown `--tool`, exits 2 with the usage message instead of 1. Over MCP, `gflow_generate_image` still reports an unknown tool as unexpected with `charged: maybe` (#1831).

**Fixed.**
- **A title Flow did not keep is reported (#1804, #1784)** on every command that creates or renames a project, and a verified new project is kept when its rename reply is lost.
- **`video extend` saves the extension when Flow lists its version late (#1769);** the storyboard tool sends the requested panel count (#1754).

Full ledger: [LIVE_VERIFICATION_v0.115.0](LIVE_VERIFICATION_v0.115.0.md).

</details>

<details><summary>v0.114.0 — image model picker on every pane variant, accepted videos reconciled, credit price drift</summary>

**v0.114.0 — beta.** Image runs reach the model picker on every settings-pane variant, an accepted video is never reported as safe to retry, and the doctor watches credit prices.

**Added.**
- **Credit price changes in `gflow doctor` (#1555).** `models.catalog_drift` reports a changed or unreadable credit cost per tier from Flow's own catalog, with no extra call.

**Fixed.**
- **Image model picker on the dropdown aspect variant (#1772, #1773).** The picker excludes the aspect dropdown; a menu that does not open exits 23 with the picker's label.
- **An accepted video is reconciled, not retried (#1761).** An unexpected error after Flow accepted a video names the media id with `charged: maybe` and `next_action: reconcile`; a page closed after the submit click is no longer a retryable closed browser.
- **Retirement dates (#1775, #1767).** The static date is 2026-12-07, as Flow's catalog reports; the composer's model refusal names the running profile's date.

Full ledger: [LIVE_VERIFICATION_v0.114.0](LIVE_VERIFICATION_v0.114.0.md).

</details>

<details><summary>v0.113.0 — gflow config, data media --check, the right clip on every failure path</summary>

**Added.**
- **`gflow config` (#1735).** `list | get | set | unset | path` read and change the `.env` files gflow loads, validate as start-up does, mask secrets and name where each value comes from; `gflow doctor` reports unknown `GFLOW_*` keys.
- **`gflow data media MEDIA_ID --check` and `gflow_check_media` (#897).** Flow's own generation state and the local copy state, with no download and no credits.
- **Model retirement dates from Flow's catalog (#1375)** in `gflow models` and `gflow_list_models`; `gflow download` and `gflow generations` aliases (#1746); `gflow capabilities --profile` with `host_observed`.

**Changed.**
- **Prompt tools (#1720, #1721, #1757).** `creative-director` and `storyboard` require camera position and movement per shot; a tool failure is reported instead of returning the input with exit 0; rewritten prompts keep their line breaks.

**Fixed.**
- **An extended clip downloads its current version (#1352),** never the first `as29s` record.
- **A direct video that fails after Flow accepted it names the clip (#1701);** a missing image `@mention` on the direct route ends in reference-not-found, exit 32 (#1682).
- **A browser close before Create or during `project rename` is safe to retry (#1706);** `click>=8.2.0` is declared (#1680).

Full ledger: [LIVE_VERIFICATION_v0.113.0](LIVE_VERIFICATION_v0.113.0.md).

</details>

<details><summary>v0.112.0 — movie runs over MCP, no double-billed scenes on resume</summary>

**v0.112.0 — beta.** A movie manifest runs over MCP, and a resumed movie run never bills an unchanged scene twice.

**Added.**
- **`gflow_movie_run` (#1459).** The MCP twin of `gflow movie run`: a manifest by path or inline text with a `run_id`, a required credit cap, every path confined to the output directory, per-scene status in the reply, and resume by the same manifest or `run_id`.
- **Documentation sections over MCP (#1685).** `gflow://docs/{topic}/{section}` serves one `##` section; truncation footers link to them.

**Changed.**
- **`movie run` exits 80 on a partial run (#1717).** Some scenes on disk and others not is a partial result, as for images.
- **A movie scene is recorded the moment it is sent and when Flow accepts it (#1459).** A resumed run fetches an accepted scene by media id and never re-sends a scene Flow may have taken; an unreadable state file stops the run (exit 11).
- **`gflow_cli.errors` is split by responsibility (#1715);** every import keeps working.

**Fixed.**
- **A billed movie scene whose clip never reached disk is downloaded on the next run (#1717),** with no new submission.
- **`GFLOW_MCP_NO_SPEND` in a `.env` file enables no-spend mode (#1700);** no-spend mode refuses 4K image upscales before a browser starts (#1688).
- **Chrome's translate offer stays closed in generation profiles (#1695),** remediation text for exits 14, 18 and 39 matches where they are raised (#1702), accepted video ids survive an unexpected collection error (#1698), and error pointers name the page that explains them (#1686).

Full ledger: [LIVE_VERIFICATION_v0.112.0](LIVE_VERIFICATION_v0.112.0.md).

</details>

<details><summary>v0.111.0 — agent guidance, @Name on flow.google.com, accepted-submit failures name the clip</summary>

**v0.111.0 — beta.** Agents get a session overview and a documentation pointer on every error, `@Name` characters resolve on flow.google.com, and a failure after an accepted submit names the clip.

**Added.**
- **Agent guidance (#1604).** `docs/OVERVIEW.md` is sent as the MCP server instructions, `gflow://docs`, `gflow://docs/{topic}` and `gflow://docs/{topic}/{section}` (#1685) serve the published guidance, and every RFC 9457 error carries `docs`: `gflow docs <topic>` on the CLI, `gflow://docs/<topic>` on MCP.
- **`gflow image upload` on flow.google.com (#1200).**
- **`video r2v` with only a saved character (#1213).**

**Changed.**
- **`@Name` reads the active character catalog on flow.google.com (#1661).** An unknown name is a typed reference-not-found (exit 32); redacted history keeps entity ids and drops names.

**Fixed.**
- **A failure after an accepted submit names the clip and is not retryable (#1658).**
- **An upload stopped by Flow's rights dialog fails at once (#1540);** a video clip in an r2v reference points to `gflow video edit`.
- **TEXT-format exception logging no longer crashes (#1675)**, plus `character rm` to Trash (#1445) and its handling of Flow replies about other characters (#1663), queue recovery for a job another process is running (#1687), the held-profile auth status (#1640), the late promo dialog (#1641) and the drift probe's model picker (#1643).

Full ledger: [LIVE_VERIFICATION_v0.111.0](LIVE_VERIFICATION_v0.111.0.md).

</details>

<details><summary>v0.110.0 — zero balance, requested-only local references, model picker drift check</summary>

**v0.110.0 — beta.** A zero Veo balance reads as zero, a local reference is committed only when the picker offers that upload, and the nightly drift check watches the video model picker.

**Added.**
- **The nightly selector-drift check watches the video model picker (#622).** It opens the picker once, grades each model entry against the driver's own matchers, and clicks no model; models past their retirement date are optional.

**Changed.**
- **The README tool-count test checks every count (#1627).**

**Fixed.**
- **A zero balance reads as 0 credits (#1632).** `gflow credits` and `gflow_get_credits` report `credits: 0` instead of exit 7; with the direct balance read on, a planned direct video submit at a zero balance is refused with exit 37 before sending (#1639 tracks `[Lower Priority]` models).
- **A local `--ref` is committed only when the picker offers that upload (#1626, Refs #1581)**, for extend, reference-to-video and the image-to-image fallback.
- **Two success-path events log at info, not warning,** on an account Flow serves on flow.google.com (#1400).
- **The flow.google.com image e2e tests assert the route each run took (#1624).**

**Documentation.**
- **Film image recipe (#1533)** and the Chinese README links (#1511).

Full ledger: [LIVE_VERIFICATION_v0.110.0](LIVE_VERIFICATION_v0.110.0.md).

</details>

<details><summary>v0.109.0 — more surfaces headless, truthful partial and refused outcomes</summary>

**v0.109.0 — beta.** More surfaces headless by default, and truthful outcomes on partial and refused work.

**Added.**
- **Partial image results (#1477).** A multi-image run that saved some images exits 80 (CLI) or completes (MCP) with the saved files, `partial`, `requested`, `returned` and `missing_media_ids`; `next_action: reconcile`.
- **Saved-image checks (#1534).** Every saved image is checked against its request (`aspect_mismatch`, `echoed_reference`, `tiny_file`) and reported as a warning; nothing is deleted.
- **`gflow doctor --composer` and MCP `gflow_doctor_composer` (#1386)**, a read-only report of the composer Flow serves a profile.
- **The AI-attribution check covers direct pushes and commit messages (#1526).**
- **`video i2v` binds in-project image UUIDs as Start and End frames on flow.google.com (#1542).**

**Changed.**
- **`video upscale` without `--scale` exports the best free scale Flow lists (#1344)**: 1080p, else 720p, else the 270p GIF; never 4K by default.
- **More UI surfaces headless under `auto` (#1554)**: plain `movie run`, reference-to-video from one local image, capped text-to-video at a measured key, `video extend`, `image i2i` with one local `--ref`, the 720p and 270p video exports, and `media trash` / `restore`.
- **Playwright 1.65 (#1337)**; gflow now disables Chrome Translate itself.

**Fixed.**
- The start+end guard no longer reads a model key out of the prompt (#1596), and accepts Veo 3.1's `fl` start+end keys (#1583).
- Stray-request verdicts and the run's own outcome are combined truthfully on the migrated submit (#1529).
- Windows SQLite `-wal` / `-shm` sidecars are owner-only from creation (#1559).
- `--json` prints a JSON error for failures before the command runs (#1589).

Full ledger: [LIVE_VERIFICATION_v0.109.0](LIVE_VERIFICATION_v0.109.0.md).

</details>

<details><summary>v0.108.0 — headless reCAPTCHA mint and direct HTTP by default</summary>

**v0.108.0 — beta.** Headless by default: for the request shapes measured against Flow, Chrome runs headless and only mints the reCAPTCHA token, and the request goes over direct HTTP. Every other surface keeps Flow's UI, headed.

**Added.**
- **Headless reCAPTCHA mint and direct HTTP as the default transport (#1371, #1545, #1546, #1547).** Text-to-image and image-to-image at the measured shapes, text-to-video at a measured key (a bare `video t2v` reads the account's selected model), image-to-video from a local start frame, and 1080p video upscale of a catalogued clip go direct. A refused submit is retried once from a new headless browser; nothing ambiguous after a send is ever resent; a zero balance is refused with exit 37 before any browser starts.
- **`GFLOW_CLI_BROWSER_VISIBILITY` and `--browser-visibility` (`auto`, `headless`, `headed`)**, mirrored on the MCP generation tools as `browser_visibility`. `GFLOW_CLI_HEADLESS` remains a deprecated alias flagged by `gflow doctor`; `GFLOW_CLI_TRANSPORT=ui_automation` is the kill switch.
- **`route`, `visibility` and `retried`** in logs, `--json`, the catalog and MCP results.
- **`docs/BROWSER_MODES.md`**: which command runs headless, headed or with no browser, and why.
- **Nano Banana 2 Lite and Nano Banana Pro on the direct image path (#1549)** at the measured shape, and **a model-catalog drift check in `gflow doctor` (#1550)**.

**Fixed.**
- The bonus-credit promotion dialog no longer blocks project creation (#1557).

Not measured: macOS, Linux and accounts served labs.google. Each UI surface was measured headless in #1554; the evidence for those that stay headed is in BROWSER_MODES, and the agent-only composer is unmeasured (#799).

Full ledger: [LIVE_VERIFICATION_v0.108.0](LIVE_VERIFICATION_v0.108.0.md).

</details>

<details><summary>v0.107.0 — OpenAI-compatible image route, video edit, local-source extend</summary>

**v0.107.0 — beta.** An OpenAI-compatible image endpoint on `gflow serve`, video-to-video edit and a richer `video extend` on flow.google.com, caption styling, multi-image direct generation with a reference, and honest reporting of short image replies.

**Added.**
- **OpenAI-compatible `POST /v1/images/generations` on `gflow serve` (#1365).** Clients built on the OpenAI SDK generate Google Flow images by pointing their base URL at the server. Flow image models only, `b64_json` responses, OpenAI-shaped errors translated from gflow's problem details, cross-site requests refused, and no SDK retry that could bill twice. Contributed by @ken2190 (#1466).
- **`gflow video edit` and `gflow_edit_video` (#1467).** Edit a clip with a prompt and reference images, from a local file or an existing clip; reference images on an existing clip are refused for now (#1507). Contributed by @LeonJoeeee.
- **`gflow video extend` from a local file, with `--duration`, `--ref` and a quote-checked `--max-credits`, and an MCP twin (#1468).** Contributed by @LeonJoeeee.
- **Image thinking level and a 4K video upscale scale (#1460).** `--thinking-level` on `image t2i`/`i2i`/`generate` and MCP `thinking_level`; `video upscale --scale 4k` where Flow offers it for the item. Contributed by @LeonJoeeee.
- **Caption placement and styling (#1432, #1488).** Position, margin, font size and box opacity on `gflow video captions` and its MCP twin. Contributed by @deepslit (#1475, #1494).

**Changed.**
- **MCP `isError` follows one failure set shared with telemetry (#1453, #1464).** Contributed by @rayw-lab (#1479).
- **`direct_http` serves counts 2–4 with one reference or character (#1455).** Contributed by @deepslit (#1482).

**Fixed.**
- **Short image replies are reported (#1489).** "N of M images returned" on the CLI, in JSON and MCP replies, and in batch rows, instead of a silent exit 0.
- **`gflow.db` is created owner-only (#1437)**, with the contributor's commit from @draarivpatel-ui (#1470, #1493); `DataStore.open` closes its connection when setup fails (#1495).
- **`media trash`/`restore` on images by the id gflow reports (#1451)**; `doctor` reports `info` before a database exists; MCP `count > 1` returns every image file (#1469, @deepslit, #1474).
- **A folder or unresolvable `--ref`/frame path exits 2 (#1480)**, contributed by @rayw-lab; `clip_qa.py` scratch files and truncated clips (#1501, #1502); the uncalled `_check_logged_in` removed (#1289, contributed investigation by @deepslit, #1481).

Full ledger: [LIVE_VERIFICATION_v0.107.0](LIVE_VERIFICATION_v0.107.0.md).

</details>

<details><summary>v0.106.0 — direct HTTP image transport, caption layout, typed batch errors</summary>

**v0.106.0 — beta.** An experimental direct HTTP image transport, image transports in the weekly usage report, caption layout fixes, and typed errors for `image batch` and a new-project click timeout on flow.google.com.

**Added.**
- **Experimental `direct_http` image transport (#1442).** With `GFLOW_CLI_TRANSPORT=direct_http`, an eligible image request on flow.google.com is one direct `ogiZ0b` request; the browser only mints the reCAPTCHA token and holds the session. Any other request runs on the UI transport before anything is sent. See [DIRECT_TRANSPORT](DIRECT_TRANSPORT.md).
- **Image transports in the usage report (#1442).** The weekly report counts runs by the image transport that made their images (`direct`, `ui`, `other`); the privacy notice moves to version 4.

**Fixed.**
- **Captions (#1431, #1446).** The caption box is centred on the text ink, and text without spaces (CJK, long URLs) wraps between characters. Contributed by @rayw-lab (#1444, #1447).
- **`image batch` failures (#1452).** A flow.google.com account gets exit 36 with its hint instead of a traceback; a fail-fast stop lists the images already saved. Contributed by @rayw-lab (#1454).
- **New-project click timeout (#1434).** A create button that will not take the click is exit 23 with `charged: no` when no create request left the page.

**Documentation and tests.** `docs/ERRORS.md` lists the confirmation-required envelope (#1407, @aryankalantri, #1441); the `--showlocals` redaction test ignores memory addresses (#1429, @aryankalantri, #1440).

Full ledger: [LIVE_VERIFICATION_v0.106.0](LIVE_VERIFICATION_v0.106.0.md).

</details>

<details><summary>v0.105.1 — extend catalog rows, Flow's failure text, charge guidance</summary>

**v0.105.1 — beta.** A patch release: complete catalog rows after `video extend` on flow.google.com, Flow's own error text on a failed generation, the free recovery for a billed clip whose download fails, and charge guidance for extend and image-batch failures.

**Fixed.**
- **`video extend` catalog rows on flow.google.com (#1299).** An extend that returns a new media id completes its `pending` row with the final status, aspect ratio and model key and records the downloaded file; an in-place extend marks the earlier local copies as superseded (catalog migration 0011, `local_files.superseded_at`), so the readers return only the latest file.
- **Flow's error on a failed generation (#1111).** A video generation or extend that Flow fails names Flow's error code and text instead of a bare status, in the CLI, `--json` and the MCP task error. Contributed by @aryankalantri (#1423).
- **Free recovery for a billed clip (#1159).** A finished clip whose signed URL serves no MP4, or points outside the allowed Google hosts, names `gflow data download <media_id>` and reports `charged: yes`. Contributed by @aryankalantri (#1424).
- **Charge guidance (#1416).** Extend input failures report no charge and ask for corrected input, malformed or failed extend replies keep reconciliation guidance, and image batch integrity errors point at the download instead of a re-run.

**Documentation and tests.** `lhm.plugin.json` lists all 27 registered MCP tools (#1407, @aryankalantri, #1418); two e2e expectations follow what Flow returns (#1383, #1408, @aryankalantri, #1414 and #1417).

Full ledger: [LIVE_VERIFICATION_v0.105.1](LIVE_VERIFICATION_v0.105.1.md).

</details>

<details><summary>v0.105.0 — characters from local images, no-replace publishing</summary>

**v0.105.0 — beta.** Characters built from local images on flow.google.com, no-replace output publishing, and accurate charge reporting for pre-submit drift and multi-step video failures.

**Added.**
- **`gflow character create --image FILE [--body-image FILE]` (#639, PR #1405).** Builds a character from local portrait and body images through Flow's character editor on flow.google.com, with name, personality and voice; nothing is generated, so it spends no credits and no image quota. MCP twin `gflow_character_create`, available under `GFLOW_MCP_NO_SPEND`. Contributed by @ziyedbe (#987).

**Fixed.**
- **Output publishing never replaces an existing file (#1406).** On filesystems without hard links, `gflow video assemble` and `gflow audio narrate` publish through platform no-replace renames, and an empty file left by an interrupted run is cleared once older than 60 s.
- **Charge reporting (#1336).** Selector drift before the submit on labs.google reports `charged: no`; multi-step video failures report prior billed work and disable retries; image work stays uncharged.
- **Secrets in pytest reports (#1382).** Allowlisted secret environment values are masked in test failure, skip and collection reports.

Full ledger: [LIVE_VERIFICATION_v0.105.0](LIVE_VERIFICATION_v0.105.0.md).

</details>

<details><summary>v0.104.0 — local post-production, media trash, credit caps</summary>

**v0.104.0 — beta.** Local post-production commands, Flow media trash and restore, and hard video credit caps.

**Added.**
- **`gflow media trash` / `gflow media restore` (#1363).** Moves generated items to Flow's Trash and back over batchexecute `pGCYOe`, at 0 credits, with MCP twins.
- **`gflow audio narrate` (#1357).** Local narration audio through the keyless Edge provider (`tts` extra) or Gemini TTS; no Flow credits.
- **`gflow video assemble` (#1359).** Joins clips with a music bed and a voiceover, with ducking, on PyAV from the `chain` extra; no Flow contact, no credits.
- **`gflow video transcribe` / `gflow video captions` (#1358).** `.srt` export through a configured OpenAI-compatible transcription endpoint, and burned-in captions on a local MP4.
- **`--max-credits` / `GFLOW_CLI_MAX_CREDITS` (#1355).** Billed video commands read Flow's pre-submit quote and refuse an unreadable or over-limit quote with exit 45.

**Fixed.**
- **The agent-only composer on Flow's 2026-11-20 build (#1387).** The driver handles the two-level Agent-settings pane, waits for every queued save, and opens a closed agent panel before submitting; the verdict stays fail-closed.
- **macOS: no Keychain prompt on every command (#1396), and local cookie-read failures are named instead of reported as network problems (#1400).**

Full ledger: [LIVE_VERIFICATION_v0.104.0](LIVE_VERIFICATION_v0.104.0.md).

</details>

<details><summary>v0.103.1 — agent panel and Agent switch recovery</summary>

**v0.103.1 — beta.** A patch release for Google Flow's 2026-11-20 build on flow.google.com (#1384, #1374).

**Fixed.**
- **Agent mode and the agent panel no longer break runs.** Flow's new build replaced the Agent chip with a switch, and the docked agent panel hides it. A project left that way failed every generation with exit 23, or (on the older build) was read as the agent-only composer, refusing i2v, r2v and i2i with exit 36. gflow now closes the panel, switches agent mode off and continues on the classic composer, through the CLI and MCP alike. Flow keeps that change across reloads, and the run logs `migrated.agent_mode_exited` as a warning. If the panel's close button is ambiguous, nothing is clicked and the run stops before submit, charged nothing.
- **#1369 is closed as stale**: on the new build the agent-only driver stops before sending anything; the check moves to #1387.

Full ledger: [LIVE_VERIFICATION_v0.103.1](LIVE_VERIFICATION_v0.103.1.md).

</details>

<details><summary>v0.103.0 — model retirement, first beta</summary>

**v0.103.0 — beta.** The first beta release. gflow says which video models Google Flow is retiring: Flow retires Omni 1.1 Flash (`omni-flash`), Veo 3.1 Fast (`veo-fast`) and Veo 3.1 Quality (`veo-quality`) on 2026-12-05 (#1375).

**Added.**
- **Model retirement (#1375).** `gflow models` shows a `retires on` column, and `--json` / `gflow_list_models` carry `retires_on` on every video model. A run on a leaving model logs `model.retiring` on stderr; over MCP the reply carries a `warnings` entry. Nothing is refused on the date: once Flow's menu stops offering a model, the run stops before submit, and on flow.google.com's composer the exit-11 message names the date and the offered models.

**Changed.**
- The `gflow movie template` scenes, CLI help examples and the docs and skills use `omni-1.2` and `veo-lite` instead of the leaving models.
- The PyPI classifier moves to `Development Status :: 4 - Beta`, and the README leads with what gflow-cli does.

Full ledger: [LIVE_VERIFICATION_v0.103.0](LIVE_VERIFICATION_v0.103.0.md).

</details>

<details><summary>v0.102.1 — agent-only video naming</summary>

**v0.102.1 — alpha.** Patch release: `gflow video t2v` on the agent-only composer saves a clip whose page shows no media id, instead of timing out after Flow has billed and finished it (#1354).

**Fixed.**
- **Agent-only video naming (#1354).** When the finished tile, its player and the chat option are all opaque `/asb/` URLs, gflow reads the project listing and takes the record whose poster carries the tile's token, finished, not on the page before the submit and created after it. A run that still cannot name its clip says where it stopped in its exit 9. CLI and MCP (`gflow_generate_video`, `mode="t2v"`) share the fix.

Full ledger: [LIVE_VERIFICATION_v0.102.1](LIVE_VERIFICATION_v0.102.1.md).

</details>

<details><summary>v0.102.0 — reliability release</summary>

**v0.102.0 — alpha.** A reliability release: failures that happen before anything reaches Flow now say so, extend works on clips that were already extended, and several raw timeouts become typed exit codes.

**Fixed.**
- **Billing truth (#1320, #1347).** A failure before a flow.google.com submit reports `charged: no`; a queued job that fails unexpectedly after its submit is stored as `indeterminate` and points at reconcile.
- **Extend (#1346, #1334).** `gflow video extend` continues the newest version of an already-extended clip, and a disabled Extend item is exit 35 rather than a 30 s timeout.
- **Typed refusals (#1333, #1338).** A missing `@character` is exit 32 naming `gflow character list`; an upscale scale Flow does not list is exit 22 naming the scales it does list.
- **`gflow update` keeps installed extras (#1322).**

**Added.**
- The weekly usage report counts the browser engine and the Flow host served (#1326); queued-job failures name their exception class (#1343); a weekly `driver-watch` job opens one issue per browser-driver release.

Full ledger: [LIVE_VERIFICATION_v0.102.0](LIVE_VERIFICATION_v0.102.0.md).

</details>

<details><summary>v0.101.2 — patchright close hang</summary>

**v0.101.2 — alpha.** Patch release restoring the prompt Chrome close under `GFLOW_CLI_BROWSER_ENGINE=patchright` (#1324), a regression in v0.101.1.

**Fixed.**
- **patchright close hang (#1324).** patchright 1.64.4 ends its disabled-feature list with an exclusion filter, so gflow's parse stopped matching and the `CloudSyncedFolderChecker` switch (#1140) was left out: every patchright run waited out the 30 s close timeout, then force-closed the profile. The parse now reads that filter and keeps `MediaRouter` enabled as patchright intends.
- **Launch-site engine.** Sign-in, renewal, verification, cookie export and the experimental transports always launch Playwright, and now read Playwright's own feature list rather than the configured engine's.
- **Install hints** name the `patchright` extra, so they follow the pin. The `engine-contract` CI job also pins the patchright bundle parse.

Full ledger: [LIVE_VERIFICATION_v0.101.2](LIVE_VERIFICATION_v0.101.2.md).

</details>

<details><summary>v0.101.1 — patchright `.last` locators</summary>

**v0.101.1 — alpha.** Patch release fixing exit 23 "0 option groups rendered" on every flow.google.com generation under `GFLOW_CLI_BROWSER_ENGINE=patchright` (#1319).

**Fixed.**
- **patchright `.last` locators (#1319).** The `patchright` extra moves from `1.61.2` to an exact `1.64.4`. In 1.61.2, `locator.last` and `locator.nth(-1)` counted `0` for a single match, so the migrated composer's settings pane and library picker resolved to nothing. A real-engine regression test and a dedicated `engine-contract` CI job now cover both browser engines. The default `playwright` engine was not affected.
- **Upgrade note.** An upgrade must re-install the extra (`pip install -U 'gflow-cli[patchright]'`); `gflow update` alone leaves patchright at its installed version.

Full ledger: [LIVE_VERIFICATION_v0.101.1](LIVE_VERIFICATION_v0.101.1.md).

</details>

<details><summary>v0.101.0 — universal output format selector</summary>

**v0.101.0 — alpha.** Breaking output flag migration aligning `-o/--output` with standard CLI format selectors (`kubectl`, `gh`, `az`, `gcloud`) and strictly enforcing `--out-file PATH` for media/export file destinations across all commands (#1158).

**Breaking Changes.**
- **Universal `-o/--output [json|table|id]` (#1158).** `-o/--output` now exclusively selects the output format (`json`, `table`, or `id`). `--json` is retained as an alias for `-o json`. Under `-o id`, commands emit newline-separated bare identifiers on stdout with error messages routed to stderr.
- **Strict `--out-file PATH` enforcement (#1158).** Explicit file output paths must be passed via `--out-file PATH`. Passing a file path to `-o/--output` exits with code 2 and loud remediation (`use --out-file <path>`). `video upscale` enforces `--out DIR` (rejecting `-o` with remediation `use --out <dir>`).
- **MCP Surface Clean-up.** Removed deprecated `output` argument from `gflow_generate_image` and `gflow_generate_video` (`out_file` is the sole destination parameter).

Full ledger: [LIVE_VERIFICATION_v0.101.0](LIVE_VERIFICATION_v0.101.0.md).

</details>

<details><summary>v0.100.1 — locale-invariant count selector</summary>

**v0.100.1 — alpha.** Patch release fixing `UiSelectorDriftError` (exit 23) in the migrated host settings pane on non-English accounts (e.g. German `hl=de`).

**Fixed.**
- **Locale-invariant count selector for settings pane on flow.google.com ([#1312](https://github.com/ffroliva/gflow-cli/issues/1312), [#1315](https://github.com/ffroliva/gflow-cli/pull/1315)).**
  On German (`1-mal`) and other localized accounts (`1 vez`, `1 fois`, bare `1`), count toggle button matching anchors on the invariant numeric count token rather than English prefix `x1`.

Full ledger: [LIVE_VERIFICATION_v0.100.1](LIVE_VERIFICATION_v0.100.1.md).

</details>

<details><summary>v0.100.0 — one verb to generate, machine-readable command tree, local cancel</summary>

**v0.100.0 — alpha.** One verb to generate, a machine-readable command tree, a local cancel,
and a `gflow update` that no longer breaks a Windows pip install. No CLI flag or exit code changes;
a script that reads the queue table must also match the new `cancelled` / `abandoned` states.

**`image generate` / `video generate` (alias `gen`, #1193).** One verb per media type picks the
mode from its inputs (t2i/i2i, t2v/i2v/r2v); a frame plus `--ref` is refused with exit 2.
**`gflow --help --json`** prints the whole command tree (#1203). **`gflow cancel <id>`** aborts a
queued job locally and says plainly when Flow may still charge an already-submitted one (#1198).

**Fixed.**
- **`gflow update` in a Windows pip install keeps it working (#1298).** It renames the launchers
  aside before pip runs, and refuses with nothing changed while another gflow process holds
  one. `pip --user` installs upgrade with `--user`. Installs at 0.99.0 and below need one manual
  upgrade, because their own updater still has the bug: the command is in
  [USAGE § `gflow update`](USAGE.md#gflow-update).
- **`gflow character list` / `show` and their MCP twins work on flow.google.com** (#987 slice 2,
  ported from @ziyedbe).
- **`video chain`:** `--out-file` writes the clips (#1293), and `--resume-from` continues the
  chain instead of restarting it (#1300).

**Security.** Error details and saved failure records no longer leak flow.google.com
reCAPTCHA tokens, the XSRF value or private image links (#987 slice 1).

Full ledger: [LIVE_VERIFICATION_v0.100.0](LIVE_VERIFICATION_v0.100.0.md).

</details>

<details><summary>v0.99.0 — --out-file, opt-in stable exit codes</summary>

**v0.99.0 — alpha.** Output flags start moving to the convention of the major CLIs, and exit
codes get a stable core you can opt in to now. Nothing breaks in this release.

**`--out-file PATH` (#1158).** Nine commands that write a file (`data errors export`, `image t2i`,
`image i2i`, `scene create`, `video t2v`, `i2v`, `r2v`, `chain`, `extend`) take `--out-file PATH`.
`-o/--output PATH` still works and prints one deprecation line on stderr: in a later release
`-o/--output` selects the output format (`-o json|table|id`, as in kubectl, az and aws). The MCP
generate tools take `out_file`; `output` is deprecated. Under a cloud `GFLOW_CLI_STORAGE_URI`,
`video t2v`/`i2v`/`r2v --out-file` (and MCP video `out_file`) is still refused before anything is
billed, whichever spelling is used.

**Stable exit codes, opt-in (#1202).** `GFLOW_CLI_EXIT_CODES=2` (environment or `.env`) moves
rate limit, content policy, network, wire format and timeout to `40`–`44` and merges missing auth
into `3`. The default stays the legacy codes; `--json` errors carry both `exit_code` and
`exit_code_legacy`. The table is in [ERRORS.md](ERRORS.md).

**Changed.** In this release `video chain` does not write to `-o PATH` and says so on stderr instead of
staying silent; writing the file is fixed on `develop` for the next release (#1293).
Internally, `UiAutomationTransport` and `MigratedComposer` are split into single-purpose mixins
(#1249 wave 2).

Full ledger: [LIVE_VERIFICATION_v0.99.0](LIVE_VERIFICATION_v0.99.0.md).

</details>

<details><summary>v0.98.0 — errors say whether you were charged, billed requests sent once</summary>

Errors say whether Flow may have billed, billed requests are never resent, and
gflow reports what it can do and which models exist.

**Errors that say whether you were charged (#1201).** Every error envelope carries `charged`
(`yes` / `no` / `maybe`) and `next_action` (for example `retry`, `reauth`, `reconcile`), so a
script or an agent knows what happened and what to do next.

**Sent once, never resent (#1260, #1274, #1275).** A billed `video extend` or `image upscale`
request, and an image submit on the HTTP transports, are sent once. After a server error, a
timeout or a connection reset, gflow exits 6 with `charged: maybe`, `next_action: reconcile` and a
hint to check the project in Flow, instead of resending a single-use reCAPTCHA token.

**What gflow can do, and which models exist.** `gflow capabilities` and the MCP resource
`capabilities://self` (#1197) answer yes / no / partial per capability with no call to Flow;
`gflow models list` / `show` (#1196) list the image and video models with their aliases,
durations and reference caps.

**Fixed.** A renamed image heals on flow.google.com too (#546); classic-editor selectors no longer
depend on the UI language, and an ambiguous include button fails loudly instead of being clicked
(#1273). Internally, `VideoGenerationMixin` is split into single-purpose parts with no behaviour
change (#1249 wave 2).

Full ledger: [LIVE_VERIFICATION_v0.98.0](LIVE_VERIFICATION_v0.98.0.md).

</details>

<details><summary>v0.97.0 — credit balances without a browser, Chrome closes promptly</summary>

**v0.97.0 — alpha.** Credit balances without a browser, and Chrome closes promptly.

**Credits without a browser (#1229).** `gflow credits user`, `credits list` and the MCP
`gflow_get_credits` tool now ask flow.google.com for the balance directly with the profile's saved
session: two HTTP requests, no Chrome. Measured on the release tree: 2.4–2.9 s per read (p50 2.7 s),
against about 10.7 s through the browser. When the direct read cannot answer (signed out, a
network error, an unexpected reply) the browser read runs as before; when Flow throttles the
account nothing falls back. `GFLOW_CLI_WIRE_READS=0` turns it off; it is off by default on macOS
and behind any proxy. The account-risk note is in KNOWN_ISSUES.

**Wire health.** `gflow doctor` (`auth.wire_read`) and the MCP `gflow_auth_status` tool (`wire`)
report whether the direct read works, with Flow's build label.

**Fixed.** Closing Chrome no longer waits out the 30 s close timeout on Windows (#1140, #1233);
no gflow process logs an httpx request URL; `video extend` reports the model it ran with (#1180).

Full ledger: [LIVE_VERIFICATION_v0.97.0](LIVE_VERIFICATION_v0.97.0.md).

</details>

<details><summary>v0.96.1 — Omni 1.2 start+end, refused video submits not billed</summary>

**v0.96.1 — alpha.** Omni 1.2 start+end frames, and refused video submits are no longer billed.

**Fixed (#1178, by @Eighty20Digital).** `video i2v --model omni-1.2-flash --end-frame` is no longer
refused with exit 7: its submit carries a `*_i2v_fl_*` model key gflow did not know. A video submit
gflow refuses (a dropped frame, the wrong asset) is now stopped before it leaves the browser, so
Flow bills nothing; before, the check only saw requests already sent. An Omni 1.2 end frame above
10 seconds is refused before upload, because Flow drops the end frame there and bills a
start-only clip (reporter's measurement on a Google AI plan).

Full ledger: [LIVE_VERIFICATION_v0.96.1](LIVE_VERIFICATION_v0.96.1.md).

</details>

<details><summary>v0.96.0 — Omni 1.2 Flash, Omni r2v lengths, agent-only reload</summary>

**v0.96.0 — alpha.** Omni 1.2 Flash, any Omni r2v length, and a reload past the agent-only composer.

**Omni 1.2 Flash (#1168, by @vietanhjp93).** `--model omni-1.2-flash` (alias `omni-1.2`; MCP
`omni_1_2_flash`) takes every whole-second `--duration` from 3 to 15 on flow.google.com, set on the
model's slider and read back before Send. Above 10s needs a Google AI plan; where the slider stops
at 10s, a longer request is refused before submit (exit 11) with no credits spent.

**Omni r2v durations (#1167, by @vietanhjp93).** `video r2v --model omni-flash` accepts 4, 6 or 10
seconds, not only 8. Veo keeps its 8s-only rule.

**Fixed (#1142, by @L1meSn0w).** When flow.google.com serves the agent-only composer, a request only
the classic composer can take gets up to three free reloads before the same exit 36.

Full ledger: [LIVE_VERIFICATION_v0.96.0](LIVE_VERIFICATION_v0.96.0.md).

</details>

<details><summary>v0.95.0 — weekly usage reports after a one-time notice</summary>

**v0.95.0 — alpha.** Weekly usage reports, after a one-time notice, with consent required in the EU/EEA.

**What is sent (#1164).** One small report per completed week: command and MCP tool counts, exit
codes, models, installer, OS and version totals. No install ID, prompts, file names, paths or
account details. The server ([ffroliva/gflow-telemetry-endpoint](https://github.com/ffroliva/gflow-telemetry-endpoint))
adds each report to weekly totals and discards it. Full field list: [TELEMETRY.md](TELEMETRY.md).

**Control.** Uploads start only after the notice has been shown in an interactive terminal.
`gflow telemetry show` prints the exact report; `gflow telemetry off` stops counting and uploads
(`--delete` removes the local counters); `GFLOW_CLI_TELEMETRY=0` and `DO_NOT_TRACK=1` turn it off
without a command. In the EU/EEA uploads stay off until `gflow telemetry on`.

**Fixed.** The `gflow mcp setup` backup is a byte-exact copy of the original config.

Full ledger: [LIVE_VERIFICATION_v0.95.0](LIVE_VERIFICATION_v0.95.0.md).

</details>

<details><summary>v0.94.0 — local usage counters and crash fingerprints</summary>

**v0.94.0 — alpha.** Local usage counters and crash forensics.

**Local usage counters and sanitized crash fingerprinting (#1164).** Commands and MCP tool calls record
weekly usage counts and sanitized crash call-sites into `<home>/telemetry.db`. Prompts, arguments,
project IDs, media IDs, and account details are never stored.

**Inspection and diagnostics (#1164).** `gflow telemetry status` and `gflow telemetry show` inspect
local counter storage and payload reporting. `gflow data stats` (CLI) and its MCP twin `gflow_usage_stats`
summarize local usage statistics across commands and catalogued generations over the last N weeks.

**Local only in v0.94.0.** In that release telemetry stayed on the device and opened no network socket;
uploads arrived in v0.95.0. Standard kill switches `DO_NOT_TRACK=1` and `GFLOW_CLI_TELEMETRY=0` disable recording completely.

Full ledger: [LIVE_VERIFICATION_v0.94.0](LIVE_VERIFICATION_v0.94.0.md).

</details>

<details><summary>v0.93.0 — video delivery on flow.google.com, lost submit replies recovered</summary>

**v0.93.0 — alpha.** Video delivery on flow.google.com works again.

**A finished video reaches disk (#1153).** On text-to-video, Flow's status replies now carry the
clip's thumbnail link where the clip's link was, so a billed run failed with exit 6 and nothing on
disk. A run now reads the clip through its own page, with the size and `ftyp` checks that
`gflow data download` already had, and any failure there names that free recovery.

**A lost submit reply on a one-clip text-to-video run no longer ends it (#1141).** The run finds
its clip by exact prompt and model, the project listing must name exactly one once it finishes,
and anything less certain stays exit 9.

**Also:** `auth login` opens on screen on a profile that has generated, sign-in checks survive
a My Account request that cannot complete (#1144), an `@` mention that matches nothing no
longer risks a submit (#1143), and `nano21` is an image model alias (#1145).

Full ledger: [LIVE_VERIFICATION_v0.93.0](LIVE_VERIFICATION_v0.93.0.md).

</details>

<details><summary>v0.92.1 — MCP generate-tool schema</summary>

**v0.92.1 — alpha.** A patch for MCP agents: the generate tools' schema now says how to
pass prompt tools and saved characters.

**For agents (#1121).** `gflow_generate_image` and `gflow_generate_video` describe the `tools`
item shape (`{"name": <slug>, "options": {...}}`), and that on flow.google.com each
`reference_entities` id needs its display name at the same position in
`reference_entity_names` (and, for video, `mode: r2v`). The rule had lived only in
docstrings an MCP client never shows; in a tool-selection eval a character given by id was
sent without its name in 4 of 5 runs, and in 0 of 5 once the schema said so. The
`flow-host-migrated` remediation hint no longer says video takes no character.

Full ledger: [LIVE_VERIFICATION_v0.92.1](LIVE_VERIFICATION_v0.92.1.md).

</details>

<details><summary>v0.92.0 — MCP output confined to the output dir, cross-filesystem -o</summary>

**v0.92.0 — alpha.** A security release: MCP tool arguments can no longer direct a write
outside the configured output directory, and a video saved with `-o` onto another filesystem no
longer fails after it is billed.

**Security ([GHSA-hqfj-4jww-76f2](https://github.com/ffroliva/gflow-cli/security/advisories/GHSA-hqfj-4jww-76f2)).**
The MCP `output` (`gflow_generate_image` / `gflow_generate_video`) and `out_dir`
(`gflow_download_media`, `gflow_upscale_image`, `gflow_upscale_video`) must resolve inside
`GFLOW_CLI_OUTPUT_DIR`, and an MCP tool that opens a browser profile takes `profile` only as a plain name. Anything else is refused
with a 400 envelope before anything runs. **Breaking for MCP callers** that passed an
absolute path outside the output dir. The CLI is unchanged. Reported by Filip Kulisiewicz.

**Cross-filesystem `-o` (#1114).** The CLI and the MCP worker move a finished clip with
`shutil.move`, so an output on another mount or volume lands instead of failing with
`EXDEV` after the credits are spent.

Full ledger: [LIVE_VERIFICATION_v0.92.0](LIVE_VERIFICATION_v0.92.0.md).

</details>

<details><summary>v0.91.0 — MCP background runs, SEP-2663 tasks, r2v with a character</summary>

**v0.91.0 — alpha.** MCP background generations now run, read back the way the Tasks
extension says, an agent-only credit confirmation is read before it is approved, and on
flow.google.com a reference-to-video takes a character and a lost video submit reply no
longer loses the clip.

**For agents.** `wait=false` on the MCP generation tools runs the job in the background of
the server that accepted it; before, it saved the job and nothing ever ran it (#1097).
`tasks/get` and `tasks/cancel` now follow SEP-2663, the extension the server declares:
`tasks/get` carries the finished tool result, a failed generation reads `completed` with
`result.isError`, `tasks/cancel` stops the job and answers with an empty acknowledgement, and
`tasks/result` is gone (#1102).

**Credit safety.** On an account Flow serves the agent-only composer, gflow reads how many
generations a credit confirmation names and rejects one that quotes more than requested, so
an agent cannot bill more than was asked for under a single approval (#988).

**On flow.google.com.** Local-file `video r2v` attaches a named character with
`--reference-entity` + `--reference-entity-name`, from the CLI and `gflow_generate_video`
alike (#723). When Chrome loses the body of a video submit reply on an r2v or i2v run from
local files, gflow follows the clip carrying the files it uploaded to completion instead of
failing a billed generation; t2v and character-only r2v still end in exit 9 (#1112).

Full ledger: [LIVE_VERIFICATION_v0.91.0](LIVE_VERIFICATION_v0.91.0.md).

</details>

<details><summary>v0.90.0 — batch resume, a reference uploaded once</summary>

**v0.90.0 — alpha.** A batch run can be resumed, a reference file is uploaded once per
project, and five failures now say what actually went wrong.

**Resume and reuse.** `gflow run --resume` skips the rows already on disk and recorded in the
catalog, so a re-run does not spend image quota twice (#934). On flow.google.com,
`image i2i --ref <file>` uploads the file into a project once and mentions that copy on later
runs, from the CLI and the MCP image tool alike, instead of filling the library with copies
(#772).

**The right cause, the right exit.** An output folder gflow cannot write is exit 11 with a
hint, not "Unexpected error" (#1091). A corrupt cookie store is no longer reported as a
network problem (#796). A signed media URL that answers an HTTP error is a failed download,
exit 6 (#941). A credit shortfall is recognised in every UI language (#745), and a
`movie.toml` entity character with costume `variants` is refused when the manifest is
read (#724).

**For agents.** The MCP generation tools describe `wait` where agents read it (#481).
Selector drift on flow.google.com is watched again by the canary (#1083).

Full ledger: [LIVE_VERIFICATION_v0.90.0](LIVE_VERIFICATION_v0.90.0.md).

</details>

<details><summary>v0.89.1 — lost image replies recovered, upscale after generating</summary>

**v0.89.1 — alpha.** Images Flow made are no longer lost to a dropped reply, and an upscale
right after generating works.

**Recovered, not reported lost.** When Chrome cannot hand over an image submit's reply on
flow.google.com, gflow now reads the new image off the project grid and downloads it,
instead of exit 9 for an image Flow had made (#1075). It takes exactly the requested count,
once that count holds still across a settle read; an i2i reference never counts as output. An upscale
straight after a generation reloads the grid until Flow lists the new tile, instead of
exit 23 after 30 s (#1067).

**Refused before billing, and named.** A hidden model picker is refused (exit 23) instead
of trusted, with the Agent-chip hint (#788). An `/about` redirect names the one measured
cause, Google's "Confirm it's you" (#881, #902). A declined upload says so (#755), and a
completed `character create` keeps its id and name in the catalog (#737).

Full ledger: [LIVE_VERIFICATION_v0.89.1](LIVE_VERIFICATION_v0.89.1.md).

</details>

<details><summary>v0.89.0 — a default project, errors that name the cause, fewer ways to pay twice</summary>

**v0.89.0 — alpha.** Clearer answers when something is wrong, a default project, and
fewer ways to pay twice.

**`GFLOW_CLI_PROJECT` sets a default project (#1039).** Runs without `--project` use it
instead of creating a project each time. `gflow models` shows the names Flow's own menu uses
and accepts `nano2.1` (#1038), and MCP clients can read the same catalog through
`gflow_list_models` (#883).

**Errors name the real cause.** A `--project` Flow will not open now gives exit 11 instead
of "Flow's UI changed" (#974, #1053). A profile open in your own Chrome window gives exit 11
with "close that window" for credits, generation and `auth login` (#984, #1059). `image
batch` manifest errors exit 11 like `gflow run` (#935).

**Safer with money and privacy.** Cloud storage with `-o`, chain or `--stitch` is refused
before anything is billed (#1008), and a failed download of something already billed is no
longer marked retryable (#941, part 1). Failure diagnostics no longer carry account
identifiers, and `GFLOW_CLI_INCIDENT_CAPTURE=false` stops every page capture (#890, #1062).

Full ledger: [LIVE_VERIFICATION_v0.89.0](LIVE_VERIFICATION_v0.89.0.md).

</details>

<details><summary>v0.88.0 — browser proxy; writes Flow saved are no longer reported as failures</summary>

**v0.88.0 — alpha.** gflow works behind a proxy, and a slow or interrupted write no longer
reports a failure for something Flow saved.

**`GFLOW_CLI_BROWSER_PROXY` routes the browser through a proxy (#1036).** For networks where
Google is only reachable through a local proxy (Clash on `127.0.0.1:7897`, for example).
Applied to every browser gflow launches. A proxy that needs a password is refused for now:
Flow did not load through one in our tests.

**Writes that Flow saved are no longer reported as failures.** A create on a slow link
returns the project Flow made, or ends exit 7 not retryable, never a retryable error that
makes a second project (#1037). A write whose reply Chrome lost is read back (#992, thanks
@L1meSn0w; #1009). A generated image whose download fails keeps its media id in the catalog
(#1035).

**Also:** commands print their result without about ten info log lines, and
`GFLOW_CLI_LOG_LEVEL` works (#1041); `gflow auth login --browser internal` works again,
verified on Windows, macOS not measured (#1026); `GFLOW_CLI_TIMEOUT_SECONDS`, which nothing read, is removed.

Full ledger: [LIVE_VERIFICATION_v0.88.0](LIVE_VERIFICATION_v0.88.0.md).

</details>

<details><summary>v0.87.1 — credits read from flow.google.com; upscale survives a lost reply</summary>

`gflow credits` reads a balance again, and 2K image upscales stop
failing when Chrome loses Flow's reply.

**`gflow credits` works again, on flow.google.com (#795).** The labs.google session token it
used is gone (#1023). It now reads the balance from the request Flow's own page makes on
load, the number its account menu shows. Measured on two accounts, neither on a paid plan; tier fields (`sku` and
the rest) are now always null.

**2K image upscale no longer fails on a lost reply (#1027).** Chrome dropped Flow's reply on
6 of 12 measured upscales; the image is now taken from the page's own download when that
happens.

**Also:** a video run into an existing `--project` keeps that project's title in the local
catalog (#1022); `opentelemetry-api` locked at 1.45.1 (CVE-2026-114603). A login with
`--browser internal` (#1026) is fixed for the next release, verified live on Windows.

Full ledger: [LIVE_VERIFICATION_v0.87.1](LIVE_VERIFICATION_v0.87.1.md).

</details>

<details><summary>v0.87.0 — sign-in after labs.google's session URL went away</summary>

Sign-in works again after labs.google's session URL went away, and a
failure after the submit click no longer bills twice.

**`gflow auth login --browser chrome` and `auth status` work again (#1023).** Since
2026-10-22 labs.google's session URL answers HTTP 410 to every account, and every session
check failed. A 410 now hands the verdict to the server-attested flow.google.com check
(#791). A login with `--browser internal` cannot finish yet (#1026). (`gflow credits` was
ported to flow.google.com after this release, #795.)

**No second billed generation after the submit click (#1010).** A lost image submit reply
used to make gflow submit the image again; a lost video reply, or any timeout after the
click, was reported as retryable. Both now report exit 9 with `retryable: false` and say to
check the project before re-running. (A lost video reply on a run that uploaded a file is followed to its clip since #1112.)

**Also:** `image i2i --ref <uuid>` references an earlier image in place (#995); MCP image
results report the seed Flow used, and `gflow_generate_image` no longer takes `seed`
(#1013, breaking for MCP callers); `video upscale` no longer reports a working export as
failed (#1014); the 4th `@` reference keeps its order (#997); flow.google.com clips save
under `tmp/` without `--out-dir` and honour a cloud `GFLOW_CLI_STORAGE_URI` (#986, #1003);
dependency CVEs fixed.

Full ledger: [LIVE_VERIFICATION_v0.87.0](LIVE_VERIFICATION_v0.87.0.md).

</details>

<details><summary>v0.86.0 — video extend and the agent-only composer on flow.google.com</summary>

**`gflow video extend` runs on flow.google.com, one segment at a time (#991, #639).**
gflow drives Flow's own extend UI. The page mints its own reCAPTCHA token and builds
the request; gflow observes it and never replays it. A route guard aborts any scene or
extend request that names the wrong clip before Flow bills it. A media id that is not a
video in the project exits 11 before any click. Chained extends, `--scene`/`--resume-from`,
`--seed` and an `--aspect` other than the source's are not ported yet and exit 36 before
anything is billed. Built on @stgmt's
wire research (#882).

**Text-to-image and text-to-video on Flow's agent-only composer (#989, #799).** On accounts
that Flow serves only the agent-only composer, `gflow image t2i` and `gflow video t2v` now
run instead of exiting 25. That includes their MCP twins. Every other form exits 36 before
any click. `GFLOW_CLI_AGENT_CONFIRM` sets how the run treats Flow's credit confirmation.
Reading the gate's clip count is #988. Contributed by @WAOmaster (#824).

**`gflow auth renew` and `gflow credits … --refresh` (#982).** Saved sessions are refreshed
headlessly, without signing in again. Contributed by @ziyedbe.

Full ledger: [LIVE_VERIFICATION_v0.86.0](LIVE_VERIFICATION_v0.86.0.md).

</details>

<details><summary>v0.85.0 — images on flow.google.com can tag a character</summary>

**v0.85.0 — alpha.** Images on flow.google.com can tag a character.

**`@Character` on `gflow image t2i`/`i2i` (#723, #979).** On an account Flow serves from
flow.google.com, an image prompt such as `"@Kael reading by the fire"` now attaches that
Flow character through the composer's `@` picker. Before, it failed with exit 29 or 36.
Characters and media sit in one picker, and an image captioned with the character's
name can rank above the character. gflow therefore commits only the option titled
exactly that name, never on trial, and checks the committed chip's kind and name. The
submit must then carry exactly the requested references, or it is aborted before Flow
acts. The MCP image tool takes the same path. A `--reference-entity` id without a name
still exits 36. Local-file video r2v takes a named character on that host too (#723); t2v with a character still exits 36 (an i2v request cannot carry one at all).
Contributed by @BeckZero.

**`gflow image t2i --project-name` titles a multi-prompt run's project (#975).**

Full ledger: [LIVE_VERIFICATION_v0.85.0](LIVE_VERIFICATION_v0.85.0.md).

</details>

<details><summary>v0.84.0 — batch image runs target an existing project</summary>

**v0.84.0 — alpha.** Batch image runs can target an existing Flow project.

**`gflow run --project ID` (#970).** Every run used to create a new project titled
`gflow-cli run`. `--project` (or a top-level `"project"` key in the config; the CLI wins)
now runs every row in that existing project and creates none, and the project keeps its
title in the local catalog. Contributed by @BeckZero.

**`gflow image t2i` takes `--project` with several prompts (#971).** A multi-prompt run
used to reject `--project` as single-prompt only; it now runs every prompt in that project
on the same path. `--reference-entity` stays single-prompt only.

Neither command has an MCP twin for this: `gflow run` is not ported yet, and the MCP image
tool takes one prompt. Full ledger: [LIVE_VERIFICATION_v0.84.0](LIVE_VERIFICATION_v0.84.0.md).

</details>

<details><summary>v0.83.2 — non-English UIs, image upscale, and auth status without Chrome</summary>

**v0.83.2 — alpha.** Three fixes on flow.google.com: non-English UIs, image upscale, and
`auth status` on hosts without Chrome.

**`--duration` works in a non-English Flow UI (#963).** The duration radio was matched on
its English label (`8s`), so a Vietnamese pane (`8 giây`) stopped every `--duration` run
at exit 11, before any credit was spent. The radio is now matched on its number, measured
identical across locales; AGENTS.md records this as the second text-selector exception.
Live-checking it under a Vietnamese UI also found a **notice-only cookie bar** (no reject
button) that blocked every run at exit 23; it is now acknowledged when it has no reject.

**`gflow image upscale` no longer fails with *Element is not attached to the DOM* (#957).**
The tile and download button are Playwright locators, re-resolved on every action.

**`gflow auth status` no longer reports a migrated account as signed out on hosts without
Google Chrome.** The probe opens the profile with the same channel generation uses.

**Not verified here:** a host without Google Chrome; video upscale, which shares the fixed
helper but whose live run hit a disabled 1080p option (#967); accounts served labs. Full ledger:
[LIVE_VERIFICATION_v0.83.2](LIVE_VERIFICATION_v0.83.2.md).

</details>

<details><summary>v0.83.1 — the default image model works on flow.google.com again</summary>

**v0.83.1 — alpha.** The default image model works on flow.google.com again.

**`nano2` runs Nano Banana 2.1 on flow.google.com (#958).** Flow replaced "Nano Banana 2"
with "Nano Banana 2.1" in that host's image menu, and the submit now carries `BELUGA`
where it carried `NARWHAL`. gflow's submit guard refused every `nano2` run (the default
model) with exit 7. `nano2` now accepts `BELUGA`; every other model still needs its own
token. Measured on two accounts: 2.1 replaced 2 rather than appearing beside it. Found and
first fixed by @omid-io.

**Not verified here:** accounts served labs. Full ledger:
[LIVE_VERIFICATION_v0.83.1](LIVE_VERIFICATION_v0.83.1.md).

</details>

<details><summary>v0.83.0 — video downloads on flow.google.com, upscaling ported</summary>

**v0.83.0 — alpha.** Video runs on flow.google.com download again, and upscaling is
ported there.

**Billed video runs no longer fail on flow.google.com (#948).** Since about 2026-10-05,
Flow sends `null` in the generation record's fourth slot, where it used to send `"CAE"`.
gflow found the record by that marker. As a result, video submits (reported on t2v, i2v and
r2v, reproduced on t2v) were accepted and billed, then exited 7 and never downloaded. A record is now matched by its
three ids and its details block. A run now selects its own record from a reply that lists
several. `gflow data download` reads only the clip route's signed `as29s` URL. If a record
is ever missing again, the error says the run may already be billed instead of suggesting
a retry.

**Upscaling on flow.google.com (#922).** `gflow image upscale` (2K) works there, a new
`gflow video upscale` exports 1080p, 720p or a 270p GIF, and both have MCP twins
(`gflow_upscale_image`, `gflow_upscale_video`). A 1080p export measured 0 credits in one
observation. The download menu items are anchored on their resolution token, measured
identical across locales. AGENTS.md records this as the one exception to the
text-selector rule.

**Not verified here:** 4K upscale (the button is disabled on the account used); accounts
served labs. Full ledger: [LIVE_VERIFICATION_v0.83.0](LIVE_VERIFICATION_v0.83.0.md).

</details>

<details><summary>v0.82.1 — a mint failure, a busy catalog and a missing workflow id stop misreporting</summary>

**v0.82.1 — alpha.** Three fixes for failures that misreported what happened.

**A reCAPTCHA mint failure is a typed error (#915).** It was a bare `RuntimeError`: exit 1
with no remediation, a hashed "Unknown Error" over MCP, and one failure ended a
multi-prompt run past `--continue-on-error`. It now has its own `type`
(`…/errors/recaptcha-mint`) and a `retryable` flag measured live: a mint that lost a race
with a navigation, or ran before Flow injected its script, is retryable; a mint on a
non-web page (`about:blank`) is not. Still exit 1 — branch on the `type`.

**A busy catalog no longer fails a successful generation (#900).** A write blocked past the
5 s lock timeout raised a raw sqlite error that missed every "recording failed after
success" handler, so `gflow video` exited 1 for a clip that existed and was paid for.
Catalog transactions now raise `DataStoreError`: the run succeeds with a warning.

**A video's Flow workflow id is recorded (#898).** It was `NULL` for every clip, so the MCP
task result's `flow_workflow_id` was always `null` for a video. A repeated start for a
known media id is now a no-op instead of a crash.

**Not verified here:** accounts served labs (labs answers 308 on the three profiles here
that hold a live Flow session). Full ledger:
[LIVE_VERIFICATION_v0.82.1](LIVE_VERIFICATION_v0.82.1.md).

</details>

<details><summary>v0.82.0 — a run config builds a series from one image</summary>

**v0.82.0 — alpha.** A `gflow run` config can build a series from one image, and every
generation it makes is now tracked.

**`"ref": "batch:N"` (#913).** A row can generate from an earlier row's image. The image is
already in the run's Flow project, so it is referenced where it is, by the handle Flow
returned: nothing is re-uploaded. On flow.google.com the image is chosen by identity (its
thumbnail token in the `@` picker equals its grid tile's), because captions repeat. The
editor is reloaded until a just-generated image is listed, because the grid and the picker
are per-load snapshots. A submit that does not carry the reference is aborted before Flow
acts. Rows keep file order; a failed parent skips its dependents with the reason.

**Local-file references (#913).** A row's `ref` can be an image file, resolved against the
config's folder and checked before the browser starts. It is uploaded once per run and
referenced in place by every row that names it.

**Tracking.** `gflow run` and multi-prompt `gflow image t2i` now record their successful
generations (they recorded failures only); a referencing row is recorded as image-to-image
with its parent as input.

**Fixed:** manifest references were parsed and silently ignored since v0.52.0, whose
verification record claimed otherwise (corrected); the docs no longer suggest clearing a
sign-in screen in the generation window (#925).

**Not verified here:** accounts served labs (labs answers 308 on the three profiles here that hold a live Flow session). Full
ledger: [LIVE_VERIFICATION_v0.82.0](LIVE_VERIFICATION_v0.82.0.md).

</details>

<details><summary>v0.81.0 — the generation browser opens off-screen</summary>

**v0.81.0 — alpha.** The generation browser stops covering your desktop, a denied profile
directory stops looking like another gflow holding it, and one dependency CVE locked out.

**The generation browser opens off-screen (#923).** Generation needs a real headed Chrome,
so every `image`/`video` run used to put a window over whatever you were doing. It now
opens at `-30000,-30000`, still fully headed, so Flow and reCAPTCHA see the same browser.
`GFLOW_CLI_BROWSER_WINDOW_POSITION` takes any `X,Y` to watch or debug a run; empty
restores Chrome's placement. (A consent or account-chooser screen is cleared through
`gflow auth login`, whose window is always visible; see #925.) Measured before adopting it: image and
video generation unchanged, no timer or animation throttling off-screen. The contributor's
`--no-focus-on-init` measured as a no-op on Windows and was dropped, so the docs say
plainly that Chrome can still take keyboard focus at launch. Thanks to @johngbl.

**A write-denied profile gets its own error (#919).** Chrome reports a profile it cannot
write with the same `ProcessSingleton` failure as one another process holds. gflow now
tells the two apart and raises `ProfileAccessError` (exit 11) with a permissions remedy
instead of a lock-contention one. Covered at the generation client's launch only. Thanks to
@L1meSn0w.

**Security:** `urllib3` 2.8.0 (CVE-2026-97687, CVE-2026-97688, CVE-2026-97689), transitive.

**Not verified here:** macOS and Linux for the off-screen window, and polls longer than
about five minutes. Full ledger: [LIVE_VERIFICATION_v0.81.0](LIVE_VERIFICATION_v0.81.0.md).

</details>

<details><summary>v0.80.0 — --resolution, nano2-lite, unported forms refused by name</summary>

**v0.80.0 — alpha.** Two new controls, four fixes, and two dependency CVEs locked out.

**`--resolution 360p|720p` and `--model nano2-lite` (#787).** Video models that render a
resolution row (Omni Flash) take an explicit resolution instead of Flow's default, on the
CLI and through `gflow_generate_video`. Nano Banana 2 Lite joins the image models. Both
were verified live without spending Veo credits: the resolution check drove the real
settings pane and stopped before the submit, on the CLI and the MCP twin.

**An unported image form is refused by name, on a fresh or a reused client (#891).** The
browser transport pre-minted a reCAPTCHA token it never read. After a successful image the
page is parked on `about:blank`, where that mint raised `RecaptchaError`. So
`gflow run --config` with a per-prompt `imagen4` after a working prompt crashed the whole
run with exit 1 and lost its results table. The dead mint is gone. The composer now
refuses the form with exit 36 and names it ("the IMAGEN_3_5 model is not ported yet"),
and the run completes. Measured before and after on both paths.

**A lost transfer is recorded as a generated clip (#896).** When the signed-media
connection drops on every retry after Flow reported the clip done, the catalog marked it
`pending` forever. It now records it as generated, with `error_type=media-download`, and
`gflow data list videos` shows each clip's `STATUS`.

**A refusal is reported as the refusal (#909), and `auth login` stops claiming success on
the `/about` identity re-check (#902).** flow.google.com states its refusal on the wire
(`PUBLIC_ERROR_UNUSUAL_ACTIVITY`), and gflow now reads it instead of timing out.

**Security:** `oauthlib` 4.0.0 (CVE-2026-49265) and `pyjwt` 2.15.1 (CVE-2026-102274), both
transitive.

**Not verified here:** the rendered resolution (it needs a billed clip; selection is
proven), the `/about` re-check arm (no profile is in that state), and accounts served
labs (labs answers 308 on every profile here). Full ledger:
[LIVE_VERIFICATION_v0.80.0](LIVE_VERIFICATION_v0.80.0.md).

</details>

<details><summary>v0.79.1 — a billed clip survives a dropped download</summary>

**v0.79.1 — alpha.** A finished, billed clip is no longer thrown away when its download
hits a transient connection reset — and when the transfer truly cannot complete, you are
told the clip exists and how to get it, instead of `Unexpected error`.

**The signed-media download survives a dropped connection (#895).** The transfer was issued
once, with no retry: a single `ECONNRESET` mid-stream failed the whole command *after* Veo
had produced the clip and charged for it — reported at 2 failures in 6 consecutive runs. It
now retries using Playwright's own `max_retries`, which matches on the driver's
`ECONNRESET` and never on an HTTP status, and whose backoff is charged to the same timeout
rather than multiplying it. That last property is what makes it safe here: three attempts
stay inside one ~180 s budget instead of stretching to nine minutes on a lock shared with
every other generation on the client. Measured with an A/B control, not read from the docs.
Fixed at **all three** download sites, not just the one the traceback named — including
`gflow data download`'s own transfer, so the recovery path cannot be stranded by the fault
it exists to rescue.

**A lost transfer now says the clip survived.** `playwright.async_api.Error` is not a gflow
error class, so it escaped the typed-error contract and rendered as *"Unexpected error …
exit code 1, retryable: False"* — of which the last two are wrong and the first is useless.
It is now `NetworkError` (exit 6, correctly retryable) naming the media id and the free
recovery command, so nobody re-generates a clip they already own. The Playwright message is
deliberately **not** forwarded into `detail`: it embeds the driver's call log including the
request URL, and `detail` reaches stderr and `--json` stdout without passing through
redaction.

**Both MCP doors get the same repair.** `gflow_download_media` returned *"Unexpected Error;
details were logged server-side"* with no remediation field at all, and the queued
`gflow_generate_video` path returned `detail: "sha256:<hash>"` with neither
`remediation_hint` nor `retryable`. Typing the error fixes both. The failed queue row also
keeps its `flow_media_id` now — without it an agent's only copy of the id was a UUID buried
in an English sentence suggesting a shell command an MCP client cannot run.

**An expired signed link stops blaming your prompt.** A late GET answers 4xx, and every one
of those branches fell through to `WireFormatError`'s class default — *"retry with a simpler
prompt text"* — on paths carrying no prompt and no payload. Same wrong-advice class removed
in #875.

**Not verified here:** the composer download's own call site needs a **billed** generation to
reach, and `gflow credits` returns 401 on this account (the #795 condition), so the balance
is unreadable and none was spent. The shared helper it calls *is* live-verified through
`gflow data download` at zero credits, and the retry itself is measured against a real TCP
RST with a control. The reporter's fault was **not** reproduced locally — 20/20 clean here
against their 2-in-6, so it looks environment-specific. Recorded as blockers, not passes.
Full ledger: [LIVE_VERIFICATION_v0.79.1](LIVE_VERIFICATION_v0.79.1.md).

</details>

<details><summary>v0.79.0 — recovering a billed clip whose download failed</summary>

**v0.79.0 — alpha.** Two error paths stop asserting things nothing measured, and a billed
asset that never downloaded can be fetched back for free.

**`gflow data download <media_id>` recovers a stranded generation (#865, #871).** A run that
finishes and bills, but whose signed URL is never observed, used to exit 7 with the credit
spent, the clip sitting in the Flow project, and `local_path: null` in the catalog — and the
only recovery on offer was to generate it again and pay twice. The command opens the clip's
own route, takes the signed URL Flow reports, verifies the bytes against the size Flow
records, and writes both the file and the `local_files` row. Costs nothing. Mirrored as
`gflow_download_media`. **Video only, and it says so:** the signed URL comes from the `as29s`
record a clip route emits, which an image's route does not carry. An image id is refused
immediately with exit 11 instead of opening a browser and timing out after 45 s on three
wrong guesses (#877).

**Auth failures on aisandbox routes stop blaming a cookie they never read (#803).** The
default remediation said *"SAPISID cookie missing, expired, or unreadable — re-run `gflow
auth login`"*. v0.74.0 corrected the two `gflow credits` sites; the other three inherited the
default, so `createScene`, `commitWorkflow`, `createEntity`, `projectInitialData`,
`upsampleImage` and every other route through the shared retry helper still said it. None of
them reads SAPISID — the credential is a Bearer token minted by labs' session endpoint, and
SAPISID is what made that endpoint answer at all, so by the time these raise it has
demonstrably just worked. The advice was also expensive: on a profile with no
browser-strategy marker a failed re-login rolls the marker back and starts the #791 loop.
Each site now names what was actually refused, and the 401 site names the route.

**The migrated host stops reporting a model it never observed (#789).** `model_name_type`
echoed the requested `--model` back on `flow.google.com`, where the `ogiZ0b` reply carries no
model field at all. `recorder.py` persists it as `AssetRecord.model`, so `gflow data` read
the echo back as though Flow had confirmed it — and with a hidden model picker (#788) the
model actually selected can differ from the one requested, which makes the echo wrong on the
one field that would reveal it. It is `null` on that host now. The request echo is unchanged:
the envelope still reports what you asked for.

**CI runs e2e tests for the first time.** Five `tests/e2e/` files are hermetic — every Flow
origin served by `page.route().fulfill()`, so no account, profile, network or credits, only
the Chromium the test job already installs. They are the regression tests for #593, #773,
#859 and #860, and because `addopts` excludes `-m e2e` and no job overrode it they ran
nowhere: a regression of any of those four would have gone green. 27 tests, ~4 min, behind a
count guard so an empty run cannot pass as a green one.

**Not verified here:** #803's corrected remediations are offline-tested only. Reaching them
live needs Flow to answer an aisandbox route with a non-JSON body or a token-less session,
and no profile available reaches that state — the labs tRPC route now refuses first with a
404 (which is its own misleading-error bug, #875). Recorded as a blocker, not a pass. Full
ledger: [LIVE_VERIFICATION_v0.79.0](LIVE_VERIFICATION_v0.79.0.md).

</details>

<details><summary>v0.78.0 — generating without a project on flow.google.com</summary>

**v0.78.0 — alpha.** Generating without a project works again on accounts Flow serves from
`flow.google.com`, and the error that used to appear there is gone.

**labs.google's project route is retired, and gflow was blaming the user's login (#864,
closes #561).** Every path that omits a project — `gflow image t2i`/`i2i`, `video
t2v`/`i2v`/`r2v`, `gflow project create`/`rename`, and the MCP twins — began by creating a
scratch project through `labs.google/fx/api/trpc/project.createProject`. Google has disabled
that route: it answers **404 "Flow RPCs have been deprecated and disabled. Flow has migrated
to https://flow.google.com."** for a session holding a labs token, and **401** for one
without. Measured 12/12 across four profiles. gflow rendered the 401 as *"Authentication
expired — run `gflow auth login`"*, advice no login could act on, and #561 sat open for a
month with a contributor's 401-then-200 measurement that no host-based theory could explain.

gflow now creates the project **on flow.google.com** when the labs route refuses — keyed on
that observed 401/404, never on which host an account is served, so the labs arm and
`GFLOW_CLI_FLOW_HOST=labs.google` are untouched. Creation drives the projects page's `add`
button and reads the new id and title out of Flow's own `jHPbke` reply; rename drives the
project header and confirms the `o8DA4` reply echoes the title back. `generate_video` now
creates the project up front exactly as `generate_image` already did, so every video route is
decided with one in hand, and MCP `gflow_generate_video` honours `project_name`, which it had
accepted and silently dropped.

**An MCP server waits out profile contention instead of failing it.** Two calls on one profile
inside one server now queue rather than the second dying with `ProfileLockedError`, and a
profile held by another process is waited out for up to 180 s. Both halves came from
reviewing a contributor PR that had the right goal and two defects: the default was applied
after `gflow`'s root command had already cached settings (measured: env `180`, setting
`0.0`), and same-process contention fails fast by design, so no wait value could have helped
the case it was written for.

**Video from a start frame works again on migrated accounts (#860).** The Frames picker
renders a `mat-icon` ligature beside the file name, and a locator reads both nodes as one
string -- so gflow's anchored match could never hold and every `video i2v --initial-frame`
run on a `flow.google.com` account ended in exit 32, *"the frame picker lists no asset
named ..."*, while the error's own diagnostic listed that asset with `image` glued to the
front. Matching is now containment on the display name, which #792 already made
run-unique. Flow's promo modal is also dismissed before the first click rather than only
on load (#859).

**`gflow video i2v --end-frame` runs on flow.google.com (#639).** Start+end interpolation
was the last i2v form the migrated composer refused. Both frames are uploaded and bound,
and the submit body is asserted before Flow acts on it -- a frame that failed to bind is
now a refusal instead of a wrong generation you paid for. The interpolation model key is
cohort-dependent and matched by shape.

**`gflow docs` puts the documentation in the terminal (#861).** 126 pages lived in `docs/`
and nothing in the CLI pointed at any of them. `gflow docs` lists the topics, `gflow docs
<topic>` prints one as Markdown, and `gflow docs --search <term>` answers with
`docs/FILE.md:LINE` **and the line**. The pages ship inside the wheel, so it works with no
checkout and no network -- which is the whole point, since the reader who filed it
installed from PyPI. The wheel grows 0.74 MB -> 1.32 MB.

**`--aspect 3:4` images run on flow.google.com.** Flow's image settings render a fifth aspect
radio that the 2026-09-08 enumeration did not have, so gflow had been refusing 3:4 with exit
36. Re-measured; all five image aspects are driven. Video offers 16:9 and 9:16 only, which was
already covered.

Verified in `docs/LIVE_VERIFICATION_v0.78.0.md`. The project/aspect/MCP work was proven at
**zero credits** -- five e2e tests drive both surfaces with every video submit intercepted
before it reached Flow. **#860 was not**, and could not be: the only way to show that a
start frame now binds is to let a real generation run, so ten clips were generated and
downloaded on a live account. #859's dismissal path ran on every one of those runs, but no
promo modal appeared, so it is recorded as unobserved rather than verified.

**v0.77.1 — alpha.** A patch release: four fixes, and one of them made the package
unusable on a clean Windows install.

**A clean Windows install could not run a single command (#846).** `configure_logging`
renders TEXT logs with `structlog.dev.ConsoleRenderer(colors=True)`, whose Windows
`_init_terminal` raises `SystemError` outright when `colorama` is missing — and `colorama`
was never declared. The call sits in the Click *group* callback, so it fired before any
subcommand body: every interactive command aborted with a traceback that named structlog
and never gflow, and the README's Windows quick-start failed as written. Nothing in the
runtime closure supplied it; the only `colorama` edge in `uv.lock` came from **pytest**, a
dev dependency, so every developer machine and every CI job had it transitively and no gate
could see the gap. Reported from outside with the root cause already found. Reproduced on a
clean Python 3.13 venv, fixed by declaring the dependency, and verified by reinstalling into
that same venv — on both the CLI and the MCP stdio server.

**The sign-in window now closes on a migrated account (#849).** v0.77.0 listed this under
"not fixed here". The auto-close detector watched the `labs.google` session endpoint, which
for a migrated account never mints a session, so the one oracle it had could not answer: the
window sat open for the full 600 s while the banner promised gflow would close it. Worse, the
timeout propagated *past* verification, so a sign-in that had completed perfectly was
discarded unread and returned exit 12 for a login that worked — the first thing a new user on
a migrated account meets. gflow now also stops waiting when the jar carries both halves of a
migrated session, and a timeout reads the disk before failing. The authentication decision
stays with `verify_flow_profile`; no cookie was promoted to a proof of login.

**`gflow update` stops reporting the version of a half-replaced install (#848).** It now
verifies that the upgraded package imports in a fresh interpreter, rather than trusting the
metadata of a broken one.

**The migrated-host address scan was quadratic (#852).** `findall` retried from every start
position over a 1.28 MB response whose character class covers the whole URL-safe base64
alphabet: 40 000 chars took 12.07 s, synchronously, inside an `async def` — so a stall blocked
the event loop and cancellation could not land. Anchoring on the literal `@` and reading the
local part backwards over the RFC 5321 64-character cap makes the work proportional to the
number of `@` in the document. Same output for every address shape, Workspace and custom
domains included; 40 000 chars now scan in under a millisecond.

**Not fixed here:** `gflow credits` on migrated accounts (#795), and the agent-only composer
driver (#799, #824 open).

<details>
<summary>v0.77.0 — accounts Google moved to <code>flow.google.com</code> can sign in again</summary>

**v0.77.0 — alpha.** **Accounts Google moved to `flow.google.com` can sign in again — including
Google Workspace accounts, which an earlier attempt would have excluded without saying so.**

**The migrated-host login lockout is fixed (#791).** Verification used exactly one oracle,
`labs.google/fx/api/auth/session`, which answers `200 {}` forever for a migrated account — so a
perfectly usable workspace reported *"Signed in to Google, but not to the Flow app"* and gflow
refused every command. Not a degraded feature: a total lockout. When labs declines **and** the
profile carries a `flow.google.com` app-session cookie, gflow now confirms against the host that
actually serves the app. The cookie only *gates* that check; the decision is where the request
lands, because a revoked session is redirected off `myaccount.google.com` and that is
server-attested in a way page content is not. v0.76.0 recorded this as withdrawn; the approach
that shipped is a different one, and it was live-verified before merge.

**Google Workspace accounts are covered, and that was nearly missed.** The contributed revision
gated authentication on an `@gmail.com`-only pattern, which silently declined every custom
domain — this issue would have stayed open for them while appearing fixed. `docs/AUTHENTICATION.md`
documents Workspace SSO as supported. Verified live on a Workspace account: authenticated, correct
address, 2/2.

**One failed login no longer degrades the profile (#796).** That issue was filed as *"not yet
reproduced end-to-end — the chain is read from code"*. It is reproduced now: a failed verification
rolled the Chrome marker back, flipping `channel_for_profile` from `chrome` to `None` and silently
demoting generation to bundled Chromium on a profile created with `--browser chrome`. The rollback
is gated on `not verified`, so a verification that succeeds never fires it. Measured before and
after on one profile with untouched cookies: exit 8 with the marker gone, then exit 0 with it
intact.

**The release protocol stops disagreeing with itself (#839).** Three lists of "the version sites"
disagreed, one of them inside the gate that catches the disagreement. There are seven sites across
three gates and no list knew them all. The release skill now carries the one canonical table and a
test **parses** it rather than restating it — a constant would have been the fourth copy. This
release is the first cut under that gate, and it passed on the first attempt.

**A measurement that argued against its own issue (#836).** `wait_until="networkidle"` was
proposed for removal on the theory it burned a 45 s ceiling. Measured: it fires every time, 0/5
hit the ceiling — but costs 3422 ms against 1022 ms. Removing it turned the #580/#584 navigation
ratchet red, because it is what absorbs Flow's locale redirect. The issue read two call sites with
different constraints as one contradiction. Closed as invalid, with the probe and the numbers in
the tree.

**Not fixed here:** the login window still does not close by itself on a migrated account — the
auto-close detector polls the same labs endpoint that never answers, so it spins to the login
timeout while the banner promises otherwise (recorded on #791). Also unfixed: `gflow credits` on
migrated accounts (#795), and the agent-only composer driver (#799, #824 open).

</details>

</details>

## Milestone history

| Milestone | Status |
|---|---|
| Flow Music songs with Lyria 4; the source of exits 11 and 23 in the telemetry report | ✅ done (v0.126.0) |
| Flow collections with matching local folders; guided installers and `gflow setup`; repeatable MCP requests; `nano3` over direct HTTP at five aspect ratios | ✅ done (v0.125.0) |
| ElevenLabs text-to-speech with a credit limit; MCP tasks for clients that declare the extension; signed links and tokens removed from more diagnostic text | ✅ done (v0.124.0) |
| Security and fix release: request headers and links kept out of the browser engine's errors; refusal reasons for downloads; no advice to generate again after a refused download; uncaptioned `video i2v` frames; `nano3` with 2 to 5 references over direct HTTP | ✅ done (v0.123.0) |
| Retired models refused with a replacement; `gflow reconcile`; `gflow serve` input directories; prompt history and `gflow_show_media`; `gflow request-key`; `--env-file`; Python 3.14 | ✅ done (v0.122.0) |
| Fix release: concurrent first-run database creation; earlier downloads kept; confined queued `out_file`; `auth open` refused outside a terminal; agent-composer error row ends the wait; atomic local writes; `video extend --ref` upload wait; uncaptioned in-project `image i2i` | ✅ done (v0.121.0) |
| `gflow mcp setup` for every supported client (Codex, Claude Code); Openverse and Flow Music sounds in `audio generate`; `--resolution`, 8K upscale and `image pptx`; MCP network-path refusals; project creation and rename on more flow.google.com layouts | ✅ done (v0.120.0) |
| `CHROME_BINARY` browser selection; full-size direct t2i; first-run notice cleared before project creation; character images counted in `data usage` | ✅ done (v0.119.0) |
| Gemini API image provider; `data usage` and typed model-quota refusal; `video edit --count`; `auth open`; nine more image aspect ratios; new website | ✅ done (v0.118.0) |
| Flow's `Z9cAtf`/`iFxMud` image wire accepted beside `ogiZ0b` (offline-tested, not live-verified); Nano Banana 3 image layers and layered SVG; prompt-typing recovery; character slot media fallback; upscale refusal and throttle classes | ✅ done (v0.117.0) |
| Nano Banana 3; image references by id over direct HTTP; direct image and video upscale; `auth accept-upload-terms`; `voice tts`; face-prompt characters on flow.google.com; `--tool` refused while parsing | ✅ done (v0.116.0) |
| Name rule before anything reaches Flow; unkept project titles reported on every create and rename; direct project create (off by default, reconcile never twice); `data sync --names` from Flow's project list; `gflow feedback` issue drafts; OpenAI-compatible `/v1/models` and `/v1/images/edits`; changelog watch | ✅ done (v0.115.0) |
| Image model picker on the dropdown aspect variant; accepted videos reconciled, not retried (incl. a page closed after the click); credit price drift in `gflow doctor`; retirement date 2026-12-07 and the running profile's date in the refusal | ✅ done (v0.114.0) |
| `gflow config` (list/get/set/unset/path, validated, masked, origins; doctor unknown-key check); `data media --check` and `gflow_check_media`; model retirement dates from Flow's catalog; extended clips download their current version; accepted direct videos named on failure; missing `@mention` refused on the direct route; prompt-tool failures reported | ✅ done (v0.113.0) |
| `gflow_movie_run` over MCP (manifest path or inline text with `run_id`, required cap, confined paths, per-scene status, resume without re-billing); movie scenes recorded when sent and when accepted; billed-but-undownloaded clips fetched on re-run and exit 80 on a partial movie run; no-spend from `.env`; documentation sections over MCP | ✅ done (v0.112.0) |
| Agent guidance (session overview as MCP instructions, `gflow://docs` resources, a `docs` pointer on every error); `@Name` through the active character catalog on flow.google.com; image upload on flow.google.com; entity-only reference-to-video; accepted media ids in failure envelopes; upload-rights dialog fail-fast | ✅ done (v0.111.0) |
| Zero Veo balance read as 0 with an exit-37 refusal before a direct video send; extend, reference-to-video and image-to-image commit only the requested local reference; the nightly drift check grades the video model picker; quieter flow.google.com auth success; film image recipe (#1632 #1626 #622 #1400 #1624 #1627 #1533 #1511) | ✅ done (v0.110.0) |
| Partial image results and saved-image checks on CLI and MCP; default video upscale to the best free scale; read-only composer report in `gflow doctor`; truthful stray-verdict ordering and prompt-safe start+end guard on flow.google.com; owner-only Windows SQLite sidecars; Playwright 1.65; more UI surfaces headless under `auto` | ✅ done (v0.109.0) |
| Headless reCAPTCHA mint and direct HTTP by default for the measured shapes (images, text-to-video incl. bare t2v, image-to-video, 1080p upscale), one headless retry and no resend after a send, route decided before launch, `--browser-visibility` with MCP twin, `docs/BROWSER_MODES.md`; promo-dialog fix (#1371 #1545 #1546 #1547 #1557) | ✅ done (v0.108.0) |
| OpenAI-compatible `POST /v1/images/generations` on `gflow serve`; `video edit` and local-source `video extend` (duration, references, quote-checked cap) on flow.google.com with MCP twins; caption styling; `direct_http` counts 2-4 with a reference; short image replies reported; owner-only `gflow.db` (#1365 #1467 #1468 #1432 #1455 #1489 #1437) | ✅ done (v0.107.0) |
| Experimental `direct_http` image transport on flow.google.com (one `ogiZ0b` request per run) and image transports in the usage report; caption layout fixes; typed errors for `image batch` and a new-project click timeout (#1442 #1431 #1446 #1452 #1434) | ✅ done (v0.106.0) |
| Complete catalog rows and superseded local copies after `video extend` on flow.google.com; Flow's error text on a failed generation; the free recovery for a billed clip download; extend and image-batch charge guidance (#1299 #1111 #1159 #1416) | ✅ done (v0.105.1) |
| `character create --image` / `--body-image` on flow.google.com with its MCP twin; no-replace output publishing; `charged: no` for labs pre-submit drift and accurate multi-step video charge reporting; secrets masked in pytest reports (#639 #1406 #1336 #1382) | ✅ done (v0.105.0) |
| Local post-production (`audio narrate`, `video assemble`, `video transcribe`/`captions`), `media trash`/`restore`, `--max-credits` caps; the agent-only driver on Flow's 2026-11-20 build (#1357 #1359 #1358 #1363 #1355 #1387) | ✅ done (v0.104.0) |
| Agent panel and Agent switch recovery on Flow's 2026-11-20 build; agent mode moves to its own mixin (#1384 #1374; #1369 closed as stale → #1387) | ✅ done (v0.103.1) |
| Model retirement, slice 1: `retires_on`, a `model.retiring` warning on every video route (CLI and MCP), the exit-11 refusal naming the date, and defaults/docs/e2e moved off the leaving models (#1375) | ✅ done (v0.103.0) |
| Agent-only video named from the project listing when the page shows only `/asb/` media (#1354) | ✅ done (v0.102.1) |
| Reliability wave: `charged: no` before submit, `indeterminate` after it, re-extend, typed exits 32/35/22, extras-preserving update, engine and host telemetry (#1320 #1322 #1326 #1332 #1333 #1334 #1335 #1338 #1343 #1346 #1347) | ✅ done (v0.102.0) |
| patchright close hang fixed: the disabled-feature parse reads patchright 1.64's exclusion filter, and each launch site names its engine (#1324) | ✅ done (v0.101.2) |
| `patchright` extra pinned to 1.64.4 so `.last` locators resolve under the patchright engine, with a real-engine CI contract (#1319) | ✅ done (v0.101.1) |
| Universal `-o/--output [json\|table\|id]` format selector across all commands, `--out-file PATH` enforced for file paths, MCP `output` removed (#1158) | ✅ done (v0.101.0) |
| Locale-invariant count selector for settings pane on flow.google.com under non-English account locales (#1312) | ✅ done (v0.100.1) |
| `image`/`video generate` (#1193), `--help --json` (#1203), `gflow cancel` (#1198), Windows pip `gflow update` kept working (#1298), character list/show on flow.google.com and secret redaction (#987 slices 1-2), chain `--out-file` and `--resume-from` (#1293, #1300), `gflow update` reports one result (#1163), extend catalog fix (#1184), telemetry command naming (#1209) | ✅ done (v0.100.0) |
| `--out-file PATH` with `-o/--output PATH` deprecated (#1158), opt-in stable exit-code core `GFLOW_CLI_EXIT_CODES=2` (#1202) | ✅ done (v0.99.0) |
| Errors carry `charged` / `next_action` (#1201), billed requests and image submits sent once (#1260, #1274, #1275), `gflow capabilities` + `capabilities://self` (#1197), `gflow models list/show` (#1196), caption heal on flow.google.com (#546), language-independent classic selectors (#1273) | ✅ done (v0.98.0) |
| Credits read without a browser, wire health in `doctor` and `gflow_auth_status`, Chrome close no longer waits 30 s, `video extend` reports its model, no httpx request URL logged (#1229, #1140, #1180) | ✅ done (v0.97.0) |
| Omni 1.2 start+end, video submits refused before they are billed, 10s end-frame cap (#1178) | ✅ done (v0.96.1) |
| Omni 1.2 Flash 3–15s (#1168), Omni r2v 4/6/10s (#1167), agent-only composer reload (#1142) | ✅ done (v0.96.0) |
| Weekly usage reports after a one-time notice, EU/EEA consent, `gflow telemetry on\|off` (#1164) | ✅ done (v0.95.0) |
| Local usage counters, `gflow data stats` + `gflow_usage_stats`, `gflow telemetry status\|show` (#1164) | ✅ done (v0.94.0) |
| A finished video is read through its own route after status replies began carrying a thumbnail link (#1153); a lost t2v submit reply is recovered (#1141) | ✅ done (v0.93.0) |
| MCP `output` / `out_dir` confined to the output dir, `profile` a plain name (GHSA-hqfj-4jww-76f2); cross-filesystem `-o` (#1114) | ✅ done (v0.92.0) |
| MCP generate-tool schema states the `tools` item shape and the id + name pairing for saved characters (#1121) | ✅ done (v0.92.1) |
| MCP `wait=false` runs (#1097); `tasks/get` and `tasks/cancel` follow SEP-2663 (#1102); agent-only credit confirmation read before approval (#988); r2v with a character on flow.google.com (#723); a lost video submit reply followed to its clip (#1112) | ✅ done (v0.91.0) |
| `gflow run --resume` (#934); a local `--ref` uploaded once per project (#772); unwritable output, corrupt cookie store and signed-URL errors classified (#1091, #796, #941) | ✅ done (v0.90.0) |
| Lost image replies recovered from the grid, upscale after generating, hidden picker refused (#1075, #1067, #788) | ✅ done (v0.89.1) |
| Default project, Flow model names, clearer exit-11 causes, refuse-before-billing and diagnostics privacy (#1039, #1038, #883, #974, #984, #1008, #890) | ✅ done (v0.89.0) |
| Browser proxy setting (#1036); slow-link create and lost-reply writes no longer report false failures (#1037, #992, #1035) | ✅ done (v0.88.0) |
| `gflow credits` reads the balance from flow.google.com (#795); 2K image upscale survives a lost reply (#1027) | ✅ done (v0.87.1) |
| Session checks survive labs.google's session URL answering 410 (#1023); no second billed generation after a lost submit reply (#1010) | ✅ done (v0.87.0) |
| `video extend` driven through Flow's own UI on flow.google.com, single segment, with a route guard on the billed request (#991); t2i/t2v on the agent-only composer (#989); `auth renew` / `credits --refresh` (#982) | ✅ done (v0.86.0) |
| `@Character` mentions on flow.google.com images attach the Flow character by exact picker title, verified as an entity chip, with an exact-set submit guard (#723, #979); multi-prompt `t2i --project-name` titles its project (#975) | ✅ done (v0.85.0) |
| `gflow run --project` (#970) and multi-prompt `gflow image t2i --project` (#971) generate into an existing Flow project and create none | ✅ done (v0.84.0) |
| `--duration` binds in a non-English Flow UI (#963), a notice-only cookie bar is acknowledged, image upscale clicks through locators (#957), and `auth status` probes with the profile's own channel (#962) | ✅ done (v0.83.2) |
| The default image model (`nano2`) runs Nano Banana 2.1 on flow.google.com — the submit guard accepts its `BELUGA` token (#958) | ✅ done (v0.83.1) |
| Billed video runs on flow.google.com download again — the generation record is found without its `"CAE"` marker, picked by id from multi-record replies, recovered from `as29s` only (#948); image and video upscale ported to flow.google.com with MCP twins (#922) | ✅ done (v0.83.0) |
| A reCAPTCHA mint failure, a busy catalog and a missing video workflow id stop misreporting what happened (#915, #900, #898) | ✅ done (v0.82.1) |
| A run config row generates from an earlier row's image or a local file, referenced in place with no re-upload (#913); `gflow run` successes recorded with lineage; refs were silently dropped since v0.52.0 (fixed, record corrected) | ✅ done (v0.82.0) |
| The generation browser opens off-screen, placeable via `GFLOW_CLI_BROWSER_WINDOW_POSITION`, measured unchanged for image and video (#923); a write-denied profile raises `ProfileAccessError` instead of posing as lock contention (#919); `urllib3` CVE lock (#920) | ✅ done (v0.81.0) |
| An unported image form is refused by name instead of crashing a `gflow run` batch with a misleading `RecaptchaError` — the browser transport stops pre-minting a token it never read (#891); a lost transfer is recorded as a generated clip with a visible `STATUS` (#896); `--resolution` and `nano2-lite` (#787); flow.google.com refusals read from the wire (#909); `auth login` stops on the `/about` identity re-check (#902); `oauthlib`/`pyjwt` CVE locks | ✅ done (v0.80.0) |
| A finished, billed clip is no longer discarded when its download hits a transient connection reset, at all three download sites including the recovery command's own; and the failure that survives is typed rather than `Unexpected error` — naming the clip and the free way to fetch it, on the CLI and through both MCP doors (#895) | ✅ done (v0.79.1) |
| A billed generation whose download failed can be fetched back for free instead of paid for twice — `gflow data download`, video only (#865/#871, image gap #877); and two error paths stop asserting what nothing measured: aisandbox auth failures stop blaming a SAPISID cookie no such route reads (#803), and the migrated host stops echoing the requested model back as though Flow had confirmed it (#789). CI runs e2e tests for the first time — five hermetic, route-intercepted files that had been excluded from every run | ✅ done (v0.79.0) |
| A clean Windows install can run at all — `colorama` declared, so `ConsoleRenderer` stops aborting every interactive command before any subcommand body (#846); the sign-in window closes itself on a migrated account and a completed login stops being discarded unread as exit 12 (#849); `gflow update` detects a half-replaced install (#848); the migrated-host address scan goes linear (#852) | ✅ done (v0.77.1) |
| An account with no Flow access is told so instead of being shown a selector-drift error and asked to file a bug — exit 39, read from the rendered unavailable screen rather than a URL or a status code (#833); the containerised sign-in works on Windows and pins its own version (#830); an MCP agent's `project_name` is finally consumed, found by a new AST gate on the MCP→worker payload keys (#628); the Official MCP Registry publishes itself on release via OIDC (#829) | ✅ done (v0.76.0) |
| Every local file the migrated driver uploads is run-unique, so a re-run stops binding a stale look-alike, and the Frames picker is confirmed when it does not commit on the pick — covering `video i2v`, `video r2v` and `image i2i` alike (#792); `gflow credits` stops sending migrated accounts into a re-login loop at the raise site they actually hit (#795); an agent-only `flow.google.com` composer exits 25 `retryable: false` instead of 23 (#799) | ✅ done (v0.74.0) |
| Four error paths stop lying about what went wrong: a click that never lands reports the actionability condition that failed instead of a bare timeout (#776), a known Flow landing is named rather than blamed on the selector (#756), Google's auth URLs are stripped from error messages (#777), and the post-migration account chooser auto-selects instead of stalling (#763/#764) | ✅ done (v0.73.0) |
| Google's `glue` consent bar no longer blocks the migrated composer: it is cleared before the driver's first click, rejecting rather than accepting, and a bar that will not go is named as `div.glue-cookie-notification-bar` instead of `span` (#780) | ✅ done (v0.73.1) |
| Incident bundles from a migrated-host failure stop arriving blank — the composer's `about:blank` park ran before the capture, so every failure shipped `div = 0` and a white screenshot (#792); a missing browser-strategy marker and a token-less labs session stop being reported as network and SAPISID faults (#796, #795) | ✅ done (v0.73.2) |
| `gflow auth login` closes the sign-in browser itself, on a measured retraction — G12 blocks `navigator.webdriver`, not bundled Chromium (#767); `gflow image t2i`/local-file `i2i` driven on the migrated host (#692) | ✅ done (v0.72.0) |
| Two migrated-host error paths stop blaming the wrong thing: Flow's agent mode (three distinct outcomes, not one message) and its one-time upload-terms dialog (#749/#752, #719 shape A) | ✅ done (v0.71.1) |
| `gflow character create --voice` verified end to end for the first time; a credit shortfall reports exit 37; migrated-host incident bundles report their ligatures (the DOM dump had queried `i.google-symbols` only) | ✅ done (v0.71.0) |
| `gflow character create` driven on the migrated `flow.google.com` host; `--model` made deterministic by chip read-back; spike promoted to Phase 0 of the workflow | ✅ done (v0.70.0) |
| Read-only credit balance in the CLI and MCP (`gflow credits user` / `list`, `gflow_get_credits`) over a browser-free HTTP path; image-to-video from a local start frame on the migrated `flow.google.com` host (#639 slice 1) | ✅ done (v0.69.0) |
| `gflow update` self-update through the installing manager (uv tool / pipx / pip), venv-verified outcome; the update notice as a stderr banner; CONTRIBUTING routes contributors and agents through the AGENTS.md lifecycle | ✅ done (v0.68.0) |
| Flow's migrated `flow.google.com` host driven for text-to-video; the default host for what it can serve (`GFLOW_CLI_FLOW_HOST`) | ✅ done (v0.67.0) |
| Migrated-origin runs fail fast and keep their learned locale (v0.66.1's fast-fail never fired in the field; corrected in v0.66.2) | ✅ done (v0.66.2) |
| Flow `flow.google.com` migration named as its own failure class (exit 36; retryable in v0.66.0, non-retryable since 2026-09-04) | ✅ done (v0.66.0) |
| Repo scaffold, CI, license, README, disclaimer | ✅ done |
| Auth login flow (one-time browser capture) | ✅ done |
| Video: `t2v` / `i2v` / `batch` (Veo 3.1) | ✅ done (v0.2.0a1) |
| Image generation (T2I/I2I, 1–4 per call, 5 ratios, 3 models) | ✅ done (v0.3.0a1) |
| End-to-end smoke test against live Flow | ✅ done |
| First public alpha release on PyPI | ✅ done (v0.2.0a1) |
| Batch concurrency / per-worker Page pool (`GFLOW_CLI_CONCURRENCY=N`) | ✅ done (v0.4.0a2) |
| Typed errors (RFC 9457 Problem Details) + per-class exit codes 3–7 | ✅ done (v0.4.0a2) |
| Retry / backoff + reCAPTCHA re-mint inside the retry loop | ✅ done (v0.4.0a2) |
| Structured logs (`structlog`, JSON on pipe) | ✅ done (v0.4.0a2) |
| Pluggable image transport + `ui_automation` default strategy | ✅ done (v0.5.0a1) |
| `gflow run --config <file>` sequential JSON batches | ✅ done (v0.5.0a1) |
| `examples/` directory with runnable single-image + batch scripts | ✅ done (v0.5.0a1) |
| Shell multi-prompt `gflow image t2i` (`PROMPT...`, `--prompts-file`, `--stdin`) | ✅ done (v0.6.0a1) |
| Downstream-worker ergonomics (`out_dir`, `health_check()`, optional `project_id`, `BrowserSessionClosedError`) | ✅ done (v0.7.0) |
| Signed-tag release verification + first stable (`v0.7.0`) | ✅ done (v0.7.0) |
| `gflow video t2v` restored on `ui_automation` with first-class video download | ✅ done (v0.7.0 unreleased → v0.8.0) |
| Image/video mode-switch symmetry + live verify on ffroliva (PR #40) | ✅ done (v0.8.0) |
| README + AGENTS.md + llms.txt refresh, docs governance | ✅ done (v0.8.1) |
| `gflow video t2v` model picker (5 Veo models) + `--duration` / `--count` | ✅ done (v0.9.1) |
| `gflow video i2v` (start + optional end frame) on `ui_automation` | ✅ done (v0.9.1) |
| `gflow video r2v` (reference-to-video, model-aware ref cap omni≤7 / veo≤3) | ✅ done (v0.9.1) |
| `gflow image t2i/i2i --model` actually selects the model (was a no-op) | ✅ done (v0.9.0) |
| Local SQLite catalog (data layer) recording every project / image / video / operation | ✅ done (v0.9.0) |
| `gflow data list {projects,images,videos,profiles}` read CLI over the catalog | ✅ done (v0.9.0) |
| `ROADMAP.md` published (themed milestones through v1.0) | ✅ done (v0.9.0) |
| Locale-agnostic media-dialog upload selectors (fixes non-English Chrome profiles) | ✅ done (v0.9.0) |
| Wheel-build fix (removed redundant `force-include` causing duplicate ZIP entries) | ✅ done (v0.9.0 hotfix, PR #74) |
| `--json` machine-readable output across `image t2i/i2i`, `video t2v/i2v/r2v`, `auth list` + `gflow models` catalog | ✅ done (v0.10.0) |
| Per-model reference-image caps for `i2i` / `r2v` (Veo 3.1 Quality rejects R2V) | ✅ done (v0.10.0) |
| Google-account identity persisted per profile + auto-rename of first-run `default` (issue #92) | ✅ done (v0.10.0) |
| External cloud storage (S3 / MinIO / GCS) via `GFLOW_CLI_STORAGE_URI` | ✅ done (v0.10.0) |
| `gflow data prune` + aggregated asset listing (`--all-copies`) + cross-profile count fixes (#111, #113) | ✅ done (v0.10.0) |
| Layered cost-stratified e2e test strategy (`e2e_auth`/`e2e_image`/`e2e_video`/`e2e_batch`/`e2e_data`/`smoke`) | ✅ done (v0.10.0) |
| `gflow video i2v` routes to the Veo i2v endpoint (no silent T2V fallback) + `veo-lite` default (issue #125) | ✅ done (v0.11.0) |
| Create-project generation works under Flow's "Agent" composer mode | ✅ done (v0.11.0) |
| Image-model selection hardened for non-English Flow UIs (selector cascade, #94) | ✅ done (v0.11.0) |
| `gflow character rm` — free character deletion (#150) | ✅ done (v0.13.0) |
| Align I2V CLI flags with Flow UI Labels (`--initial-frame`) (#122) | ✅ done (v0.13.0) |
| In-project governance (ruff T20, materiality Classifier) | ✅ done (v0.13.0) |
| `gflow movie` — multi-scene, character-consistent video from a TOML manifest (entity reuse, resumable, handoff manifest) | ✅ done (v0.14.0) |
| `gflow image t2i/i2i` — reference locked CHARACTER entities (`--reference-entity`) + `--project` for character-consistent stills | ✅ done (v0.15.0) |
| `gflow character` — reusable Flow Character entities (`create`/`list`/`show`/`voices`), persist-before-spend saga (#145) | ✅ done (v0.12.0) |
| `gflow scene` — Add Clip / Scenes compose + credit-free server-side extended video (`runVideoFxConcatenation`) | ✅ done (v0.12.0) |
| `gflow video chain` — last-frame I2V chaining from a JSONL manifest (`--dry-run`/`--max-links`/`--resume-from`) | ✅ done (v0.12.0) |
| `gflow video extend` — chained server-side Veo continuations past the 8s ceiling (tier-resolved model, whole-run balance pre-flight, resumable) | ✅ done (v0.63.0) |
| `i2v --model omni-flash --end-frame` — first+last interpolation on Omni 1.1 Flash; static capability table replaced by a post-submit route check that fails a dropped end frame (#626) | ✅ done (v0.64.0) |
| Create-project generation works under Flow's Agent docked chat panel | ✅ done (v0.12.0) |
| Video status poll raises `AuthExpiredError` (exit 3) on mid-workflow 401 (#156) + Docker `/dev/shm` hardening | ✅ done (v0.15.1) |
| Locale-free resource-picker include selectors — entity attach works on every account language (#170) | ✅ done (v0.16.0) |
| `gflow image upscale <mediaId> --scale 2k\|4k` — credit-free download-menu upscale, 4K Ultra-gated (#171) | ✅ done (v0.16.0) |
| Cookie-store session verification fast path (`verify_flow_profile`, PR #168) + Playwright fallback | ✅ done (v0.17.0) |
| Entity-attach exit-7 remediation hint + `entity_attach_context` drift telemetry (#174 interim) | ✅ done (v0.17.0) |
| Agentic-UI exit-23 `UiSelectorDriftError` + `out_dir` wiring (#183) | ✅ done (v0.18.0) |
| Patchright opt-in browser engine (`GFLOW_CLI_BROWSER_ENGINE=patchright`) | ✅ done (v0.19.0) |
| Aspect-ratio overrides under Agentic & Classic cohorts + `GFLOW_CLI_PREFER_CLASSIC` (#193) | ✅ done (v0.20.0 / v0.20.1) |
| MCP server (`gflow mcp run` stdio + `gflow serve` HTTP/SSE) + daemon/queue scaffolding | ✅ done (v0.21.0) |
| Tools framework: `gflow tools` group + `--tool` + `creative-director` + "My Tools" + MCP parity | ✅ done (v0.22.0) |
| MCP generation wired to FlowWorker (tool→queue→download→record) + `tools` applied + i2v/r2v boundary validation | ✅ done (v0.23.0) |
| macOS generation 401 fixed — `/fx` cookie-path read + headed-context seed (#222/#230) | ✅ done (v0.23.0) |
| `--project <id>` on `video t2v/i2v/r2v` + MCP `project` parameter (#233/#234/#235) | ✅ done (v0.24.0) |
| `video i2v` from a generated image's UUID (#237) + home-`.env` matrix (#240) + silent-failure guards | ✅ done (v0.25.0) |
| `image i2i` references a generated image by UUID — select in place, no duplicate upload + `display_name` capture | ✅ done (v0.26.0) |
| `movie.toml` `[style]` block with named variants + prompt-aware resume (`style_hash`) (#239) | ✅ done (v0.27.0) |
| Agent instructions (`-i`/`--instruction`) steer agentic generation — conversational directive + brief master switch (PR #263) | ✅ done (v0.28.0) |
| Persistent `gflow instructions` CRUD + `movie.toml` instructions brief-sync + `gflow_instructions_*` MCP tools + CI-enforced MCP↔CLI parity (#192) | ✅ done (v0.29.0) |
| Diagnostic tooling (`GFLOW_CLI_HAR_PATH` + `GFLOW_CLI_DEBUG_TRACEBACK`) + reference-entity-smuggling fix (#312/#316) | ✅ done (v0.36.0) |
| Viewports 1920×1080 + agentic count enforcement + FIPS-safe SAPISIDHASH (#313/#315/#329) | ✅ done (v0.37.0) |
| Robust `aria-pressed` agentic↔classic mode control (#332) + i2i ref dedup via picker filename search (#314) | ✅ done (v0.38.0) |
| Agentic-pin recovery: opt-in reload after a real Agent-toggle click (#338) | ✅ done (v0.38.1) |
| Failed generations persisted to the local catalog + `gflow data list errors` (#341) | ✅ done (v0.39.0) |
| Prompt `@`-mention resolution for asset tagging (#344) | ✅ done (v0.40.0) |
| Production-readiness hardening: queue safety, profile lease, cancellation-safe teardown (#357) | ✅ done (v0.41.0) |
| Content-safety `ContentPolicyError` classification + Antigravity coding agent (#359/#360/#361) | ✅ done (v0.42.0) |
| Private incident diagnostics (`GFLOW_CLI_INCIDENT_CAPTURE`) | ✅ done (v0.43.0) |
| Dual-side project naming & management (`gflow project` family, `--project-name`/`--project-title`) (#381) | ✅ done (v0.44.0) |
| `--ref` catalog-backed upload fallback + character-entity binding fixes (#393/#395) | ✅ done (v0.45.0) |
| Prompt tools on any OpenAI-compatible endpoint (`GFLOW_CLI_LLM_*`) (#387) | ✅ done (v0.46.0) |
| Classic count-setter: digit-keyed tab selection + typed drift error (#404) | ✅ done (v0.46.1) |
| Predictable output paths: `-o`/`--output` on `t2i`/`i2i`/`t2v`/`i2v` (#411; MCP + cloud follow-ups #414/#415) | ✅ done (v0.48.0) |
| Manifest-driven video batch runner on `ui_automation` | ❌ removed — never worked end-to-end, shipped as a nonfunctional stub; see v0.41.0 changelog. For multi-clip video, loop `gflow video t2v`/`i2v` from the shell; `gflow image batch` remains supported for images. |
| Persistence layer (stay-mounted batch sessions across project boundaries) | ⏳ Phase B |
| Provider abstraction for official Veo 3.1 API | ⏳ planned |
| Signed-tag CI verification automation (no manual signing in CI yet) | ⏳ planned |

## What's new in each release

For per-release deltas see [CHANGELOG.md](../CHANGELOG.md). Per-release evidence files (live verification, screenshots, smoke logs) live under `docs/LIVE_VERIFICATION_*.md`.

## Lifecycle policy

- **Beta (`0.x.y`)** — current. Every release since v0.54.0 is live-verified against Google Flow; APIs may still change between minor versions; breaking changes are noted in the changelog.
- **`1.0.0`** — stable surface. Breaking changes require MAJOR bump + migration notes.
- **Patch releases** — bug fixes, doc refreshes (like v0.8.1), and other backward-compatible changes.

See [RELEASE.md](../RELEASE.md) for the full release protocol and the prerelease vs full-release policy.

