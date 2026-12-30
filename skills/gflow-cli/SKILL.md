---
name: gflow-cli
version: "1.2"
skillopt_epoch: 0
description: Use when the user wants to drive Google Flow (Veo image-to-video, Veo text-to-video, Imagen / Nano Banana image generation) or create local speech narration from the terminal. The CLI is `gflow` (or `flow`); install with `uv tool install gflow-cli` or run ad-hoc with `uvx --from gflow-cli gflow ...`. Flow commands run in real Chrome; for measured request shapes it starts headless only to mint the reCAPTCHA token and sends the request over direct HTTP, and the other surfaces drive the Flow web UI headed; audio narration uses an external TTS provider and needs no Flow account.
optimization_notes: |
  Known weak spots for the SkillOpt training loop (targets for epoch 1+):
  - Wrong subcommand: agents emit 'gflow video create' instead of 'gflow video t2v', 'gflow video i2v' or 'gflow video generate'
  - Output flag confusion: '--out-file' takes a FILE path (single asset); '-o/--output' selects output format (json|table|id); '--out' (image) / '--out-dir' (video) take a DIRECTORY
  - Prerequisite gap: Playwright Chromium install step skipped on fresh machines
  - Profile parallelism anti-pattern: two generations launched on the same profile in parallel (crashes Chromium)
  - Browser setting confusion: agents toggle the deprecated GFLOW_CLI_HEADLESS to fix a refusal; the setting is GFLOW_CLI_BROWSER_VISIBILITY (default auto: headless mint), and a refused submit is already retried once from a fresh headless browser
  - UUID reuse: agents call 'gflow image upload' again for an already-uploaded UUID instead of passing it directly to --ref
  - Model alias confusion: '--model imagen' / '--model quality' instead of '--model nano3' / '--model nano2'
  - Auth recovery: agents suggest 'gflow auth refresh' / 'gflow auth reset' which do not exist; an expired session is renewed with 'gflow auth renew' (headless, no sign-in), and a revoked one needs 'gflow auth login'
---

# gflow-cli skill

`gflow-cli` is a Python CLI that drives [Google Flow](https://labs.google/fx/tools/flow) — Veo (T2V/I2V) and Imagen / Nano Banana — from the terminal, built for automation: agents generate on the user's own Flow account predictably and spend its credits along an accountable path. For measured request shapes it starts Chrome headless only to mint the reCAPTCHA token and sends the request over direct HTTP; the remaining surfaces drive Flow's web UI through Playwright, headless where measured and headed otherwise. Every generation result reports `route` (`direct` / `ui`), `visibility` (`headless` / `headed`) and `retried`; `GFLOW_CLI_TRANSPORT=ui_automation` is the kill switch that sends every request through the UI. Per-command list: [`docs/BROWSER_MODES.md`](https://github.com/ffroliva/gflow-cli/blob/main/docs/BROWSER_MODES.md). Source: <https://github.com/ffroliva/gflow-cli>. Canonical command reference: [`docs/USAGE.md`](https://github.com/ffroliva/gflow-cli/blob/main/docs/USAGE.md).

## When to invoke this skill

The user wants to:

- Generate one or many Veo videos from text prompts (T2V) or from initial frame + motion prompt (I2V)
- Generate one or many Imagen / Nano Banana images from text (T2I) or from prompt + reference images (I2I)
- Build a batch pipeline for video generations
- Create a reusable, project-scoped Flow **Character** (a named subject with reference images, optional voice + personality) for consistent subjects across generations (`gflow character`)
- Compose ordered clips into a **scene** and optionally render a credit-free server-side extended video (`gflow scene`)
- Stitch a multi-clip story where each clip is seeded by the previous clip's last frame (`gflow video chain`)
- Create a local narration track with Edge TTS, Gemini TTS or ElevenLabs (`gflow voice tts`; ElevenLabs spends the user's own credits, so ask before running it)
- Use their Flow credits via script instead of clicking through the UI
- Automate Flow inside a content pipeline, AI video production stack, or research project

**Do NOT use this skill** when:

- The user wants production-grade reliability with SLAs — recommend the [official Gen AI SDK](https://github.com/googleapis/python-genai) instead.
- The user asks for sung music or a full song with lyrics — wrong tool. Speech from text is `gflow voice tts`; sound effects and Flow Music instrumentals from a TOML plan are `gflow audio generate` (ElevenLabs with `ELEVENLABS_API_KEY`, `source = "flow-music"` after `gflow auth login --music`, or the free `source = "openverse"`, a search for a CC0 or CC BY library recording; the paid ones are billed by the provider, not Veo credits).

## Prerequisites

Before any gflow-cli invocation, verify:

1. **Python 3.11 to 3.14** is available (`python --version`).
2. **uv** is installed (`uv --version`). If not, install: `curl -LsSf https://astral.sh/uv/install.sh | sh` (or Windows equivalent from <https://docs.astral.sh/uv/>).
3. **gflow-cli** is installed OR available via uvx:
   - Quick: `uvx --from gflow-cli gflow --help` (no install)
   - Persistent: `uv tool install gflow-cli && gflow --help`
4. **Playwright Chromium** has been downloaded once: `uvx --from gflow-cli playwright install chromium` (~150 MB), for Flow commands. `gflow voice tts` does not need Chromium.
5. **A signed-in profile** exists for Flow commands: `gflow auth status` should print `Flow session verified` and exit 0 (it probes the live session, with no credits, and may open a short-lived headless browser; exit 1 means dead or missing session). If not, run `gflow auth login` and walk the user through the one-time browser sign-in. `gflow voice tts` does not need a Flow profile or account.
6. **The user has Flow access** — any Google account with Flow rolled out works. If `gflow image upload` returns 403, missing Flow access is the cause.

## Core commands

```bash
# Auth (one-time)
gflow auth login                                          # opens Chromium, user signs in
gflow auth open [--profile NAME]                          # a person only, in a terminal: opens an existing profile without auto-closing
gflow auth status                                         # confirms session
gflow auth renew [--profile NAME | --all] [--json]        # headless cookie refresh, no re-login
gflow auth                                                # bare: list profiles or trigger first login
gflow auth logout                                         # delete a saved session

# Veo video-credit balance (read-only; image models use separate daily quotas).
# Reads the balance Flow itself shows: directly (no browser) when the saved session is accepted,
# otherwise in the profile's browser. GFLOW_CLI_WIRE_READS=0 always uses the browser; the
# direct read is also off by default on macOS and skipped while any proxy is configured.
# Exit 4/6 = Flow is throttling the account (429/503): wait, do not retry in a loop.
# (Under the opt-in GFLOW_CLI_EXIT_CODES=2 these are 40/42; see docs/ERRORS.md.)
# Exit 3 = sign-in page (fix: --refresh); 31 = /about or no balance reply (NOT an auth
# problem, do not loop on login); 11 = profile in use; 7 = unrecognised reply. Tier fields are null.
gflow credits user [--profile NAME] [--refresh] [--json]
gflow credits list [--refresh] [--json]                   # all saved profiles; --refresh renews signed-out sessions

# What this gflow can drive (no call to Flow; yes/no/partial/unknown per key, notes on partial).
# cancel.server is "no": a submitted generation runs and may still be charged. idempotent_submit is "partial": MCP only (idempotency_key).
# MCP twin: resources capabilities://self and capabilities://self/{profile} (same document; generation is "no" on a no-spend server). Keys: docs/CAPABILITIES.md
gflow capabilities [--profile NAME] [--json]

# One key per generation request, however it is spelled; runs nothing. Compare keys before retrying on another profile.
# Equal keys = equal commands, not equal state: the key cannot see what Flow or the project decides at run time (an option not
# given, a same-name project asset, enabled instruction cards, a clip changed in place, the last clip for extend). Different keys
# prove nothing, and a key does not mean the command would run. The project is not in the key: with a media id, entity id or name, or
# @Name, compare the project too. --tool exits 2 (an LLM rewrites the prompt). Not an idempotency token: a second submit is
# charged again, so after `charged: maybe` check the project in Flow first, whatever the key says.
gflow request-key [-o json|id] -- video i2v hero.png "slow pan left"

# Catalog aliases
gflow generations list images --json                      # gflow data list images (also videos)
gflow generations show MEDIA_ID                           # gflow data media
gflow data media MEDIA_ID --check -o json                 # Flow status: generated, running, failed, or not found
gflow data media MEDIA_ID --json                        # original and submitted prompt, each --tool step (local; MCP gflow_show_media)
gflow download MEDIA_ID --out DIR                         # gflow data download (video)
gflow generations purge --dry-run                          # preview gflow data prune

# Image generation (Imagen / Nano Banana)
gflow setup [--non-interactive]                           # guided sign-in and MCP client setup; --non-interactive = diagnostics only
gflow collection list|create|move|rename|delete ... --project ID [--json]  # Flow folders, 0 credits; name one by UUID or full path; delete needs --yes; local files follow
gflow image upload <path> [--project ID] [--collection ID_OR_PATH] [--json]  # → media id (both Flow hosts)
gflow image t2i "<prompt>" [--model {nano2|nano2-lite|nano3}] \
                            [--aspect {9:16|16:9|1:1|4:3|3:4|8:1|4:1|21:9|3:2|5:4|1:8|1:4|2:3|4:5}] \
                            [-n 1..4] [--out DIR] [--collection ID_OR_PATH] [--resolution {1k|2k}]   # resolution: nano3 only, UI route, #1985
gflow image i2i "<prompt>" --ref PATH_OR_UUID [--ref ...] [...same as t2i]
# --provider gemini (t2i, i2i and generate only; default flow): Google's paid Gemini API, billed to
# GFLOW_CLI_GEMINI_MEDIA_API_KEY, not Flow credits; ask before using it. One prompt, no Flow-only
# options. Exit 80 = some images billed and saved: follow the hint (missing ones only, or check
# the key's usage when the failed call may have been billed). `gflow docs usage`.
gflow image generate "<prompt>" [--ref ...] [...]               # bridge: no --ref -> t2i, --ref -> i2i (#1193); --json adds "mode"
gflow image upscale <mediaId> --scale {2k|4k|8k} [--project ID] [--out DIR] [--json]  # 4K/8K are Ultra-only
gflow image layers <path|media-UUID> [--prompt "..."] [--project ID] [--out-dir DIR] [--json]  # Nano Banana 3 Image Extract (b7qELb): background + transparent RGBA PNG layers, flow.google.com paid plan, 0 Veo credits
gflow image svg "<prompt>" [--aspect ...] [--image <path|UUID>] [--ref <path|UUID> ...] [--embed] [--project ID] [--out-dir DIR] [--json]  # Nano Banana 3 SVG Editor (NY6MHc): layered SVG (<g> + <text> + RGBA PNGs, <=14 inputs), 0 Veo credits
gflow image pptx <svg>... --out-file <deck.pptx> [--json]  # local, credit-free: layered SVGs -> editable PowerPoint (text boxes, native shapes, pictures; one slide per SVG; needs the [pptx] extra; MCP twin gflow_svg_to_pptx)
gflow image batch <manifest.tsv|manifest.json> [-n 1..4] [--aspect ...] [--out DIR]  # shared project, up to 5 prompts; refuses any row ref (exit 11, like any manifest error)
gflow run --config <batch.json> [--project ID]            # JSON image batch; a row's "ref" may be "batch:N" (an earlier
                                                          # row's image, in place, no upload) or a local file (uploaded once);
                                                          # --project (or "project" in the config) reuses an existing project
gflow run --config <batch.json> --project ID --resume     # skip rows already on disk + in the catalog (#934)
# For accounts Flow serves flow.google.com (#639), t2i, i2i, and upscale are ported (a project is
# created when --project is omitted, #864): i2i accepts local --ref files (launching headed under
# auto except one nano2 file in an existing project on an otherwise direct request, #1554),
# or a captioned image UUID catalogued in the same --project
# (referenced in place, #995; with nano3 at count 1, 1 or 2 distinct captioned same-project UUIDs
# also route over direct HTTP across the five classic aspects), and all 14 aspects (the five
# classic aspects are measured for direct HTTP; nine dropdown-only ratios use Flow's UI, #1967).
# Images take a character by name (@Name, or --reference-entity with --reference-entity-name; #723).
# Cross-project, uncatalogued, or uncaptioned --ref UUIDs can only go by id over direct HTTP at
# measured shapes, never with --thinking-level or --resolution (#933/#1906/#1922/#2111/#2142:
# nano2 1 ref across the five classic aspects at count 1-4 or 2-4 distinct captioned at 9:16
# count 1; nano3 1 ref at 9:16 or 2-5 distinct captioned at 3:4, count 1; nano2-lite 1 ref at 9:16
# count 1; uncaptioned in-project 1 ref only: nano2 five classic aspects count 1-4, nano3/nano2-lite
# 9:16 count 1); other cross-project or uncaptioned UUID shapes, an entity id without a name, image
# batch, and characters on t2v/i2v are refused there (exit 36); video r2v takes local --ref files
# and/or --reference-entity with --reference-entity-name, and a character alone is enough (#723, #1213).
# `gflow video extend` runs there one segment per call (accepts a Flow media UUID with
# --project or a local video file with auto-created project, optional --duration 3..10,
# up to 3 --ref images, and --max-credits pre-submit quote enforcement); -n > 1,
# --scene/--resume-from, --seed and an --aspect other than the source clip's exit 36.
# An agent-only composer (#799) is different: t2i and t2v only;
# i2i, i2v, r2v and character references exit 36 there, after up to
# three free page reloads in case Flow serves the classic composer (#1142).

# A run without --project creates a new Flow project, unless GFLOW_CLI_PROJECT=<id> is set
# (#1039): t2i/i2i/t2v/i2v/r2v, `gflow run` and the MCP generate tools then use that
# project. Set it once when looping, instead of leaving one project per call.

# Video generation (Veo 3.1)
gflow video t2v "<prompt>" [--project ID] [--model ...] [--duration 3..15] [--resolution 360p|720p] [--out-dir DIR] [--aspect ...]  # --resolution: Omni models only; without --project a project is created first, on either host (#864); durations: 4/6/8 Veo, 3-15 omni-1.2-flash
# Flow has retired omni-flash, veo-fast, veo-quality, nano-pro and image4: gflow refuses them before submit (exit 11, charged: no) and names the replacement (veo-lite or omni-1.2; nano3; nano2). nano-pro still works with --provider gemini
gflow video i2v --initial-frame <image|media-UUID> "<prompt>" [--end-frame <image>] [--out-dir DIR] [...same as t2v]  # UUID = in-project asset, no re-upload (#287; pair with --project); --end-frame caps omni-1.2-flash at 10s
gflow video generate "<prompt>" [--initial-frame F | --ref IMG | --reference-entity ID] [...]  # bridge: none -> t2v, frame -> i2v, --ref or --reference-entity -> r2v; frame AND --ref = exit 2 (#1193); a video clip in --ref = exit 2, use video edit (#1540)
gflow video edit <file|media-UUID> "<prompt>" [--ref IMG ...] [--model omni-1.2] [--aspect 9:16|16:9] [--resolution 360p|720p] [--count 1..4] [--max-credits N] [--project ID] [--json]  # flow.google.com V2V edit (jIps6), 0-5 --ref & --count 1-4 (local file only); MCP: gflow_edit_video
gflow video upscale <mediaId> [--scale {4k|1080p|720p|270p}] [--project ID] [--out DIR] [--json]  # 4k = Ultra 2160p (spends credits), 1080p = Full HD, 720p = original, 270p = GIF; an explicit scale Flow does not list exits 22; no --scale = 1080p, else 720p, else the 270p GIF (never 4k)
gflow video seam CLIP_A CLIP_B --overlap SECONDS [--max-score FLOAT] [--sample-fps FLOAT] [--json]  # local cut times, 0 credits, [chain] extra, MCP gflow_video_seam
gflow video assemble <clip|catalog-id>... --out-file <path.mp4> [--music FILE] [--voiceover FILE] [--clip-volume 0..1] [--music-volume 0..1] [--voiceover-volume 0..1] [--duck|--no-duck]  # local, credit-free, needs gflow-cli[chain]; normalizes to first clip's size and frame rate
gflow video transcribe <file|media-UUID> [--out-file FILE.srt] [--language CODE] [--json]  # configured Whisper-compatible endpoint; no Flow credits
gflow video captions <file|media-UUID> [--srt FILE.srt] [--out-file FILE.mp4] [--position bottom|top|middle] [--margin PX] [--font-size PX] [--box-opacity 0..1] [--json]  # local PyAV/Pillow burn-in (gflow-cli[chain]); auto-transcribes when --srt omitted; no Flow credits
gflow media trash <media-UUID|asset-id> [--project ID] --yes [--json]  # moves a generated item to Flow's Trash; 0 credits; MCP: gflow_media_trash(confirm=true)
gflow media restore <media-UUID|asset-id> [--project ID] [--json]      # brings it back; 0 credits; MCP: gflow_media_restore
# `gflow video` has no `batch` subcommand — that stub never worked and was
# removed. For multi-clip runs, loop `gflow video t2v`/`i2v` from the shell.
gflow video chain <manifest.jsonl> [--out-dir DIR] [--dry-run] \
                  [--max-links N] [--resume-from N]   # last-frame I2V chaining; veo models only
                  # --out-file out/clip.mp4 writes link i to out/clip_<i>.mp4 (#1293)

# Audio narration (no Flow account/browser/credits; text is sent to the selected provider)
gflow voice tts "A clear voice speaks." --out-file voice.mp3 [--voice ID] [--timings]                          # Edge: MP3; --timings adds voice.mp3.words.json (Edge, ElevenLabs)
gflow voice tts "A clear voice speaks." --out-file voice.wav --provider gemini [--voice ID]                    # Gemini: WAV
gflow voice tts "A clear voice speaks." --out-file voice.mp3 --provider elevenlabs --voice ID --max-credits N  # ElevenLabs: MP3
# Edge is keyless (`gflow-cli[tts]`); Gemini needs GFLOW_CLI_GEMINI_TTS_API_KEY; ElevenLabs needs ELEVENLABS_API_KEY and --max-credits.
# Edge uses Microsoft's unofficial Read Aloud endpoint; Gemini and ElevenLabs reject custom --rate/--pitch.

# Characters (reusable, project-scoped subjects)
gflow character create --project <id> --name "<name>" --face-prompt "<prompt>" \
                       [--body-prompt "<prompt>"] [--voice <id>] [--personality "<text>"] \
                       [--model nano2]
gflow character create --project <id> --name "<name>" --image <face.png> [--body-image <body.png>] [--voice <name>] [--personality "<text>"]
                       # from your own images, flow.google.com; generates nothing (FREE); MCP: gflow_character_create
                       # a failure after the portrait upload is not retryable: run `character list` before re-running
gflow character list --project <id>
gflow character show <character-id> --project <id>
gflow character rm --project <id> (--id <character-id> | --name "<name>") [--yes]   # FREE; flow.google.com moves it to Trash (#1445)
gflow character voices                                    # list the Gemini voice catalog

# Scenes (Add Clip / compose ordered clips)
gflow scene create --project <id> <clip-id> [<clip-id> ...] \
                   [--out-file extended.mp4]               # --out-file = credit-free server-side concat
gflow scene show <scene-id> --project <id>

# Agent instructions (project brief cards, credits-free setup) — --project is REQUIRED
gflow instructions add TITLE --text TEXT [--ref REF]... --project ID [--disabled]
gflow instructions list --project ID [--json]
gflow instructions enable (TITLE | --id ID) --project ID
gflow instructions disable (TITLE | --id ID) --project ID
gflow instructions rm (TITLE | --id ID) --project ID
gflow instructions apply FILE --project ID                # declarative full-sync (TOML/JSON)
gflow instructions toggle-mode (--on | --off) --project ID # toggle master agent switch

# Discover every command, its params and whether it spends credits (stable JSON, #1203)
gflow --help --json                                       # also: gflow <group> [<cmd>] --help --json

# Keeping gflow-cli current (other commands show a banner when a newer release exists)
gflow update [--check] [-v|--verbose] [--json]                         # upgrades via uv tool / pipx / pip; source installs refused (exit 11); on Windows pip, exit 11 also when another gflow process holds a launcher (nothing changed: close it, retry); a Windows pip install at <=0.99.0 upgrades once by hand: close every gflow process, then `<venv>\Scripts\python.exe -m pip install --upgrade gflow-cli` (with any installed extras, e.g. `"gflow-cli[patchright]"`; docs/USAGE.md#gflow-update); -v streams the installer output
gflow docs [TOPIC] [--search TERM] [--json]
gflow docs overview                                       # the session-start brief: read once at the start of a session

# Reporting a failure (0 credits, no account, sends nothing)
gflow feedback [INCIDENT_ID] [--json]                     # issue draft + URL to the prefilled Bug report form from the newest incident bundle; allow-listed metadata only (flag names, never values); hand the URL to the user to review and file; MCP twin gflow_feedback
gflow logs clean [--file PATH ...] [--yes]                 # find session cookies/tokens in saved logs (dry run); --yes removes them

# Usage statistics and weekly telemetry (local counters; upload after interactive notice)
gflow data usage [--profile NAME] [--json]  # images gflow made per daily limit + est. reset (not Flow's quota)
gflow data stats [--weeks N] [--json]
gflow telemetry on
gflow telemetry off [--delete]
gflow telemetry status [--json]
gflow telemetry show

# Read and change settings in the .env files gflow loads (credit-free; MCP twin: resource gflow://config, read-only)
gflow config list [--show-origin] [--all] [--json]       # secrets masked; unknown GFLOW_* keys listed by name
gflow config get KEY [--show-origin] [--json]           # exit 1, empty stdout when no value applies; --json: exit 0, state/value/effective (null)
gflow config set KEY [VALUE] [--local] [--stdin]         # <home>/.env by default. For secrets omit VALUE or use --stdin.
gflow config unset KEY [--local]                        # also removes an unknown GFLOW_* key that list reports
gflow config path [--local]                             # --local targets the named file or ./.env for set, unset and path
gflow --env-file PATH <command>                        # this file instead of ./.env (or GFLOW_CLI_ENV_FILE); missing -> exit 11
# gflow serve reads local input files only from the output directory and GFLOW_CLI_MCP_INPUT_DIRS; any other path -> 400

# Abort a queued job (local only; MCP twin: tasks/cancel). No --profile: task ids are global
gflow cancel TASK_ID [--json]   # not yet submitted -> cancelled, exit 0, nothing charged;
                                # already submitted -> abandoned, exit 22: Flow cannot cancel it,
                                # it may still be charged (cancel.server: no)

# Settle a job whose outcome gflow lost (indeterminate / abandoned): one Flow read, 0 credits,
# no submit, no download (MCP twin: gflow_reconcile_task). Run it before generating again
gflow reconcile TASK_ID [--json]  # completed or failed -> recorded, exit 0; running or
                                # unknown -> unchanged, exit 26, may still be charged
```

Every subcommand accepts `--profile <name>` (per-subcommand, not global) to drive multiple Google accounts side-by-side.

**Credit cap:** Add `--max-credits N` to a billed video command, or set
`GFLOW_CLI_MAX_CREDITS=N` as its default. Flow's own pre-submit quote is checked; a missing
quote or one above the cap refuses with exit 45. Chain, extend and movie commands share the
same cap across submissions. Use `--no-max-credits` to ignore the environment default for a
single CLI command. MCP calls cannot clear the environment default per call. Image commands
do not use this option.

## Recipes

For character or prop sheets with filenames a film template expects, follow the [film image recipe](https://github.com/ffroliva/gflow-cli/blob/main/docs/FILM_IMAGE_RECIPE.md). It covers reference images and the actual saved image format.

### Single image (most common)

```bash
gflow image t2i "a hot air balloon over Tokyo at sunrise" --aspect 16:9
```

### Image fan-out (4 variants in parallel)

```bash
gflow image t2i "variations of a minimalist fox logo" -n 4 --aspect 1:1 --out ./logos/
```

### Image-to-image with a local reference

```bash
gflow image i2i "make it cinematic, golden hour" --ref hero.png
```

### Image-to-image with an already-uploaded asset UUID (no re-upload)

```bash
UUID=$(gflow image upload hero.png --project "$P" --json | jq -r .media_id)
gflow image i2i "stylize this asset" --ref "$UUID" --project "$P"   # same project on flow.google.com
```

### Single clip from initial frame

```bash
gflow video i2v --initial-frame ./input.png "Slow cinematic push-in, soft golden light at sunset" --out-dir outputs
```

### Batch from a directory of inputs (bash)

There is no manifest-driven video batch command — that stub never worked and
was removed. Loop `gflow video t2v`/`i2v` from the shell instead:

```bash
mkdir -p out
for img in ./inputs/*.png; do
  name=$(basename "$img" .png)
  gflow video i2v --initial-frame "$img" "Cinematic push-in" --out-dir out
done
```

```powershell
New-Item -ItemType Directory -Force -Path out | Out-Null
Get-ChildItem ./inputs/*.png | ForEach-Object {
    gflow video i2v --initial-frame $_.FullName "Cinematic push-in" --out-dir out
}
```

### Create a reusable Character for consistent subjects

```bash
# A Character is a named, project-scoped subject reused across generations.
gflow character create --project "$PROJECT_ID" --name "Joaquim" \
  --face-prompt "weathered fisherman, grey beard, kind eyes" \
  --body-prompt "tall, broad-shouldered, wearing a navy wool sweater" \
  --voice <voice-id> --model nano2
gflow character voices            # discover valid --voice ids first
gflow character list --project "$PROJECT_ID"
```

See [`docs/CHARACTER.md`](https://github.com/ffroliva/gflow-cli/blob/main/docs/CHARACTER.md) for the full domain model, wire protocol, and the crash-recoverable persist-before-spend saga.

### Compose clips into an extended video (credit-free)

```bash
# Concatenate ordered clips server-side via runVideoFxConcatenation — no local ffmpeg, no credits.
gflow scene create --project "$PROJECT_ID" "$CLIP_A" "$CLIP_B" --out-file extended.mp4
```

### Chain clips by last frame (story stitching)

```bash
# manifest.jsonl: one JSON object per line. Link 0 = t2v; later links = i2v seeded by the
# previous clip's last frame. Each link is a pending video operation; credit
# use varies by model/duration/tier — check Flow. veo models only.
gflow video chain ./story.jsonl --out-dir ./out/ --dry-run   # preview the plan first
gflow video chain ./story.jsonl --out-dir ./out/             # then run for real
```

### Sync instructions and generate (3-layer pipeline)

```bash
# 1. Discover project ID from Flow editor URL (.../project/<id>/...) or create one.
# 2. Set up the brief cards (credits-free setup).
gflow instructions apply brief.toml --project 6b714c4e-...
# 3. Generate using that project context (steers via reasoning path).
gflow image t2i "a bicycle" --project 6b714c4e-...
```

### Use as a Python library

```python
import asyncio
from pathlib import Path
from gflow_cli.api.client import FlowApiClient
from gflow_cli.paths import profile_dir

async def make_clip(image: Path, prompt: str, out: Path) -> None:
    async with FlowApiClient(profile_dir=profile_dir("default")) as client:
        project = await client.create_project(title="gflow-cli demo")
        asset = await client.upload_image(image, project.project_id)
        op = await client.generate_video(
            project_id=project.project_id,
            prompt=prompt,
            start_asset=asset,
            aspect="9:16",
        )
        # Poll op.workflow_id with client.poll_video_status(...) and
        # client.download_video(...) when status reaches succeeded.

asyncio.run(make_clip(Path("in.png"), "Push-in", Path("out.mp4")))
```

## Layered Instructions Pipeline

The `gflow-cli` supports a 3-layer pipeline for persistent generation context (Agent Mode brief cards):

1. **Layer 1 (Setup - credits-free):** Set up the project brief cards using `gflow instructions add` or `gflow instructions apply`.
2. **Layer 2 (Generate):** Run generations targeting that project with `--project <id>`. Enabled brief cards are automatically resolved and folded into the prompt via the agent's reasoning path.
3. **Layer 3 (Compose):** Scene-level composition overrides via `movie.toml` `[[scene.instructions.card]]` or `[scene.instructions] disable` blocks.

### Constraints & Rules:
- **Discover Project ID First:** Persistent cards require a real project. Discover the project ID from the Flow browser editor URL (`.../project/<id>/...`) or create one.
- **DO NOT** use the ephemeral `-i / --instruction` option for anything you want to reuse; it creates a new card every call. Prefer persistent `gflow instructions` cards.
- **Master Switch:** Ensure agent mode is toggled on (`gflow instructions toggle-mode --on`) for cards to steer output.

## Common errors and fixes

| Error | Cause | Fix |
|---|---|---|
| `No session for profile 'default'` | First run, no auth | `gflow auth login` |
| `403 Forbidden` from upload / generate | Account doesn't have Flow access | Verify in [labs.google/fx/tools/flow](https://labs.google/fx/tools/flow) |
| reCAPTCHA refuses to mint a token, or Flow refuses the submit (`PUBLIC_ERROR_UNUSUAL_ACTIVITY`) | Google bot-detection scored the page | A refused submit is not billed and is retried once from a new headless browser (no setting disables this single retry on `direct_http`, so each refused direct submit can be sent twice); if the retry is refused too, stop, wait for recovery (recovery time varies and has been measured to take hours; see `docs/ACCOUNT_SAFETY.md`), then send one small probe (optionally with `--browser-visibility headed`). For a refused `video upscale`, first check that the clip's download options in Flow offer the scale: on one account whose menu did not, every attempt was refused and no wait cleared it. With no `--scale`, a twice-refused upscale continues in the download menu at 720p or the 270p GIF only and keeps the refusal when neither is offered (#1911). With `--json`, a mint failure has `type` `…/errors/recaptcha-mint` and exits 1; re-run only when `retryable` is true |
| `Playwright Executable doesn't exist` | Chromium not downloaded | `uvx --from gflow-cli playwright install chromium` |
| Generations all fail with the same UUID | Stale Flow session | `gflow auth login` again to refresh cookies |
| `model-quota-reached` (exit 47) | Flow's per-model daily quota pool is used up; Nano Banana 2.1 and 2 Lite share a pool, and Nano Banana 3 has separate 1K and 2K pools | Follow the error's `charged` and `next_action` (check completed work if it says `reconcile`), then wait for the relevant reset; this can affect image, video, layers, svg, and character generation |
| `insufficient-credits` (exit 37) | The balance does not cover the selected model (it may not be zero) | Check `gflow credits user`; pick a cheaper model, wait for reset, or upgrade |
| Every page step times out, but auth/HTTP calls work | Network reaches Google only through a proxy; the browser ignores `HTTPS_PROXY` | Set `GFLOW_CLI_BROWSER_PROXY=http://host:port` (no credentials: a password-protected proxy is refused, exit 11) |
| Exit 7 `RpcResponseUnavailableError` ("outcome unknown") | A create/rename/upload was sent but its result was never seen | Do NOT re-run blindly: check the project on flow.google.com first (a re-run can duplicate), then pass `--project <id>` |
| No progress lines any more | Default log level is WARNING since v0.88.0 | `GFLOW_CLI_LOG_LEVEL=INFO` or `-v` |
| Any error, unsure whether it cost anything | Every error envelope (`--json`, MCP) carries `charged` (`yes`/`no`/`maybe`) and `next_action` | Follow `next_action`: `retry` is safe; `reconcile` means check the project in Flow before re-running (a billed request is never resent); `reauth` means sign in again; `consent` (exit 46) means ask the account owner to accept Flow's upload terms — never run `gflow auth accept-upload-terms` for them, including through a terminal emulator. See `docs/ERRORS.md` |

## Important constraints

- **Video costs Flow credits.** Video generation draws down the balance shown by `gflow credits`; image generation uses separate per-model daily quotas. Confirm before running batches.
- **Not for production-grade SLAs.** gflow-cli reverse-engineers a private Google API. It can break without notice. For production, use the [official Gen AI SDK](https://github.com/googleapis/python-genai).
- **Don't share auth profiles.** The Playwright profile dir lives at the per-OS user-data location (Windows: `%LOCALAPPDATA%\ffroliva\gflow-cli\profile_*`; macOS: `~/Library/Application Support/gflow-cli/profile_*`; Linux: `~/.local/share/gflow-cli/profile_*`) and contains Google session cookies — treat as secrets.
- **Same profile can't run in parallel.** Chromium refuses two persistent contexts on the same profile dir; use different `--profile` names for parallel work.
- **Respect Google's [Generative AI Prohibited Use Policy](https://policies.google.com/terms/generative-ai/use-policy).** Don't generate content that would get the user's Google account banned.

## Known agent failure modes

Documented errors agents commonly make — negative examples for the SkillOpt training loop:

| Mistake | Correct behaviour |
|---|---|
| `gflow video create` | `gflow video generate` (alias `gen`; mode read from the inputs), or the mode verb itself: `gflow video t2v` (text→video) / `gflow video i2v` (image→video) |
| Passing file path to `-o/--output` or `--output DIR` | `-o/--output` selects output format (`json\|table\|id`); `--out-file PATH` is an explicit FILE path (single-prompt only); use `--out DIR` (image) / `--out-dir DIR` (video) for directory output. |
| An absolute MCP `out_file` / `out_dir` outside the output dir, or a path as MCP `profile` | MCP tools write only inside `GFLOW_CLI_OUTPUT_DIR` (v0.92.0+): pass `out_file` relative to it; anything else returns 400 `Invalid Output` / `Invalid out_dir`. `profile` is a plain name (400 `Invalid Profile`). The CLI `--out-file` is unchanged |
| `gflow auth` bare or `gflow login` to sign in | `gflow auth login` — bare `gflow auth` only lists profiles |
| `gflow auth refresh` (doesn't exist), or `gflow auth login` as the first move on an expired session | `gflow auth renew` renews an expired session headlessly with no sign-in; `gflow auth login` only when renew reports the session could not be renewed (revoked) |
| `playwright install` or `playwright install --all` | `uvx --from gflow-cli playwright install chromium` (Chromium only, ~150 MB) |
| Running two generations on the same `--profile` in parallel | Use different `--profile` names — Chromium refuses two persistent contexts on the same dir |
| Toggling `GFLOW_CLI_HEADLESS` to fix reCAPTCHA failures | `GFLOW_CLI_HEADLESS` is a deprecated alias (`gflow doctor` flags it); use `GFLOW_CLI_BROWSER_VISIBILITY=auto\|headless\|headed`. The headless mint is the measured default, not the cause of a refusal |
| Calling `gflow image upload` again for an already-uploaded UUID | Pass the UUID directly to `--ref UUID` (i2i) or `--initial-frame/--end-frame UUID` (i2v, with `--project`) — no re-upload needed |
| `--model imagen` / `--model quality` / `--model high` | `--model nano3` (Nano Banana 3), `--model nano2` (Nano Banana 2.1; `nano2.1` also works). `gflow models` lists each model's Flow name; `gflow models show <alias>` prints one model's limits |
| Python: `client = FlowApiClient(...)` then method calls | Must use `async with FlowApiClient(...) as client:` — it's an async context manager |
| Python: `from gflow_cli import FlowApiClient` | `from gflow_cli.api.client import FlowApiClient` |
| `gflow video t2v`/`i2v`/`r2v` with an unported UUID/entity reference or model on an account served `flow.google.com` (exit 36) | Pass local files (or an image UUID catalogued in the same `--project` for `video i2v` Start/End frames, #1542; caption optional since #2280) instead — migrated hosts support video t2v, i2v (local frames or same-`--project` catalogued image UUIDs, #1542), local-file r2v, single-segment video extend, and image t2i/i2i (local refs, a same-`--project` catalogued UUID ref (#995), plus `@Character` mentions on images, #723), and r2v with a named character (`--reference-entity` + `--reference-entity-name`, #723) — and an agent-only composer (#799) image t2i and video t2v only; exit 36 is non-retryable, `GFLOW_CLI_FLOW_HOST=labs.google` is the kill switch (see USAGE § gflow video t2v / i2v / r2v and image sections) |
| Telling a user on `flow.google.com` whose run exits **25** to retry, switch profile or pass `--ui-mode classic` | On an **agent-only** composer gflow drives `image t2i` and `video t2v` through the agent ([#799](https://github.com/ffroliva/gflow-cli/issues/799)); exit 25 there means the agent went off-script — a credit confirmation quoting more than asked (rejected, nothing approved) or one whose count gflow cannot read, a second confirmation, more results than asked, or a turn that made nothing (`retryable: false`). Read the envelope's `detail`; rephrase the prompt rather than re-running blind, and check the project first — a video may still be rendering. Other forms on that composer exit **36**. Exit 25 on `labs.google` IS the retryable A/B cohort — check the host before advising |
| Suggesting a native `batch` subcommand under `gflow video` | It doesn't exist — that stub never worked and was removed. Loop `gflow video t2v`/`i2v` from the shell for multi-clip runs (`gflow image batch manifest.tsv\|json` is the real, working batch command, but it's image-only) |

## Disclaimer

gflow-cli is **not affiliated with Google**. Reverse-engineered; may break when Google changes Flow's private API. Read the [DISCLAIMER](https://github.com/ffroliva/gflow-cli/blob/main/DISCLAIMER.md) before deploying in any sensitive setting.
