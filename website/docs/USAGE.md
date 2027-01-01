---
description: "The gflow-cli command reference: every command and option for auth, image, video, character, movie, data, MCP and serve, with examples and exit codes."
---

# Usage

CLI command reference. For environment variables see [CONFIGURATION](CONFIGURATION.md). For auth see [AUTHENTICATION](AUTHENTICATION.md).

> ⚠️ **Status.** `gflow video` commands are fully wired as of v0.2.0a1. `gflow image` commands (`upload`, `t2i`, `i2i`) are wired as of v0.3.0a1. **v0.4.0a2** added per-class exit codes (3–7) for shell branching, JSON-on-pipe structured logs (`GFLOW_CLI_LOG_FORMAT=json`), per-worker batch concurrency (`GFLOW_CLI_CONCURRENCY=N`), and tenacity-driven retry/backoff on transient failures.

## Synopsis

```text
gflow [OPTIONS] COMMAND [ARGS]...

Commands:
  setup     Guide sign-in and MCP client selection, then run diagnostics.
    --non-interactive           Run diagnostics only, without prompts.

  docs      Browse gflow's own documentation (offline, read-only).
    (no args)                   List every topic and what it covers.
    TOPIC                       Print one page as raw Markdown (pipes cleanly).
    --search TERM               Matching lines, with docs/FILE.md:LINE positions.
  auth      Manage Google sessions for Flow.
    (no args)                   Show profile list, or trigger first login.
    login                       One-time interactive sign-in.
    status                      Prove the profile's Flow session live; exit 0 verified / 1 not.
    list                        List every profile and indicate the default.
    use NAME                    Set NAME as the default profile.
    logout                      Delete a profile's saved session (asks first).

  image     Image generation (Imagen / Nano Banana via Flow).
    upload                      Upload a local image and print its asset UUID.
    t2i                         Generate 1-4 images from a text prompt.
    i2i                         Generate 1-4 images from a prompt + reference(s).

  video     Video generation (Veo via Flow).
    t2v                         Generate a video from a text prompt.
    i2v                         Generate a video from an initial frame + motion prompt.
    r2v                         Generate a video from reference images + prompt.
    chain                       Render a JSONL manifest as a last-frame I2V chain.
    assemble                    Join local clips with optional local audio tracks.
    transcribe                  Transcribe a local video or catalog video to SubRip (.srt).
    captions                    Burn captions into a local MP4 (credit-free).

  voice     Synthesize speech from text.
    tts                         Create a narration track from text (Edge, Gemini or ElevenLabs TTS).

  audio     Sound effects (narration moved to `gflow voice tts`).
    narrate                     Deprecated: use 'gflow voice tts'.
    generate                    Generate sound effects from a TOML plan (ElevenLabs credits).

  media     Manage generated media items.
    trash                       Move a generated item to Flow's Trash (credit-free).
    restore                     Restore a trashed item to its project (credit-free).

  collection Manage nested Flow project collections / folders (credit-free).
    list                        List collections (and optionally items) in a project.
    create                      Create a collection or nested slash path idempotently.
    move                        Move media item(s) into a collection or project root.
    rename                      Rename an existing collection in place.
    delete                      Delete a collection and move its contents to Trash.

  scene     Compose Flow Scenes (Add Clip) — credit-free REST.
    create                      Compose ordered, trimmable clips into a scene (optional extended .mp4).
    show                        Read back a scene's clip order and trims.

  character Manage Flow Character entities for a project (#145).
    create                      Generate a reusable character (paid face + body refs).
    list                        List the characters in a project.
    show                        Show one character by --id or --name.
    rm                          Delete a character by --id or --name (FREE).
    voices                      List the preset Gemini voices for character TTS.

  data      Local provenance database (read-only queries).
    media MEDIA_ID              Show stored record for a Flow media ID.
    list {projects,images,videos,profiles}  Browse the catalog.
    prune                       Remove stale local file entries.
    stats                       Summarize local usage from counters and catalog (#1164).

  credits   Inspect current Flow balances (user / list).

  models    Print the image/video model catalog (Rich table or --json).

  project   Manage Flow projects (create / rename / list).
  instructions  Persistent Agent-Mode brief cards (add/list/enable/disable/rm/apply/toggle-mode).
  movie     Multi-scene manifest pipeline (run / template).
  tools     Prompt-rewriting tools (list / show / run; also --tool on generation commands).
  run       Config-driven generation run.
  cancel    Abort a queued job by id.
  reconcile     Settle a queued job whose outcome gflow lost (0 credits, no submit).
  request-key   Print one key per generation request, however it is spelled (runs nothing).
  telemetry     Inspect and control usage counters and weekly uploads.
  mcp       MCP server over stdio (run) + client-config generator (setup).
  serve     MCP server over Streamable HTTP at /mcp.
  update    Upgrade gflow-cli in place via uv tool / pipx / pip (--check to only report).
  feedback  Draft a GitHub issue from the newest local incident bundle (sends no incident data).
```

Global flags:

- `-V`, `--version` — print version and exit.
- `-v`, `--verbose` — log at DEBUG level.
- `--env-file PATH` — load this `.env` file instead of `./.env` (overrides `GFLOW_CLI_ENV_FILE`; exit 11 when it is
  missing or unreadable). See [CONFIGURATION § .env loading](CONFIGURATION.md#env-loading).
- `--idempotency-key KEY` — repeat a single-request generation safely: a call with the same key and arguments returns
  the recorded outcome and submits nothing. See
  [§ Idempotency keys for generation commands](#idempotency-keys-for-generation-commands-idempotency-key).

`--env-file`, `--idempotency-key` and `--verbose` work before or after the subcommand, except that `gflow update`
keeps its own `-v`/`--verbose`, and `request-key` takes `--env-file` only before the `--`.

Machine-readable output: the generation commands (`image t2i` / `image i2i`,
`video t2v` / `i2v` / `r2v`), `auth list`, `credits user` / `credits list`, and
`gflow models` accept `--json` to
emit a single parseable object on stdout instead of Rich tables. See
[§ JSON output](#json-output-json).

Machine-readable command tree ([#1203](https://github.com/ffroliva/gflow-cli/issues/1203)):
`gflow --help --json` prints every command as one JSON object, and
`gflow <group> [<cmd>] --help --json` narrows it to that part of the tree. Agents and scripts
can discover commands from it instead of scraping `--help` text, which changes with wording.

```bash
gflow --help --json | jq -r '.commands[] | select(.spends_credits) | .path | join(" ")'
gflow video t2v --help --json | jq '.commands[0].params[].name'
```

Shape: `{"schema": 1, "name": "gflow", "version": "...", "commands": [...]}`. Each command
has `path` (e.g. `["video", "t2v"]`), `summary`, `aliases`, `params`, `spends_credits`, `deprecated` (bool) and `replaced_by` (a path
list, or null). A command with `deprecated: true` still works and names its successor in `replaced_by`.
Each param has `name` as typed (`--json`, `PROMPT`), `opts` (every spelling, including the
off switch of an on/off pair such as `--on/--off`), `type` (`flag` for an on/off switch),
`choices`, `multiple` (repeatable), `nargs`, `default`, `required` and `help`. Paths and
params are read from the CLI itself, so they cannot drift. `spends_credits` is set by hand on
each command, and a test fails when a command has none or when it disagrees with the MCP
server's spend gate. A bare group that runs on its own, such as `gflow auth`, is listed as a
command too. **`spends_credits` is `true` for a command that spends the user's credits on Flow
or another provider**: `audio generate` spends the credits of the user's ElevenLabs account; the
video commands (`video t2v`/`i2v`/`r2v`/`chain`/`extend`) spend Veo credits; the image
commands (`image t2i`/`i2i`/`batch`, `gflow run`, `character create`) and `movie run` submit
generations too, and images bill the daily image quota rather than credits. Commands with a
paid mode are marked `true` conservatively even when another mode is free: `video upscale`
(4K Ultra spends credits; 1080p/720p/270p are 0 credits), `image upscale` (4K and 8K Ultra
may spend credits; 2K is 0 credits), and `character create` (`--face-prompt` spends image
quota; `--image` is free). Reads, local catalog work, local conversions (`image pptx`,
`video assemble`, `video captions`), and server-side composition (`scene create`) are `false`.

Note: `--profile NAME` is **per-subcommand**, not global — pass it after the subcommand name (e.g. `gflow image t2i "..." --profile experiments`, not `gflow --profile experiments image t2i ...`).

### `gflow collection`

Manage nested Google Flow project folders over the wire (0 credits). Making a new folder (`create`, `move --create-if-missing`) uses a headless browser unless `GFLOW_CLI_WIRE_WRITES=1` and the direct write is available; every other step uses one only when the direct read is off (the macOS default) or unavailable, for example under a proxy:

```bash
gflow collection list --project <PROJECT_ID> [--items] [--collection PATH_OR_ID] [--json]
gflow collection create "World/Locs/Area/Assets" --project <PROJECT_ID> [--parent PATH_OR_ID] [--json]
gflow collection move <MEDIA_ID...> --project <PROJECT_ID> [--collection PATH_OR_ID] [--create-if-missing] [--json]
gflow collection rename "Old/Path" "NewName" --project <PROJECT_ID> [--json]
gflow collection delete "Old/Path" --project <PROJECT_ID> --yes [--json]
```

Without `--profile`, these commands use the configured default or the only saved profile. If no
profile exists, run `gflow auth login`; if multiple profiles have no default, run
`gflow auth use <name>` or pass `--profile NAME`.

Pass `--collection PATH_OR_ID` to single-prompt `gflow image t2i`, `gflow image i2i`, or `gflow image generate` to auto-move generated images into a collection (creating missing path segments).
If Flow confirms only some items, or the move fails, the images stay saved and a warning names what
was not moved (`missing_ids` or `collection_move_error` in `--json`).

`PATH_OR_ID` is a collection UUID or the full path from the project root: `Props` means the root
folder `Props`, never `World/Props`.

Flow lists a change about 10 s late (measured 2026-12-28). `create`, `move`, `rename` and `delete`
therefore wait, for about 45 s at most (a later step still reads once), until Flow's listing shows it, so a script can run them one after
another. If the listing is still behind, the command succeeds and `--json` has
`"listing_pending": true`: check `collection list` before you create the same path again. Two
commands that create the same path at the same time can still make two folders. A generation or an
upload with `--collection` waits the same way before it prints its result; the files are already
saved.

An image inside a collection works as `image i2i --ref <media id>` wherever gflow sends the request
directly ([DIRECT_TRANSPORT](https://github.com/ffroliva/gflow-cli/blob/develop/docs/DIRECT_TRANSPORT.md) lists the shapes; the default model at any of the
five common aspects is one). Any other shape goes through Flow's composer, which finds only images
in the project root: the command stops with exit 32, uncharged. Pass the local file to `--ref`
there, or move the image to the root first.

Local copies follow collections; see the note under media Trash below.

## `gflow docs`

The documentation, from the terminal. Read-only, offline, no account, no credits — the
pages ship inside the package, so this works on a machine that has never seen this
repository.

```bash
gflow docs                          # every topic, with what it covers
gflow docs overview                 # compact ~3k-token agent brief (surfaces, rules, errors)
gflow docs usage                    # print one page (raw Markdown — pipe it)
gflow docs --search "r2v duration"  # find the line that answers a question
```

| Flag | Effect |
|---|---|
| `--search TERM` | Every line mentioning TERM, with `docs/FILE.md:LINE` next to it. Whitespace splits the query into terms that must **all** appear on the line |
| `--json` | Machine-readable, on all three forms |

**A topic name is whatever you would type**: the slug (`user-guide`), the file name
(`USER_GUIDE.md`), either case, or any unambiguous prefix (`conf` → `configuration`). An
ambiguous prefix lists the candidates; an unknown name is matched against the topic
list with `difflib`, so a typo (`usge`) is still offered `usage`.

**Use two words when one is common.** `--search duration` matches well over a hundred
lines; the table header carries the total, shows the first 20 and says how many it held
back. `--search "r2v duration"` narrows that to a handful with the host-specific rule
at the top.

Curated answers rank first: the `**"How do I …?"** →` rows in
[INDEX](https://github.com/ffroliva/gflow-cli/blob/develop/docs/INDEX.md#topic-shortcuts) were each written to *be* an answer, so they come above
raw body-text matches for the same term.

Piping works — the page is emitted as its own Markdown, not as rendered boxes:

```bash
gflow docs configuration | grep GFLOW_CLI_STORAGE_URI
gflow docs --search "exit code" --json | jq -r '.matches[].path'
```

Over MCP, `gflow://docs` serves the published topic index, `gflow://docs/{topic}` reads
published pages (fence-safe 64 KB cap with omitted section URIs in the footer), and
`gflow://docs/{topic}/{section}` reads a single `##` section by heading slug; `--search` stays
CLI-only (`src/gflow_cli/cli_docs.py`). Every RFC 9457 error envelope carries a `docs` pointer
(`gflow docs <topic>` on CLI, `gflow://docs/<topic>` on MCP).

## `gflow auth`

See [AUTHENTICATION § Commands](AUTHENTICATION.md#commands). In short:

```bash
gflow auth                       # list profiles, or start the first login
gflow auth login --browser chrome
gflow auth open [--profile NAME] [--browser auto|chrome|internal] [--url URL]
gflow auth status [--profile NAME]
gflow auth renew [--profile NAME | --all] [--json]
gflow auth list [--json]
gflow auth use NAME              # make NAME the default profile
gflow auth logout [--profile NAME] [--yes]   # delete a saved session (asks first)
gflow auth accept-upload-terms [--profile NAME]   # the account owner records Flow's video upload terms
```

`gflow auth open` keeps the browser open, and the profile locked, until the window is closed, so
a person must run it in a terminal. It exits 2, before it locks the profile or starts a browser,
when stdin or stdout is not a terminal.

### `gflow auth accept-upload-terms`

Flow asks once, before the first video upload, that the account owner confirm they have
the rights to use the video. Until that is accepted, `video extend` and `video edit` of a
local file stop with exit 46 (`next_action: "consent"`). The account owner runs this
command once per profile, in a terminal, to record the acceptance:

```bash
gflow auth accept-upload-terms --profile work
```

It prints what is affirmed, asks for the profile name to be typed back, and opens Chrome
on flow.google.com (headed) to record it. It refuses with exit 2 when stdin or stdout is
not a terminal, when the profile name is unsafe or the profile does not exist, and when
the typed name does not match. A profile that already holds the acceptance is reported
as such and left unchanged. The acceptance applies to video only: the image acceptance
follows the Google account and is given once in Flow. Never run it for the account owner
from an agent, including through a terminal emulator. More in
[AUTHENTICATION.md](AUTHENTICATION.md#accepting-flows-video-upload-terms).

## `gflow credits`

Read the current Google Flow balance through an existing authenticated profile. This is a
read-only request: it does not generate media or spend credits. The displayed balance funds Veo
video generation; Flow also enforces separate model quota pools for image generation and some
other generation surfaces. See exit 47 in the error table for the affected pools and surfaces.

The balance is the number flow.google.com itself loads, which is the one Flow's account menu
shows ([#795](https://github.com/ffroliva/gflow-cli/issues/795)). When Flow accepts the
profile's saved session, gflow reads it directly with that session's cookies: two requests, no
browser ([#1229](https://github.com/ffroliva/gflow-cli/issues/1229)). Otherwise (signed out,
Chrome open on the profile, a network error, an unexpected reply) gflow opens the app in the
profile's browser and reads it there. Nothing is clicked. The browser read costs one browser
launch per profile, and the profile must not be in use by another gflow process or a Chrome
window (`ProfileLockedError`, exit 11): with Chrome open on the profile, both reads fail, so
close it and retry. When Flow throttles the account (HTTP 429 or 503) gflow does not
open the browser, which would send the same requests: `credits user` exits 4 (`RateLimitError`)
or 6 (`NetworkError`), and `credits list` records that error for the profile. The direct read
is off by default on macOS and while any proxy is configured (`GFLOW_CLI_BROWSER_PROXY`, or an
environment/system proxy); `GFLOW_CLI_WIRE_READS=0`
turns it off everywhere ([CONFIGURATION](CONFIGURATION.md#gflow_cli_wire_reads),
[KNOWN_ISSUES](KNOWN_ISSUES.md)). Before #795 the balance came from a labs.google token; labs'
session URL has answered HTTP 410 to every account since 2026-10-22
([#1023](https://github.com/ffroliva/gflow-cli/issues/1023)).

```text
gflow credits user [--profile NAME] [--refresh] [--json]
gflow credits list [--refresh] [--json]
```

`--refresh` renews a signed-out session instead of reporting it. When the read lands on a
Google sign-in page instead of the app, gflow opens that profile in a headless browser, loads Flow so Google and Flow
rotate the saved cookies (the same renewal as [`gflow auth renew`](AUTHENTICATION.md#gflow-auth-renew)),
then reads the balance again. That costs one more Chrome launch per signed-out profile and no
credits. A session Google has revoked cannot be renewed, so the row
keeps its original diagnosis. A profile another gflow process is using is recorded as
`ProfileLockedError` and the list carries on. `--refresh` does not clear Flow's public `/about`
page (see [KNOWN_ISSUES](KNOWN_ISSUES.md)); that row keeps its original diagnosis.

`credits user` applies the normal profile precedence chain. `credits list` inspects every saved
profile sequentially and returns successful balances even when another profile is expired or
unavailable. Its JSON envelope contains `profiles`, `total_credits`, and `count`; each profile
includes `authenticated`, `credits`, `subscription_credits`, `user_paygate_tier`, `service_tier`,
and `sku`. flow.google.com does not report a tier, so `subscription_credits`, `user_paygate_tier`,
`service_tier` and `sku` are always `null`; the keys stay so existing parsers keep working.
Failed profiles have `authenticated: false`, a safe error name, and a null balance.

The balance field was matched against Flow's account menu on two accounts, neither on a paid
plan. A paid plan may carry a different balance in that field, which would show a wrong number
without an error.

The failures are typed. A sign-in landing is exit 3 (`AuthExpiredError`, fixable with
`--refresh`). Flow's public `/about` page and an app that loads but never fetches the balance
are exit 31 (`FlowAppError`). An account without Flow access is exit 39. A balance reply in a
shape gflow does not recognise is exit 7 (`WireFormatError`); a failed balance read reports
`charged: no`. A zero balance is not a failure: Flow's reply then omits its balance fields, and
gflow reads that measured shape as `credits: 0`, exit 0
([#1632](https://github.com/ffroliva/gflow-cli/issues/1632)). None of them tells you
to re-authenticate a session that is working. No cookie, token or browser API key is printed
or stored.

## `gflow image upload`

Upload one local PNG/JPEG/WebP/GIF into a Flow project and print its media id. It works where Flow serves flow.google.com (the same `maseQ` upload a local `image i2i --ref` file takes) and where it serves labs.google (the REST upload) ([#1200](https://github.com/ffroliva/gflow-cli/issues/1200)). Upload into the project you will generate in: on flow.google.com `gflow image i2i --ref <id>` and `video i2v --initial-frame <id>` take an uploaded id in place only in the same `--project`, because the local catalog records the project and (for `image i2i`) the caption Flow listed the image under (caption optional for `video i2v`, #2280). Without `--project` (or `GFLOW_CLI_PROJECT`) a new project titled `gflow-cli upload` is created. On labs.google, a `video i2v` picker miss falls back to re-uploading the catalog's recorded local file (integrity-verified, #529); on flow.google.com, a picker miss exits 32 — pass the local file path explicitly if the uploaded ID is not offered in the picker.

```text
gflow image upload PATH [OPTIONS]

Arguments:
  PATH                      Local image file (PNG, JPEG, WebP, or GIF). [required]

Options:
  --project ID              Upload into this existing project (default: GFLOW_CLI_PROJECT, else a new one).
  --profile NAME            Profile name (overrides default).
  --transport NAME          Override the transport strategy.
  --collection PATH_OR_ID   Put the image into this collection (slash paths are created if missing).
  -o, --output json|table   Output format; --json is an alias for -o json.
```

With `--collection`, a failed move leaves the upload in place and reports `collection_move_error`.

The uploader **validates the file's magic bytes** (PNG `\x89PNG`, JPEG `\xff\xd8\xff`, WebP `RIFF...WEBP`, or GIF87a/89a) and the **20 MB size cap** before any browser starts; anything else exits 2 and nothing is sent. An upload Flow refuses exits 27 (`MediaUploadRejectedError`). With `--project` the browser runs headless under `GFLOW_CLI_BROWSER_VISIBILITY=auto`, as for `image i2i --ref`; creating a new project keeps it headed ([BROWSER_MODES.md](BROWSER_MODES.md)).

**Examples:**

```bash
# Upload into the project you will generate in
gflow image upload hero.png --project <project-id>

# Machine-readable result
gflow image upload ./shots/01.jpg --project <project-id> --json
```

Output (truncated):

```text
Asset UUID: ddb6ef97-262d-49f4-8269-4a28c0fae6a2
Dimensions: 1024 x 1024  Project: <project-id>
```

`--json` prints one object: `{"status": "ok", "media_id": "...", "mime": "image/png", "bytes": 48213, "project_id": "...", "display_name": "...", "width": 1024, "height": 1024}`. On flow.google.com the dimensions are read from the file's header, since Flow's reply does not name them (0 when unreadable).

Capture the id into a shell variable to chain into `i2i` or `video i2v`:

```bash
UUID=$(gflow image upload hero.png --project "$P" --json | jq -r .media_id)
gflow image i2i "make it cinematic" --ref "$UUID" --project "$P"
```

## `gflow image upscale`

Upscale a **platform-generated** image to 2K, 4K or 8K (the options Flow's download menu
offers; 8K is offered for Nano Banana 3 images) and save it locally. Uploaded images are not
supported.

> **When Flow serves `flow.google.com` (#639):** gflow sends Flow's upscale request (`SPrCad`)
> over direct HTTP with a reCAPTCHA token minted in a headless browser, and saves the JPEG the
> reply carries (#1592; 2K measured on two accounts, 0 credits). Under `auto`, a token Flow
> refuses is retried once in a headed browser. 4K and 8K go the same way (Flow's resolution enum
> 3 is 8K; measured 2026-12-09 on an Ultra account from a 2048x2048 Nano Banana 3 image: 4K gave
> 4096x4096, 8K gave 8192x8192, both at 0 credits; one account and one image, so the 6000 px minimum long edge gflow
> requires of an 8K result is extrapolated, and 8K is measured only on a Nano Banana 3 image). A
> 4K or 8K request Flow refuses before
> upscaling anything (an error frame or an HTTP 4xx), and a 2K
> request it refuses as an invalid argument, fall back to the download menu, which reports a
> disabled option as exit 22. A 2K request Flow refuses with a named reason is exit 22, and a
> throttle (gRPC `RESOURCE_EXHAUSTED`, HTTP 429) is exit 4, `retry_after`; both are
> `charged: no`. `--json` reports the route taken (`direct` or `ui`).
>
> The download menu remains for the kill switch (`--transport ui_automation`), a proxy, and a
> request that could not be sent. When Chrome drops the menu's reply, gflow takes the same JPEG
> from the page's own download (#1027). On both routes an image whose long edge is below the
> scale's floor (2000 px for 2K, 3000 px for 4K, 6000 px for 8K) is rejected with a
> `WireFormatError` and never saved (#1894, #2130).

```text
gflow image upscale MEDIA_ID --scale 2k|4k|8k [OPTIONS]

Arguments:
  MEDIA_ID                  UUID of a Flow-generated image (find one with
                            `gflow data list images`).

Options:
  --scale 2k|4k|8k          Target resolution (required). 4k and 8k require a Flow
                            Ultra subscription; 1k is the original (no upscale).
  --project ID              Project that owns the image. Resolved from the local
                            catalog when omitted; pass it explicitly for images
                            gflow didn't record (e.g. generated in the web UI).
  --out PATH                Output directory (see "Output paths" below).
  -o, --output [json|table] Output format. json prints the result, or on failure the
                            RFC 9457 error with `charged` and `next_action`, on stdout
                            (the MCP tool's fields). `-o DIR` is refused: use --out DIR.
  --json                    Alias for -o json.
  --profile NAME            Profile name (overrides default).
  --transport ui_automation Override transport strategy (advanced).
```

Examples:

```bash
gflow image upscale 3a56bb5e-92a2-44f4-9992-3c6a9bf0cd14 --scale 2k
gflow image upscale <mediaId> --scale 2k --project <projectId>
```

Notes:

- **2K is credit-free**; whether 4K spends credits has not been measured, so a 4K failure
  after the click reads `charged: maybe` / `next_action: reconcile`.
- **4K is Ultra-only.** On a non-Ultra account a 4K request fails with exit code 22
  (`UpscaleUnavailableError`, detected from the disabled UI state or 403) and a hint to use `--scale 2k` or upgrade.
  A scale the image's download menu does not list is also exit 22, naming the scales it does list (#1338).
- The result is saved as `<output_dir>/images/<YYYY-MM-DD>/<mediaId>_<scale>.<ext>`
  (extension matches the returned format — usually `.jpg`).

## `gflow image layers`

Split one flat image (a local file path or an existing Flow media UUID) into full-canvas
layers (Layer 0 inpainted background plus transparent RGBA PNGs) in a single request on
`flow.google.com` (`b7qELb` followed by `as29s`; Nano Banana 3 Image Extract, 0 Veo credits,
requires a paid Google AI plan).

```text
gflow image layers SOURCE [--prompt TEXT] [--project ID] [--out-dir DIR]
  [--profile NAME] [--browser-visibility auto|headless|headed] [--json]
```

Examples:

```bash
gflow image layers ./character.png --project <projectId> --out-dir ./layers
gflow image layers ./eye.png --prompt "Separate background, iris, eyelashes" --json
```

Notes:

- **Paid Google AI plan required** on `flow.google.com`. On an account without one, Flow
  refuses the call with `PUBLIC_ERROR_MODEL_ACCESS_DENIED` and the command exits `11` with
  `charged: no`. When Flow serves the account `labs.google`, gflow cannot drive this command yet
  and it exits `36` (`FlowHostMigratedError`).
- When `--out-dir` is omitted, layers are written under
  `<output_dir>/layers/<YYYYMMDD-HHMMSS>_<stem>/` as `layer_00_background.<ext>`,
  `layer_01_fg1.png`, etc.

## `gflow image svg`

Generate a structured layered SVG (`NY6MHc`, Nano Banana 3 SVG Editor) on `flow.google.com`
with semantic `<g>` groups, editable `<text>`, and aligned RGBA PNG companion layers
(0 Veo credits, requires a paid Google AI plan). Supports text-to-SVG as well as optional
base (`--image`) and reference (`--ref`) inputs up to 14 combined images.

```text
gflow image svg PROMPT [--aspect 1:1|9:16|16:9|3:4|4:3] [--image SOURCE] [--ref SOURCE ...]
  [--embed/--no-embed] [--project ID] [--out-dir DIR] [--profile NAME]
  [--browser-visibility auto|headless|headed] [--json]
```

Examples:

```bash
gflow image svg "TOKYO COFFEE minimalist poster" --aspect 3:4 --out-dir ./svg
gflow image svg "Separate iris and lashes" --image ./eye.png --embed --json
```

Notes:

- **Paid Google AI plan required**, as for `gflow image layers`: without one, Flow refuses the
  call (`PUBLIC_ERROR_MODEL_ACCESS_DENIED`) and the command exits `11` with `charged: no`.
- When `--aspect` is omitted and `--image` is a local file, gflow infers the closest aspect
  ratio automatically (defaulting to `16:9` for text-only or UUID inputs).
- By default, companion PNG/JPEG layers are saved beside `<id>_layered.svg`; pass `--embed`
  to inline them as base64 `data:` URIs inside a single self-contained SVG file.

## `gflow image pptx`

Convert one or more SVG files, typically the `<id>_layered.svg` from `gflow image svg`, into an
editable PowerPoint deck: one slide per SVG, in argument order. This runs locally and never
contacts Flow, so it needs no account and spends nothing.

```text
gflow image pptx SVG [SVG ...] --out-file DECK.pptx [--json]
```

Examples:

```bash
gflow image svg "Quarterly review slide" --image ./slide.png --out-dir ./svg
gflow image pptx ./svg/*_layered.svg --out-file review.pptx
```

Install with `pip install 'gflow-cli[pptx]'` (adds `python-pptx`); without it the command exits
`1` with `SvgConversionError` and the install hint.

Limits keep a hostile or runaway file from tying the converter up. Each SVG file may be at most
32 MiB, a deck takes at most 100 SVG files, and one slide holds at most 5,000 drawn objects
(shapes, pictures, text boxes, text runs and groups, counting what `<use>` expands to) with at most
500,000 path segments between them (a path reused through `<use>` counts at each placement). Beyond one of those limits the
command exits `1` with `SvgConversionError` naming it, nothing is written and nothing is charged.
For a per-slide limit (objects, path segments, or the 32 MiB of fill and line markup that a gradient
with many stops shared by many shapes can reach), split the SVG; for the 100-file deck limit, convert
the files into several decks instead, since splitting an SVG adds files. A deck also keeps at most 128 MiB of picture data, each distinct image
counted once; a picture beyond that is skipped and listed under `skipped_images`, like a file
over 32 MiB. The output path must end in `.pptx` and must not exist yet.

What becomes what:

- `<text>` and its `<tspan>` lines become text boxes with one paragraph per line, keeping size,
  weight, italics, fill color, opacity, letter spacing, `text-anchor` alignment and
  superscript/subscript; `writing-mode: vertical-rl` text becomes a vertical text box. The font
  family is written as both the Latin and the East Asian
  typeface, so Chinese, Japanese and Korean text keeps its font in PowerPoint.
- `rect` (rounded or not), `circle`, `ellipse` and `line` become native shapes; `path`,
  `polygon` and `polyline` become custom geometry (arcs and quadratic curves are converted to
  cubic Béziers). Solid fills, linear and radial gradients, strokes, dash and opacity carry over.
  `marker-start` and `marker-end` arrowheads become line-end arrows.
- Shapes and `<image>` layers retain editable outer shadows from a single `feDropShadow`
  with `in="SourceGraphic"` or no `in` attribute. A composite filter can also place
  `SourceGraphic` over a coloured, blurred `SourceAlpha` with an optional offset. Both forms
  require user-space coordinates and no explicit filter or primitive bounds. A Gaussian
  blur must omit `edgeMode` or use `none`. An omitted `stdDeviation` means zero for
  `feGaussianBlur` and two for `feDropShadow`. PowerPoint uses one blur radius, so two
  deviations are averaged. A picture with a clip path keeps its supported crop and
  rounded corners, but its shadow is omitted and counted under `degraded.filter`.
- For unstroked rectangles, ellipses and pictures that fill their viewport, the converter
  counts a loss under `degraded.filter` when the shifted shadow box crosses the default
  10% filter margin. Only a sharp shadow wholly outside the region is omitted. Blurred
  and partially clipped shadows stay editable and may extend farther in PowerPoint.
  The check measures displacement alone, so clipping confined to the blur can go uncounted.
  Clipping is also approximate for strokes, custom paths and letterboxed pictures.
- `<image>` becomes a picture, cropped like `preserveAspectRatio` `slice` and clipped to a
  rounded rectangle when its `clip-path` is one. Images load only from the SVG's own folder or
  from `data:` URIs; remote URLs, other schemes, rooted or UNC paths (`/x.png`, `//host/share`,
  `C:x.png`), paths outside the folder and files over 32 MiB are skipped and listed under
  `skipped_images`.
- Every `<g>` with an `id` becomes a PowerPoint group with that name; `<use>` references are
  expanded in place, and `<style>` rules for an element type (such as `text { font-family: … }`)
  or a single class apply.
- Anything else (masks, patterns, other filters or a filter on a group or text, a skew or mirror
  on a box, text or picture, compound CSS selectors) is converted without the effect and counted
  under `degraded`. Text on a path (`textPath`) is one of them: its words are not carried and it
  is counted as `text:textPath`. A few features are approximated rather than counted: every
  `stroke-dasharray` becomes PowerPoint's dashed preset, and a marker becomes a triangle or open
  arrow line end sized from `markerWidth`.
- Colors may be hex (3, 4, 6 or 8 digits), any CSS named color, `rgb()`/`rgba()`/`hsl()`/`hsla()`
  in comma or space syntax, or `currentColor`. A color the converter cannot read is counted
  under `degraded` as `unreadable-color`; a fill falls back to black and a stroke is dropped.
- Percentage `x`, `y`, `width`, `height` and `r` resolve against the nearest viewport.

The first SVG sets the slide size (16:9 PowerPoint width, height from its `viewBox`, kept within
PowerPoint's 1–56 inch limits); a later SVG whose width-to-height ratio differs from the first
slide's by more than 0.01 is centered and reported under `warnings`. Only UTF-8 SVG is
accepted, and an SVG that declares a DTD or entities is refused. Elements nested more than 100
deep are refused, and at most 1,000 elements per slide are drawn through `<use>` (the rest are
counted under `degraded` as `use-limit`, as is a `<use>` nested deeper than 8; a missing or
self-referencing target is counted as `use`). An existing `--out-file` is refused; the deck is written to a temporary
file and published without replacing anything.

## `gflow voice tts`

Create a local narration track from text with the keyless Edge provider, Gemini TTS or ElevenLabs. The
narration text is sent to the selected provider; this opens no browser and uses no Flow credits.
Provide exactly one of positional `TEXT` or `--text-file FILE` (UTF-8). Existing outputs are
refused, except an empty leftover older than 60 s from an interrupted run, which is cleared.
Parent directory must already exist. Edge and ElevenLabs write MP3; Gemini writes WAV. Then pass
that file to `gflow video assemble --voiceover`.

```text
gflow voice tts TEXT --out-file FILE [--text-file UTF8_FILE] [--provider edge|gemini|elevenlabs]
  [--voice ID] [--rate +/-N%] [--pitch +/-NHz] [--max-credits N] [--timings] [--json]
```

Install Edge support with `pip install 'gflow-cli[tts]'`; it defaults to `en-US-AndrewNeural`.
`--rate` and `--pitch` apply to Edge. It uses Microsoft's unofficial consumer Read Aloud
endpoint, with no SLA; Microsoft may change it. The optional `edge-tts` package has its own
LGPL/GPL license terms.
Gemini defaults to the `Algieba` voice and requires the dedicated
`GFLOW_CLI_GEMINI_TTS_API_KEY`; it does not reuse `GFLOW_CLI_LLM_API_KEY`. Gemini does not support
custom rate or pitch. Provider errors are typed and do not expose the narration text or key.
ElevenLabs (`--provider elevenlabs`) uses `ELEVENLABS_API_KEY` (the same key as `gflow audio generate`),
requires an explicit `--voice ID` and `--max-credits N` (expected cost is 1 ElevenLabs credit per
character for `eleven_multilingual_v2`, independent of `GFLOW_CLI_MAX_CREDITS`), and prints the
expected cost to stderr before sending. It rejects custom rate or pitch and maps missing key/voice/cap
to exit 11, exhausted quota to exit 37, rate limits to exit 4 (40 with `GFLOW_CLI_EXIT_CODES=2`), and
requests whose **estimated** cost exceeds `--max-credits` to exit 45 (the cap checks the estimate
and does not guarantee the actual charge stays within it).
The real charge depends on the plan and the voice. It can be lower: one pay-as-you-go account was billed
about 0.23 credits per character (measured 2026-12-26). It can be higher, above `--max-credits` too, for a
shared voice whose owner set a [custom rate](https://elevenlabs.io/docs/help-center/product/voices/voice-library/what-are-custom-rates-and-credit-multipliers):
gflow does not read that rate. A second Gemini or ElevenLabs run for an output file that is still being
narrated is refused with exit 11 before it is billed. A hidden `.<file name>.lock` stays beside the
output; it is safe to delete when nothing is running.
The `--json` result includes `expected_cost`, `cost` (from `character-cost` when returned), and
`cost_unit` (`"credits"`).

Pass `--timings` to also write a `words/1` sidecar at `<out-file>.words.json` beside the audio
file and add `timings_path` to the `--json` output (omitted without `--timings`). Edge
(`boundary="WordBoundary"`) and ElevenLabs (`/with-timestamps`) report `source: "native"` timings
with integer milliseconds (`start_ms >= 0`, `end_ms >= start_ms`, non-decreasing `start_ms`).
Install `gflow-cli[tts,chain]` for Edge or `gflow-cli[chain]` for ElevenLabs. PyAV measures
`audio.duration_ms` from the MP3, including silence after the last word. Missing PyAV and
existing sidecars (including dangling links) stop these requests before synthesis. As with
`--out-file`, an empty file older than 60 seconds is cleared.

**Gemini bills for synthesis even with `--timings`.** It saves the audio and then returns a
`ConfigurationError` because Gemini provides no native timings and gflow has no forced aligner.
Omit `--timings` for Gemini. If ElevenLabs returns audio with missing or invalid alignment,
gflow keeps the billed audio and reports its path in a `WireFormatError`. Neither failure
writes a sidecar.

## `gflow audio narrate`

Deprecated: use [`gflow voice tts`](#gflow-voice-tts). `gflow audio narrate` takes the same
arguments, options and output, and prints `Warning: 'gflow audio narrate' is deprecated; use
'gflow voice tts'.` on stderr. Its stdout, `--json` payload and exit codes are unchanged.
`gflow --help --json` marks it with `deprecated: true` and `replaced_by: ["voice", "tts"]`; the
MCP tool `gflow_narrate` is deprecated in favour of `gflow_voice_tts` in the same way.

## `gflow audio generate`

Generate sound effects, ambience, and music cues from a TOML plan file through ElevenLabs
(`POST /v1/sound-generation`) or Google Flow Music (`source = "flow-music"`, made
with Lyria 4 on `www.flowmusic.app`). ElevenLabs bills in ElevenLabs credits (measured:
20 for a 2-second sound; key in `ELEVENLABS_API_KEY`). Flow Music bills in Flow Music credits
(measured: 5 credits / 60 tokens per song; session saved via `gflow auth login --music` and
renewed without a browser). Neither uses Veo/Flow video credits and neither opens a browser
during generation.

```text
gflow audio generate PLAN [--force] [--dry-run] [--max-credits N] [--profile NAME] [--allow-public-clips] [--json]
```

```toml
out = "sounds"          # output folder, relative to the plan file (default ".")

[[sounds]]
id = "door-kick"        # file name: sounds/door-kick.mp3
prompt = "a wooden door kicked open, splintering"
seconds = 2.0           # ElevenLabs accepts 0.5 to 30
influence = 0.3         # optional, 0 to 1 (ElevenLabs only)
source = "elevenlabs"   # optional: "elevenlabs" (default), "flow-music" or "openverse"

[[sounds]]
id = "calm-cue"         # file name: sounds/calm-cue.mp3 (trimmed or looped to 30 s)
prompt = "calm ambient felt piano, soft warm pads, slow tempo"
seconds = 30.0          # Flow Music accepts 0.5 to 600
source = "flow-music"   # requires --allow-public-clips and `gflow auth login --music`
```

- **Flow Music (`source = "flow-music"`).** Songs are made with Lyria 4, the site's default model on 2026-12-31; gflow has no option to choose another. Flow Music first expands the prompt into its own song plan, as on the site, so the model does not get the prompt word for word. Sign in once per profile with `gflow auth login --music [--profile NAME]`; subsequent runs renew the Supabase refresh token without a browser and save the rotated token with owner-only permissions. Because Flow Music serves clips from an unlisted public URL by default, `--allow-public-clips` is required before any request is sent (otherwise exit 11, nothing billed). Flow Music treats the length as a hint (measured: 15 s for a 1-second request, 174 s for 3 minutes), so gflow asks for 5 % more than `seconds` and trims, or if the song is still shorter (Flow Music makes songs of up to about 5 minutes, and one came back a third short) loops, the delivered audio to `seconds` as MP3 (using PyAV from `gflow-cli[chain]`, or `ffmpeg` on `PATH`) and records `requested_seconds`, `delivered_seconds`, and `public_url` in `manifest.json`. `influence` is not supported by Flow Music and is refused pre-submit. Long songs can fail: 2 of 8 failed when measured, without a charge. gflow reports such a failure as possibly charged, so check your Flow Music balance before you run it again. Songs are instrumental only: gflow has no option for lyrics. Only the trimmed or looped MP3 is saved; the complete song is at `public_url`, and how long it stays there is not measured, so download it if you want to keep it. Do that before `--force`, which replaces the record. Flow Music also marked the measured clips as allowed for public use (`allow_public_use: true`); gflow does not change that setting. How it works: [ARCHITECTURE § Flow Music](ARCHITECTURE.md#flow-music-a-separate-service).
- **Openverse (`source = "openverse"`).** Free, no account and no key: the prompt is a search of
  [Openverse](https://openverse.org)'s audio library (Freesound and Jamendo recordings), not a
  generation, so write it as plain search words (`door slam`, `rain on a window`) and expect a
  recording, not a bespoke sound. Only CC0 and CC BY clips are chosen (a CC BY clip Openverse gives no credit line for is skipped), because a film cannot easily
  carry CC BY-SA's share-alike terms. gflow takes the shortest clip that covers `seconds` and trims
  it to that length; when every match is shorter, it delivers the longest one as it is and records
  the real length in `delivered_seconds`. A CC BY clip must be credited: `manifest.json` records its
  `licence`, ready-made `attribution` line and `public_url` (the recording's page). The file is
  the one Openverse links to, which for a Freesound recording is its high-quality preview MP3, not
  the original upload. When a chosen file is refused, moved, too large or not decodable audio, gflow
  tries the next match, up to three in all, before failing the sound. The sound costs 0 and never makes a plan
  "mixed" for `--max-credits`. `influence` is refused (exit 11), as a search cannot follow it. Openverse limits anonymous use to 100
  requests a minute and 1,000 a day (exit 4 when reached). A clip that is not MP3 is converted. Both need PyAV
  (`gflow-cli[chain]`) or `ffmpeg`, which is checked before any request. Only https file addresses
  on a host name are fetched, up to 25 MiB.
- **Validation first.** The plan is checked in stages before any request, each failing with
  exit 11. Its structural problems (a missing, duplicate or over-200-character `id`, a
  non-numeric `seconds`, an unknown field) are reported together; a sound whose `id` is missing
  or invalid is reported for its `id` only. Once the structure is valid, every length outside
  its source's range (0.5–30 s for ElevenLabs, 0.5–600 s for Flow Music) and any missing
  `--allow-public-clips` flag are reported together. A plan mixing multiple sources cannot use
  `--max-credits` because each provider counts its own credit unit. A folder at a sound's path
  (`<id>.mp3`) is then refused.
- **Idempotent.** A sound whose file already exists is `kept`; `--force` regenerates it and
  replaces that file, so copy the file first to keep it.
- **`--dry-run`** lists the sounds as `planned` with the seconds to generate and the expected
  cost; it needs no key and sends nothing. With `--max-credits` it fails as the run would
  (exit 45) when the expected cost exceeds the cap.
- **`--max-credits N`** caps the run's summed cost in the credits of the plan's provider
  (ElevenLabs or Flow Music), checked against estimates. Before each request the run adds the next
  sound's expected cost (ElevenLabs: 10 per second; Flow Music: 5 per song, whatever its length) to
  what it has spent, and refuses a request whose estimate would exceed the cap (exit 45). The spent
  figure comes from ElevenLabs' `character-cost` reply header, or from the Flow Music balance read
  before and after the song. Flow Music debits a song late (measured: 6 to 17 seconds after the song's
  result arrives), so gflow saves the file and then re-reads the balance for up to about 30 seconds.
  If no debit shows by then, as happened for two of 37 measured songs, or the balance moved by
  anything other than one song's price (for example, an earlier song's late debit landing together
  with this one's, or other spending on the account), the cost is recorded as unknown. The estimate
  does not bound the charge: if an ElevenLabs reply charges more than its estimate, the run can pass
  the cap by the difference; it then stops after that sound, also with exit 45. A reply that states
  no charge leaves the sound's `cost` `null` (its `estimated_cost` is still recorded) and the file
  is kept; `spent` then counts stated charges only and is a lower bound (`spent_is_lower_bound:
  true`, "at least" in the table). With a cap, the run stops with exit 45 only if a later sound
  needs a request; if this is the last request or all later sounds are kept, it succeeds with
  `spent_is_lower_bound: true`. Without a cap it continues. `GFLOW_CLI_MAX_CREDITS` does not apply:
  it counts Flow credits.
- **Fail fast.** An authentication or validation refusal (exit 11), an exhausted quota (exit 37),
  a rate limit (exit 4) or a network failure halts the run; the failed sound is `failed`, the
  rest `skipped`, and sounds already made are kept. An Openverse sound with no usable match
  fails on its own: the run goes on to the next sound and ends in error (exit 11, unless a later
  refusal stops it first with its own code).
- **One run per output folder.** A run holds a lock in the output folder; a second run on the
  same folder fails at once with exit 11 and names the holder. A dry run takes no lock. The MCP twin also passes the
  generation rate limit the other billed tools use (a dry run does not).
- **Stopping.** Ctrl-C (or cancelling the MCP call) lets the request in flight finish, sends no further
  request (a Flow Music sound still at its free song plan is not bought), marks the remaining sounds
  `skipped` and writes the manifest.
- **Paid attempts are recorded.** A sound is written to `<id>.<attempt>.mp3.part`, a name
  unique to that paid attempt, then renamed to `<id>.mp3`, so no run overwrites an earlier
  attempt's `.part` file (`--force` does replace `<id>.mp3`). If the rename fails (for example a media player holds the file), the run
  halts with exit 11 and the `.part` file keeps the paid bytes. If the write itself fails (for
  example a full disk), the run halts with exit 11 saying the sound was charged and not saved:
  no bytes are kept, and generating it again is charged again. Either way the charge is
  counted and appended to the sound's `failed_attempts` list (each entry: its provenance,
  including `cost`; `part`, the file holding the bytes, or `null`; and `sha256`, the hash of
  the paid bytes). The list is kept by every later run and dropped when a run makes the sound.
  The table output and `--json`
  list every failed attempt with its file and charge.
- **Recovering a paid sound.** This applies only to an attempt still listed in the sound's
  `failed_attempts`: once a run makes the sound, the list is dropped, and an old `.part` file
  left behind no longer has a record. Copy any existing `<id>.mp3` you want to keep, rename the
  attempt's `.part` file to the sound's file name (for example
  `door.20261206T101500-a1b2c3.mp3.part` to `door.mp3`) and run the plan again: the file is
  `kept` with that attempt's provenance, replacing any earlier one, and is not charged again.
  An attempt is taken only when its `.part` file is gone and the sound's file has its
  `sha256`, the sound's recorded `sha256` is not already that file's, and only when exactly
  one attempt fits; otherwise every record stays as it was.
  Generating the sound again instead is charged again.
- **Interrupted publication.** Before the `.part` file is renamed, the sound's record is saved
  with `status: "pending"` and the attempt at the end of `failed_attempts`. If the run stops
  there (killed before the rename, or the final manifest cannot be written after it), the next
  run finishes it without a request, with or without `--force`: a published file whose
  `sha256` matches the pending attempt is kept with its provenance. A valid pending `.part` replaces the target even without
  `--force`; copy any existing `<id>.mp3` you want to keep first. A dry run reports it as `kept`
  and moves nothing. If the pending `.part` digest no longer matches its record and the target
  is absent, recovery falls through to normal generation and may make another paid request.
  If writing the pending record fails, the `.part` is left in place; the run halts with the
  typed error and records the paid attempt if a later manifest write succeeds.
- **Manifest.** `manifest.json` in the output folder records each sound's `status`
  (`made | kept | skipped | failed`, or `pending` between payment and rename) and provenance:
  `source`, `prompt`, `licence` (ElevenLabs' output terms), `attribution`, `cost`,
  `estimated_cost`, `requested_seconds`, `delivered_seconds` (for
  ElevenLabs, the requested length: the reply does not state the audio's length) and
  `public_url`. It is rewritten atomically before each rename and after every sound, so a run that stops part-way
  keeps the provenance of what it made. A sound that is `kept`, `skipped` or `failed` without
  replacing its file keeps its earlier record; only its `status` (and its
  `failed_attempts`) changes. Records of sounds
  outside the current plan are preserved. `last_run_spent` is the last run's summed cost. A dry
  run writes no manifest. An output folder that cannot be created is exit 11.
- **`--json`** prints the report (the same fields plus `seconds`, `expected_cost`, `spent` and
  `spent_is_lower_bound`);
  per-sound progress goes to stderr, so stdout stays valid JSON. On a halt the report also
  carries `status: "fail"` and the problem details under `error`.

MCP twin: `gflow_generate_audio` ([MCP](MCP.md)).

## `gflow video seam`

Read-only local helper to find the best cut point inside the overlap window between two sequential
clips (end of `CLIP_A`, start of `CLIP_B`) before trimming and joining with `gflow video assemble`.
Opens no browser, modifies no files, and spends no Flow credits. Needs the `chain` extra
(`pip install 'gflow-cli[chain]'`); uses NumPy when installed and falls back to pure Python.

```bash
gflow video seam CLIP_A CLIP_B --overlap SECONDS [--max-score FLOAT] [--sample-fps FLOAT] [--json]
```

- **`--overlap SECONDS`** *(required, `(0, 60]`)*: overlap window at the end of `CLIP_A` and start of `CLIP_B`.
- **`--max-score FLOAT`** *(default `0.2`, `(0, 1]`)*: maximum acceptable difference score. Exceeding it exits non-zero with `VideoAssemblyError` (`charged: "no"`).
- **`--sample-fps FLOAT`** *(default `24.0`, `[1, 60]`)*: frame sampling rate for the 96×54 grayscale comparison.

Use self-contained files such as MP4, MOV, MKV or WebM. Playlists are refused before decoding
segments. Every sample in one clip is compared with every sample in the other, so the overlap
in seconds multiplied by the sampling rate must be at most 240. At the default 24 fps the
maximum overlap is 10 seconds. For a 60-second window use `--sample-fps 4`.
If the first clip has no duration metadata, the decoder checks a rolling window of
`--overlap` seconds throughout the clip. It stops if any window would retain more than
16,384 frames, even if the final window fits. Choose a shorter overlap in that case.

Reports `a_from`, `cut_a`, `cut_b`, `drift` (`cut_b - (cut_a - a_from)`), `score`, `nominal_score`,
`max_score`, `sample_fps`, `frames_a`, and `frames_b`. Positive `drift` means the same moment lands
later in `CLIP_B` than its nominal position.

Only frames that start inside the overlap qualify. If the window contains no frame, increase
`--overlap` to include one. Inspect the cut before trimming. A low score can also occur on two
flat frames with no visible motion.

MCP twin: `gflow_video_seam` ([MCP](MCP.md)).

## `gflow video transcribe` and `gflow video captions`

Transcribe a local video or catalog media UUID to SubRip (`.srt`), then optionally burn those
captions into a local MP4. Both commands are local post-processing: they open no browser and
spend no Flow credits. Install media support with `pip install 'gflow-cli[chain]'`.

```text
gflow video transcribe FILE [--out-file FILE.srt] [--language CODE] [--profile NAME] [--json]
gflow video captions FILE [--srt FILE.srt] [--out-file FILE.mp4] [--language CODE] [--profile NAME] [--position bottom|top|middle] [--margin PX] [--font-size PX] [--box-opacity 0.0-1.0] [--json]
```

`FILE` is a local video path or catalog video UUID. `transcribe` defaults to `<name>.srt`;
`captions` defaults to `<name>-captions.mp4`. When `--srt` is omitted, captions transcribes
first and also writes `<name>.srt`. Pass an authored SRT with `--srt` for fully offline
burn-in. Caption rendering uses PyAV and Pillow and preserves the source audio stream. For
each cue it picks the first installed system font that draws every character of the cue.
For Chinese, Japanese and Korean the candidates are Microsoft YaHei, Yu Gothic, Malgun
Gothic and SimHei on Windows, tried in that order (Korean lands on Malgun Gothic, the one
with Hangul), Noto Sans CJK on Linux, and Arial Unicode on macOS.
When no installed font draws every character (an emoji beside Chinese text, say), it uses
the one that draws the most. CJK text still needs one of those fonts on the machine. By default, captions sit near the bottom (`--position bottom --margin 28`)
with auto-sized text and a translucent dark pill (`~0.7` opacity); long cues that
previously overflowed the fixed 25% band now render in full without clipping. Use
`--position top|middle`, `--margin PX` (distance in pixels from the anchored top/bottom
edge to the text ink; the ink stays at least `8 px` from the edge where the frame is tall
enough, a margin larger than half the free height is reduced to it so `top` never sits below
`bottom`, and the background pill extends `10 px` beyond the text horizontally and `6 px`
vertically, cropped at the frame edge), `--font-size PX` (`1-1000`; disables 3-line
auto-shrink, shrinking to the
largest size fitting both frame width and height if needed), and `--box-opacity 0.0-1.0`
(`0.0` removes the pill) to keep lower-thirds or on-screen content clear.

Transcription sends only extracted 16 kHz mono WAV audio to the configured
`GFLOW_CLI_LLM_BASE_URL` at `/audio/transcriptions`, with the optional
`GFLOW_CLI_LLM_API_KEY` and `GFLOW_CLI_TRANSCRIBE_MODEL` (`whisper-1` when unset). gflow refuses
before extracting or sending audio while the built-in Google Gemini endpoint is configured;
set the base URL to an OpenAI, Groq, or local Whisper-compatible server. The response must
provide timed segments for SRT output. `GFLOW_CLI_TRANSCRIBE_MODEL` selects the audio
model independently of `GFLOW_CLI_LLM_MODEL`, which remains the prompt tools' model.

```bash
gflow video transcribe out/clip.mp4 --language en --json
gflow video captions out/clip.mp4 --srt out/clip.srt --out-file out/clip-captioned.mp4
```

`--json` reports the source, output paths, duration, and segment or frame counts. `-o id`
prints the generated `.srt` or `.mp4` path. Errors use exit 11 (`ConfigurationError`, including
the default endpoint and invalid SRT), 16 (`DataStoreError`, catalog lookup), 20
(`FrameExtractionError`, missing chain extra or unreadable media), 4 (`RateLimitError`), or 6
(`NetworkError`). Output files are written through a temporary file and renamed into place;
the input file is never overwritten.

## `gflow video upscale`

Upscale or export a **platform-generated** video to 4K Ultra (spends credits), 1080p Full HD,
download it at 720p, or export as a 270p animated GIF and save it locally.

```text
gflow video upscale MEDIA_ID [OPTIONS]

Arguments:
  MEDIA_ID                  UUID of a Flow-generated video (find one with
                            `gflow data list videos`).

Options:
  --scale [4k|1080p|720p|270p]
                            Target quality: 4k (Ultra 2160p upscale; spends credits),
                            1080p (enhanced Full HD), 720p (the original download, or
                            Flow's upscale of a smaller original), or 270p (animated GIF
                            export). Flow lists only some scales for some clips; an
                            unlisted one exits 22. Default: 1080p, else 720p, else
                            the 270p GIF, whichever Flow lists for the clip (never
                            4k, which spends credits).
  --project ID              Project that owns the video. Resolved from the local
                            catalog when omitted; pass it explicitly for videos
                            gflow didn't record (e.g. generated in the web UI).
  --out PATH                Output directory (see "Output paths" below).
  --browser-visibility [auto|headless|headed]
                            Browser window policy for this command; overrides
                            GFLOW_CLI_BROWSER_VISIBILITY. auto (default) runs a
                            measured shape headless and the rest headed
                            (docs/BROWSER_MODES.md).
  -o, --output [json|table] Output format. json prints the result, or on failure the
                            RFC 9457 error with `charged` and `next_action`, on stdout
                            (the MCP tool's fields). `-o DIR` is refused: use --out DIR.
  --json                    Alias for -o json.
  --profile NAME            Profile name (overrides default).
```

Examples:

```bash
gflow video upscale 00000000-0000-4000-8000-000000000002
gflow video upscale 00000000-0000-4000-8000-000000000002 --scale 1080p
gflow video upscale 00000000-0000-4000-8000-000000000002 --scale 270p
gflow video upscale 00000000-0000-4000-8000-000000000002 --scale 1080p --json
```

With `--json`, a saved export prints `{"status": "ok", "media_id", "project_id", "scale",
"path", "bytes", "route", "visibility"}` (`route` is the route taken, `direct` or `ui`;
`visibility` is the browser's launch mode, `null` when the file was read with no browser), the
same fields `gflow_upscale_video` returns. A failure prints `{"status": "fail", "error": {...}}`
with the exit code, `charged` and `next_action`, so a refused 1080p export reads `charged: "no"`,
`next_action: "wait"`, exit 10 ([ERRORS](ERRORS.md)).

Notes:

- **Quality options**: 720p is the original generation download (or, for a clip with a smaller
  original such as Omni 1.2 Flash, Flow's 720p upscale), 1080p is the enhanced Full HD export,
  and 270p exports an animated GIF. A saved MP4 is checked to really be at least the
  requested resolution, so a preview or the 720p original is refused (exit 7,
  `WireFormatError`) rather than saved as the export.
- **Flow decides which scales a clip offers, and the offer changes.** Measured 2026-11-18: a
  Veo 3.1 Fast clip's download menu lists 270p, 720p, 1080p and 4K; Veo 3.1 Lite and Veo 3.1
  Quality clips list only 270p and 720p; an Omni 1.2 Flash clip lists 270p, 360p (its
  original) and 720p (upscaled). Measured 2026-11-30 on one account served flow.google.com: a
  Veo 3.1 Lite clip's menu also lists 1080p, and the Omni 1.2 Flash clip still does not. Asking for a scale the menu does not list exits 22
  (`UpscaleUnavailableError`) and names the scales Flow does list; exit 23 is kept for a menu
  in which no scale can be read at all, or whose text carries the requested scale although
  gflow could not pick its item.
- **Without `--scale`** (#1344): gflow exports 1080p, else 720p, else the 270p GIF, the first
  the clip's menu lists as an enabled item, so a Veo 3.1 Lite clip or a 360p Omni 1.2 Flash
  clip saves 720p instead of exiting 22. The default never picks 4K, which spends credits; a
  menu offering none of the three exits 22, and 4K needs an explicit `--scale 4k`. It is
  planned like 1080p: a catalogued clip tries the direct 1080p first, and if Flow
  refuses that submit (nothing accepted, 0 credits), the download menu continues in the
  UI's visibility (headed under `auto`). Two refusals of the direct 1080p as unusual activity
  (exit 10, not charged) continue in the menu at 720p or the 270p GIF only, never 1080p again;
  a menu offering neither, or a browser that cannot start for it, keeps the exit-10 refusal (#1911). A 1080p render that fails
  after Flow accepted it is not continued.
  The file name and `--json` `scale` name the scale exported. An explicit `--scale` is never
  substituted.
- **No browser for the token-free reads** (#1554): with `GFLOW_CLI_WIRE_READS` on (the default
  except on macOS; skipped while a proxy is configured), the 270p GIF, the 720p original of a
  720p clip and a 1080p, 720p or 4K export Flow already holds are read with the profile's saved
  cookies before any browser starts. A clip the catalog lacks (pass `--project`), or holds
  without a workflow id or aspect, is resolved from the project's listing the same way and then
  takes the direct route below, except at 4K, which keeps the download menu (the check for an
  existing 4K export keys on an unmeasured id, so a 4K the menu made could be bought again).
  Without `--scale`, only a 1080p export Flow already holds is read this way; the 720p and GIF
  fallbacks of the default rule run in the browser. Anything that needs a token runs the
  browser path; for the reads, any failure, a throttle (HTTP 429, or Flow's in-band code 8) included, runs the browser path, which decides.
- **Direct HTTP for a catalogued clip** ([spike](https://github.com/ffroliva/gflow-cli/blob/develop/docs/superpowers/spikes/2026-12-07-direct-video-upscale-scales.md)):
  a clip the local catalog holds with a workflow id and a 16:9 or 9:16 aspect, any model or
  duration, skips the download menu. 1080p, and 720p of a clip below 720p, send Flow's export
  request (`p0UkFb`), whose reCAPTCHA token a headless browser mints; 720p of a 720p clip
  reads the original and 270p reads the GIF (`QZasKb`), with no token. A 1080p or 720p
  export Flow already holds is downloaded without a new request, and a request is never resent after it was sent.
  A read that fails before anything is sent falls back to the menu. `--scale 4k` goes the
  same way by decision, not measured (no Ultra account): with `GFLOW_CLI_MAX_CREDITS` set it
  keeps the menu, whose item carries the quote the cap is checked against, and a 4K request
  Flow refuses before accepting it falls back to the menu ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)).
  With `GFLOW_CLI_WIRE_READS` on (the default everywhere except macOS, and only with no proxy configured), every direct upscale first reads Flow's project listing (`Zzl0ze`): its current workflow and aspect win over the catalog row, so a clip extended since it was catalogued exports its current version. That read shares Flow's throttle window; when it fails (a throttle included), the catalog row routes the scales below 4K as before, with no browser for the token-free reads, and 4K keeps the download menu. `4k` goes direct only when the listing confirms the catalogued workflow and aspect; when the listing names another version, cannot be read, or `GFLOW_CLI_WIRE_READS` is off, it keeps the download menu ([#1900](https://github.com/ffroliva/gflow-cli/issues/1900)). With the read off, the catalog row alone routes the other scales and can name a pre-extension workflow.
- **flow.google.com only.** There is no labs.google route; `GFLOW_CLI_FLOW_HOST=labs.google`
  refuses the command with exit 36.
- **Cost:** the 1080p export was measured free (1 observation, 2026-10-07), as were the 720p
  export and the 270p GIF ([2026-11-29](https://github.com/ffroliva/gflow-cli/blob/develop/docs/superpowers/spikes/2026-11-29-export-billing-720p-270p.md)); the 4K export on Flow Ultra spends credits (measured 50 credits on Omni 1.2 Flash, 2026-11-23).
- Saved as `<output_dir>/videos/<YYYY-MM-DD>/<mediaId>_<scale>.<ext>` (`.mp4` or `.gif`).

## `gflow image generate` / `gflow video generate`

Bridge verbs: one generate verb per media type, with the mode read from the inputs. Each
resolves to a mode verb and then runs exactly that verb, so its options, output and exit
codes are the ones documented in the mode verb's section below.
`gen` is an alias of `generate` (`gflow image gen`, `gflow video gen`): the same command.

| Inputs | Resolves to |
|---|---|
| `image generate PROMPT...` | `image t2i` |
| `image generate PROMPT --ref IMAGE` | `image i2i` |
| `video generate PROMPT` | `video t2v` |
| `video generate PROMPT --initial-frame F [--end-frame E]` | `video i2v` |
| `video generate PROMPT --ref IMAGE` | `video r2v` |
| `video generate PROMPT --reference-entity ID` (with or without `--ref`) | `video r2v` |
| `video generate` with a frame **and** `--ref` | usage error (exit 2) naming `video i2v` and `video r2v` |

```bash
gflow image generate "a serene mountain lake at dawn"            # image t2i
gflow image generate "make it cinematic" --ref hero.png          # image i2i
gflow video generate "slow pan left" --initial-frame hero.png    # video i2v
gflow video generate "knight walks forward" --ref armor.png      # video r2v
```

- The resolved verb parses the arguments itself, so its defaults, limits, environment
  variables and checks apply exactly as on a direct call. The bridge routes on `--ref`,
  `--reference-entity`, `--initial-frame` and `--end-frame` alone. Any usage error the resolved verb raises (an
  option it does not take, or one of its own rules) is exit 2,
  followed by a line naming the verb the bridge picked:

  ```text
  $ gflow image generate "a cat" --ref a.png --stdin
  Error: No such option '--stdin'. (Did you mean one of: '--json', '--resolution'?)
  `gflow image generate` resolved to `gflow image i2i` (--ref was given).

  $ gflow video generate "a knight" --ref a.png --ui-mode classic
  Error: No such option '--ui-mode'. Did you mean '--model'?
  `gflow video generate` resolved to `gflow video r2v` (--ref was given).

  $ gflow video generate "a knight" --end-frame a.png
  Error: --end-frame needs --initial-frame (that is `gflow video i2v`).
  ```
- A character by id (`--reference-entity`) resolves to `video r2v`, with or without
  `--ref` (#1213); with a frame it is a usage error, because `video i2v` takes none.
  Routing is on ids: `--reference-entity-name` without an id still resolves to `video t2v`.
  To send a character with a text-to-video, call `video t2v` directly.
- The file destination is `--out-file PATH` (`gflow image generate "a cat" --out-file cat.png`).
  `-o/--output` selects the output format (`json|table|id`). Passing a file path to `-o` is a usage error (exit 2).
- `--json` emits the resolved verb's payload (its `command` is the mode verb, e.g.
  `"image t2i"`) plus a top-level `"mode": "<resolved>"`, on failure payloads too.
- `video generate` refuses a prompt that names an existing file with an image extension (`.png`,
  `.jpg`, `.jpeg` or `.webp`; e.g. `video generate hero.png`) with exit 2 and the
  `--initial-frame` form to use, rather than billing a t2v clip whose prompt is the file
  name. A file without one of those extensions is not checked.
- The mode verbs stay and are not deprecated. Use them when you want the mode fixed. Over
  MCP no bridge twin is needed: `gflow_generate_image` has no mode parameter and runs i2i
  when `reference_images` is given (t2i otherwise), and `gflow_generate_video` takes the
  mode explicitly (`mode`: `t2v`, the default, `i2v` or `r2v`).

## `gflow image t2i`

Generate 1–4 images from one text prompt, or run a shell-friendly batch of 1–50
prompts through one Flow session/project.

> **Migrated `flow.google.com` accounts (#639):** T2I is supported with Nano Banana 2.1
> (`nano2`, #958), Nano Banana 2 Lite (`nano2-lite`) and Nano Banana 3 (`nano3`, #1922), all five classic aspects (`16:9`,
> `4:3`, `1:1`, `3:4`, `9:16`) plus the nine additional aspect-dropdown ratios (`8:1`, `4:1`, `21:9`, `3:2`, `5:4`, `1:8`, `1:4`, `2:3`, `4:5`, #1967; UI-routed on accounts served Flow's aspect dropdown), and count 1–4. Without `--project` (and without `GFLOW_CLI_PROJECT`), gflow creates a fresh project
> there first ([#864](https://github.com/ffroliva/gflow-cli/issues/864)). The
> migrated page owns its reCAPTCHA + `ogiZ0b` submit. A character id without its name,
> Agent instructions and `image batch` remain unavailable on that host and
> fail before submit. On Flow's agent-only composer (#799), t2i runs through the agent
> driver; see [`GFLOW_CLI_AGENT_CONFIRM`](CONFIGURATION.md#gflow_cli_agent_confirm). On Flow's
> 2026-11-20 build an account with no Agent switch is still reported as selector drift
> (exit 23) before submit: none has been observed there
> ([#1387](https://github.com/ffroliva/gflow-cli/issues/1387)).

```text
gflow image t2i PROMPT [PROMPT ...] [OPTIONS]
gflow image t2i --prompts-file FILE [OPTIONS]
gflow image t2i --stdin [OPTIONS]

Arguments:
  PROMPT                    Text prompt. Repeat for multi-prompt mode.

Options:
  --provider [flow|gemini]  Gemini is billed to your API key.  [default: flow]
                            See "Images through the Gemini API".
  --prompts-file FILE       UTF-8 text file: one prompt per non-empty line;
                            whole-line # comments skipped.
  --stdin                   Read prompts from stdin using the same format.
  --continue-on-error /
  --fail-fast               Continue after per-prompt failures or stop at the
                            first failed prompt. [default: continue-on-error]
  --jitter SPEC             Anti-bot pause between multi-prompt submissions:
                            'MIN-MAX' seconds, a single number for 0-N, or 0
                            to disable. Widen (e.g. 10-30) if runs hit WAF
                            403s. [default: 0.5-1.5; GFLOW_CLI_JITTER_RANGE
                            overrides the default]
  --model [nano2|nano21|nano2.1|nano-2.1|nano2-lite|nano3|nano-3]
                            Image model alias.                [default: nano2]
  --aspect [9:16|16:9|1:1|4:3|3:4|8:1|4:1|21:9|3:2|5:4|1:8|1:4|2:3|4:5]
                            Aspect ratio (the 9 ratios beyond 9:16/16:9/1:1/4:3/3:4
                            route through flow.google.com's aspect dropdown).
                                                              [default: 9:16]
  -n, --count INTEGER       How many images to generate (1-4).  [default: 1]
  --out PATH                Output directory (see "Output paths" below).
  --collection ID_OR_PATH   Move the images into this Flow collection and save
                            them under its path. See "gflow collection".
                            Single-prompt only.
  --project ID              Generate in this EXISTING Flow project instead of a
                            scratch project. Required to reference locked
                            entities/assets in that project. With several
                            prompts, every prompt runs in it.
  --project-name, --project-title TEXT
                            Title for the fresh project gflow creates when
                            --project is omitted (single- or multi-prompt).
  --out-file PATH           Explicit destination file path for the generated asset
                            (e.g., `./out/bird.png`). Overrides automatic filename.
  --reference-entity ID     Flow CHARACTER entity id to reference for character
                            consistency (repeatable; must live in --project).
                            Single-prompt only.
  --reference-entity-name N Display name paired with --reference-entity.
  -t, --tool NAME[:k=v]     Apply a prompt tool before generating, e.g.
                            `creative-director:style=cinema`. Repeatable; applied
                            per prompt on multi-prompt/batch. See "Prompt tools".
  --ui-mode [auto|classic|agentic]
                            On labs.google, auto requests classic unless -i
                            needs agentic. An unavailable mode exits 28.
                            Agentic rules out direct HTTP. UI recovery on
                            flow.google.com can leave the Agent switch off.
                            Single-prompt only. Batch uses GFLOW_CLI_UI_MODE.
  --thinking-level [low|medium|high]
                            Image thinking level in Flow's settings pane (low,
                            medium, or high; when omitted, Flow's existing
                            setting is left untouched). Single-prompt only.
  --resolution [1k|2k]      Native image resolution in Flow's settings pane,
                            Nano Banana 3 only (--model nano3); case-
                            insensitive. When omitted, Flow's existing setting
                            is left untouched. Single-prompt only; always
                            drives Flow's UI.
  --browser-visibility [auto|headless|headed]
                            Browser window policy for this command; overrides
                            GFLOW_CLI_BROWSER_VISIBILITY. auto (default) runs a
                            measured shape headless and the rest headed
                            (docs/BROWSER_MODES.md). Also on `image generate`
                            and `image batch`.
  --profile NAME            Profile name (overrides default).
```

**Models:**

| Alias | Backing model | Notes |
|---|---|---|
| `nano2` (also `nano21`, `nano2.1`, `nano-2.1`) | Nano Banana 2 (`NARWHAL`) | Default. Fast, balanced quality. On `flow.google.com` Flow now offers Nano Banana 2.1 (wire `BELUGA`) in its place, and `nano2` selects it (#958). The `2.1` spellings select the same tier (#1038); a labs request for that tier carries `NARWHAL` (last seen there as Nano Banana 2). |
| `nano2-lite` | Nano Banana 2 Lite (`HARBOR_SEAL`) | Lightweight Nano Banana 2 variant. Its i2i reference cap is a provisional 3 and its daily quota is unmeasured (#787). |
| `nano3` (also `nano-3`) | Nano Banana 3 (`BELUGA_THINKING_MED`) | Higher-resolution Nano Banana 3 variant (`paper_volcano`, #1922). Accepts up to 14 reference images (`gflow` refuses more pre-submit; Flow's composer silently drops a 15th on `ogiZ0b`); Flow's menu exposes `1K`/`2K` and thinking levels (a direct `ogiZ0b` run sends no resolution parameter, and explicit `--resolution` always routes to Flow's UI; measured and contributor-reported direct output sizes are listed in [DIRECT_TRANSPORT](https://github.com/ffroliva/gflow-cli/blob/develop/docs/DIRECT_TRANSPORT.md)). |

**Image resolution (`--resolution 1k|2k`, #1985).** Nano Banana 3's settings pane has a `1k` / `2k`
radio; `--resolution` (on `image t2i` and `image i2i`; MCP `resolution` on `gflow_generate_image`)
selects one by its token and reads the choice back before submitting. Omitted, a run on Flow's UI leaves the pane as
Flow had it: on the one account and pane measured (2026-12-12) that was **2K**, so there a Nano Banana 3
run that does not say otherwise asked for 2K; other accounts were not measured. 2K and 1K draw different daily quotas (Google AI Plus/Pro: 75 a day at native 2K,
150 at native 1K, per [Flow's help](https://support.google.com/flow/answer/16729550)), so an explicit `1k`
is as useful as `2k`. gflow supports the flag with `nano3` only: the Nano Banana 3 pane showed the control, the `nano2` and
`nano2-lite` panes did not. Any other model is refused before a browser
opens (exit 2 on the CLI, a `Resolution Needs Nano Banana 3` error envelope over MCP), and a pane that
renders no such row (an account without it) fails before submit with exit 11, `charged: no`, naming
the groups it showed. An explicit resolution uses Flow's UI. The UI sends the choice in
`Z9cAtf` entry slot 17 (`2` for 2K and `1` for 1K). Acceptance over direct HTTP is unmeasured.

On 29 December 2026, a square Nano Banana 3 image made with `gflow image t2i`,
`--aspect 1:1` and `--resolution 1k` was a 1024×1024 JPEG. On the same account,
the MCP tool `gflow_generate_image` with
`model="nano3"`, `aspect="1:1"` and `resolution="2k"` delivered a 2048×2048 JPEG.
Each request produced one native image without an upscale. The Veo credit balance
stayed unchanged. Image quotas still apply, and other aspect ratios have different dimensions.

`--resolution` accepts a single prompt. The legacy `labs.google` arm and the agent-only
composer refuse it (gflow does not drive a
resolution control there), the experimental `evaluate_fetch`, `bearer` and `sapisidhash` transports
refuse it before submit (exit 11, `charged: no`; their request carries no resolution), and because the request always takes the UI, a Flow media UUID from outside the
`--project` (which only direct HTTP can send) exits 36 with it.

**Multi-prompt shortcut.**

- Positional multi-prompt: `gflow image t2i "p1" "p2" "p3"`.
- `--prompts-file FILE`: UTF-8 text, one prompt per non-empty line, whole-line
  `#` comments skipped.
- `--stdin`: same format as `--prompts-file`.
- Sources are mutually exclusive.
- Output names use `prompt_<prompt-index>_<variation-index>.png`.
- With `-n 4`, each prompt produces four images; the maximum shell shortcut
  fan-out is 50 prompts * 4 = 200 images.
- `--continue-on-error` is default; `--fail-fast` stops after the first failed
  prompt.

**Prompt tools (`-t` / `--tool`).**

A *tool* is a named, single-purpose transform applied to your prompt before generating —
the first built-in is `creative-director`, which rewrites a terse prompt into a richer one
using Google's five-component formula (Subject + Action + Context/Location +
Composition/Camera + Style) via the public Gemini API. `-t/--tool` is **repeatable** and
works on every generation command (`image t2i`/`i2i`/`batch`, `video t2v`/`i2v`/`r2v`/`chain`);
on multi-prompt/batch it is applied per prompt.

- Requires an OpenAI-compatible endpoint: `GFLOW_CLI_LLM_API_KEY` ([Google key](https://aistudio.google.com/apikey)) and/or `GFLOW_CLI_LLM_BASE_URL`.
  The model is set per tool via the TOML `config.model` key (default `gemini-2.5-flash`).
- Graceful: if the key is unset or the API errors, gflow prints a notice and
  generates from your **original** prompt — the run never fails because of a tool
  (each call is bounded by an overall ~60s wall-clock budget).
- The local catalog records **both** the original prompt and the submitted
  expansion (withheld under `GFLOW_CLI_HISTORY_PROMPTS=redacted`), plus every tool step in
  order with its outcome, a failed tool included. `gflow data media ID` shows them.
- Discover and preview tools with `gflow tools list` / `show` / `run` (see the
  **`gflow tools`** section below). Full reference: [TOOLS.md](TOOLS.md) and
  [PROMPT_EXPANSION.md](PROMPT_EXPANSION.md).

```bash
# Rewrite "cat in space" into a detailed prompt with the cinema style, then generate
gflow image t2i "cat in space" --tool creative-director:style=cinema
```

**Output paths.**

> **Output flags.** Use `--out-file PATH` for an explicit destination file path.
> `-o/--output` selects the output format (`-o json|table|id`), aligning with major CLIs such as `kubectl`,
> `gh`, `az`, `gcloud`, and `aws`. Use `--out DIR` for directory output (and `--out-dir DIR` for video).

- **Explicit File (`--out-file PATH`).** Saves the generated asset directly to `PATH` (e.g. `--out-file ./assets/hero.png`). Parent directories are created automatically if they do not exist. With `--count > 1`, images are written as `PATH`'s stem plus `_1`, `_2`, … before the extension (`--out-file hero.png --count 2` → `hero_1.png`, `hero_2.png`); video commands write a single file only. `--out-file` is **single-prompt only** (multi-prompt runs abort with a usage error — use `--out` there) and takes precedence over `--out` when both are passed. The path is a **local filesystem path**; it does not accept `s3://`/`gs://` URLs (cloud output still goes through `GFLOW_CLI_STORAGE_URI`). Passing file paths to `-o/--output` exits 2 with remediation (`use --out-file <path>`).
- **Existing files.** A local output is staged in a temporary file and published with an atomic replace, so an interrupted write keeps the old file. These cases are written in place, which is not atomic: an existing file on macOS; on Linux, a file whose owner or ACL cannot be taken over, or a folder that refuses new files; on Windows, a file held open by another program. A symlink at the output path is replaced by a regular file, and on Linux a read-only file is overwritten. On a mount that refuses to overwrite an existing file (such as some FUSE or SMB mounts), `--out-file` delivery fails with a typed `ConfigurationError` (exit 11) and keeps the staged clip on disk.
- **Default (`--out` omitted).** Files land under `$GFLOW_CLI_OUTPUT_DIR/images/<YYYY-MM-DD>/<media_name>_<n>.png`. The date partition keeps long-running batches navigable.
- **Directory (`--out DIR`).** Files are written flat as `<DIR>/<media_name>_<n>.png` — no date subdirectory.
- **Multi-prompt mode.** Files are written as `prompt_<prompt-index>_<variation-index>.png`; the prompt index and variation index are zero-based.

**Examples:**

```bash
# Single image, default model + 9:16 aspect
gflow image t2i "a serene mountain lake at dawn"

# 16:9 with the higher-quality model
gflow image t2i "neon cyberpunk alley" --model nano3 --aspect 16:9

# 4 variations of a logo at 1:1, written flat into ./logos/
gflow image t2i "variations of a minimalist fox logo" -n 4 --aspect 1:1 --out ./logos

# Three prompts in one warm Flow session/project
gflow image t2i "p1" "p2" "p3" --aspect 16:9 --model nano2-lite

# Text file input: comments and blank lines are ignored
gflow image t2i --prompts-file prompts.txt --fail-fast

# Pipeline input
Get-Content prompts.txt | gflow image t2i --stdin
```

A 4-image run with `--out ./logos/` produces:

```text
./logos/<media_name>_1.png
./logos/<media_name>_2.png
./logos/<media_name>_3.png
./logos/<media_name>_4.png
```

(`<media_name>` is the per-image UUID Flow assigns; the `_<n>` suffix is the 1-based index in the batch.)

## `gflow image i2i`

Generate 1–4 images by blending a text prompt with one or more reference images. Same flag set as `t2i`, plus a required `--ref` (repeatable).

> **Migrated `flow.google.com` accounts (#639):** local-file `--ref` values are supported
> and each uploaded media id is verified in the outgoing `ogiZ0b` body. Without `--project`,
> gflow creates one there first (#864). UUID refs, `@Name` / `--reference-entity` and Agent
> instructions remain unavailable on that host and fail
> before submit rather than silently degrading to T2I.

```text
gflow image i2i PROMPT --ref PATH_OR_UUID [--ref ...] [OPTIONS]

Arguments:
  PROMPT                    Text prompt.                           [required]

Options:
  --ref PATH_OR_UUID        Reference image. Repeat for multiple. [required]
  --provider [flow|gemini]  Gemini is billed to your API key.  [default: flow]
                            See "Images through the Gemini API".
  --model [nano2|nano21|nano2.1|nano-2.1|nano2-lite|nano3|nano-3]
                            Image model alias.                [default: nano2]
  --aspect [9:16|16:9|1:1|4:3|3:4|8:1|4:1|21:9|3:2|5:4|1:8|1:4|2:3|4:5]
                            Aspect ratio (the 9 ratios beyond 9:16/16:9/1:1/4:3/3:4
                            route through flow.google.com's aspect dropdown).
                                                              [default: 9:16]
  -n, --count INTEGER       How many images to generate (1-4).  [default: 1]
  --out PATH                Output directory (same semantics as t2i).
  --out-file PATH           Explicit destination file path (same semantics as t2i).
  --collection ID_OR_PATH   Flow collection for the images (same as t2i).
  --project ID              Generate in this EXISTING Flow project (skip scratch).
  --reference-entity ID     Flow CHARACTER entity id to reference (repeatable;
                            must live in --project). Counts toward the ref cap.
  --reference-entity-name N Display name paired with --reference-entity.
  --browser-visibility [auto|headless|headed]
                            Browser window policy for this command; overrides
                            GFLOW_CLI_BROWSER_VISIBILITY. auto (default) runs a
                            measured shape headless and the rest headed
                            (docs/BROWSER_MODES.md).
  --profile NAME            Profile name (overrides default).
```

**Path-or-UUID semantics.** Each `--ref` value is classified at the CLI boundary:

- **Looks like a Flow asset UUID** (case-insensitive 8-4-4-4-12 hex, e.g. `ddb6ef97-262d-49f4-8269-4a28c0fae6a2`) → resolved through the local catalog (v0.58.0, #529): the asset's recorded Flow display name is searched in the project's reference picker and the **exact UUID tile** is selected — no duplicate upload, no grid scrolling, no UUID/prompt-text searches. A stale cached name self-heals ([#546](https://github.com/ffroliva/gflow-cli/issues/546)): on a picker miss in a known project, one free ~0.5 s listing fetch resolves the *current* name by UUID, the search is retried once, and the catalog is updated (`sync.source = "refresh"`) — a rename in the Flow UI costs one extra request, once. When the tile still can't be reached (different project, no recorded name), the catalog's recorded local file is uploaded instead — only after its byte count and SHA-256 still match the recording; otherwise the run aborts with a typed error rather than attaching the wrong bytes.
- **Anything else** → treated as a local path. The CLI canonicalises it (resolving symlinks once at validation time, closing the symlink-laundering vector where `./hero.png -> ~/.ssh/id_rsa` could exfiltrate secrets), then attaches it — **deduplicated by filename since v0.38.0 (#314):** if the target project's library already holds an asset with the exact same filename, that existing tile is selected in the picker instead of re-uploading, so repeating a ref across runs no longer piles up duplicate library entries. On a picker miss the file is uploaded as before. On flow.google.com, which has no such filename search, the first upload is recorded in the local catalog instead ([#772](https://github.com/ffroliva/gflow-cli/issues/772)): a later run in the same project with the same file (same path, same bytes) mentions that image in place, and if it was deleted from the project since, the file is uploaded again and the new copy recorded. Caveat for the filename match: it is by exact filename only — a *different* image that happens to share the name of one already in the project will be reused, not uploaded; rename the file if you need a fresh upload. (Video `r2v` refs keep upload-only behavior.)

Mix and match in a single call. UUIDs and paths can co-exist on the same command line; order is preserved so `imageInputs[]` matches the order you typed.

**Examples:**

```bash
# Single ref by path (auto-uploaded)
gflow image i2i "make it cinematic, golden hour" --ref hero.png

# Two refs, both by path
gflow image i2i "blend these two compositions" --ref a.png --ref b.png

# Already-uploaded asset by UUID
gflow image i2i "stylize this asset" --ref ddb6ef97-262d-49f4-8269-4a28c0fae6a2

# Mix: one path, one UUID
gflow image i2i "mix references" --ref hero.png --ref ddb6ef97-262d-49f4-8269-4a28c0fae6a2

# 4-image fan-out from one ref, written flat
gflow image i2i "4 variants of this scene" --ref hero.png -n 4 --out ./variants
```

A 2-image run produces files numbered `_1.png`, `_2.png`:

```text
./variants/<media_name_a>_1.png
./variants/<media_name_b>_2.png
```

## Character-consistent images (entity references)

`--reference-entity` makes `image t2i`/`i2i` reference a locked Flow **CHARACTER
entity** (minted via `gflow character create`) so the generated subject stays
on-model across shots — no per-shot prompt wrangling or fragile image refs.

How it works: entities are **project-scoped**, so you must generate **in the
project that owns them** via `--project <id>` (this also means no throwaway
scratch project is created). The CLI attaches each entity through the Flow editor's
resource picker; the submit then carries `referenceEntities`, exactly like the
video R2V path. Entities count toward the same per-model reference cap as `--ref`
images. `--reference-entity` / `--out-file` are **single-prompt only**; `--project` also
works with several prompts, which then all run in that project.

For a *pure* character reference (no starting image) use `t2i` — `i2i` still
requires at least one `--ref`.

```bash
# One locked character, consistent across runs (t2i = no image ref needed)
gflow image t2i "Aria explores a neon market, full body" \
  --project 7fa97443-… --reference-entity 8a77f8cb-… --reference-entity-name Aria \
  --model nano2 --aspect 9:16 -n 3

# Several characters in one scene (each --reference-entity repeatable)
gflow image t2i "Aria and Drako meet at the gate" --project 7fa97443-… \
  --reference-entity 8a77f8cb-… --reference-entity 4ed5cb7f-…

# i2i: a starting image PLUS an entity for the character
gflow image i2i "place this hero in a snowy pass" --ref hero.png \
  --project 7fa97443-… --reference-entity 8a77f8cb-…
```

> Ids are validated at the CLI boundary (letters/digits/hyphens, ≤128 chars).
> The entity must already exist in `--project` (see `gflow character create`).

## Referencing saved assets by name (`@Name` mentions)

Instead of ids or paths, you can reference a saved **Character** — or, on image
paths, a saved media asset — **inline in the prompt** by name, prefixed with `@`.
The mention is resolved against the project's assets, staged through the same
reference machinery as `--reference-entity` / `--ref`, then stripped from the text
the model sees. Shipped in v0.40.0 (#344).

```bash
# One saved Character by name (t2i needs no image ref)
gflow image t2i "@CaptainZoro on a rain-soaked neon rooftop, cinematic" --project <id>

# Two saved Characters in one video prompt (each staged as a reference, cap-checked)
gflow video r2v "@Zoro hands @Mika the sword" --ref sword.png --project <id>
```

**Where `@Name` works** — character mentions on image **and** video; media/asset
mentions on image **only**:

| Path | Character `@Name` | Media/asset `@Name` |
|---|---|---|
| `image t2i` | ✅ | ✅ (in-project asset → `referenceImages`) |
| `image i2i` | ✅ | ✅ |
| `video r2v` | ✅ with at least one `--ref` or `--reference-entity` in the same command (a prompt `@Name` alone is exit 2, #1213); on flow.google.com through the composer's `@` picker, against the active character catalog | ❌ — media-on-video is Phase 3; fails fast with **exit 11** |
| `video t2v` | ✅ where Flow serves labs (not observed this cycle); not ported to the migrated composer yet; on flow.google.com gflow refuses character references before submit (**exit 36**) | ❌ — media-on-video is Phase 3; fails fast with **exit 11** |

Rules:
- **`--project <id>` is required** — mentions resolve against that project's assets.
- A name resolves against **Characters** (`gflow character create`) *and* saved
  media assets; on a name clash the **Character wins**. Matching is
  **case-insensitive**.
- A Character must have **at least one reference image** before it can be tagged,
  or the mention fails early.
- Write a **literal `@`** by doubling it: `@@` → `@` (e.g. `"ping me @@ 5pm"` →
  `ping me @ 5pm`). An `@` glued to a preceding word (`user@host`) is never a
  mention, so emails and handles are safe.
- Ambiguous names fail fast with **exit 11** (`ConfigurationError`), listing the
  colliding assets. An unknown name is **exit 32** (`reference-not-found`) when the
  flow.google.com character catalog loaded, and **exit 11** listing the available
  assets when no flow.google.com catalog was loaded. If the asset catalog itself cannot be loaded you get
  **exit 29** (`MentionIndexUnavailableError`) — so scripts can tell "catalog
  unreachable" apart from "no such name"; on flow.google.com an image mention instead
  falls back to the first word after `@`, and a video mention exits 29.

`@Name` and `--reference-entity <id>` resolve to the **same** wire
(`referenceEntities`) and dedupe against each other: reach for `@Name` for the
inline, by-name path — and `--reference-entity` when you'd rather pin
an explicit entity id in a script. Both are available on `t2i`/`i2i` and on
`video t2v`/`r2v`; `video i2v` takes neither, because its DTO rejects reference
entities (it carries start/end frames instead). `--ref` is different: it
attaches an arbitrary **image** (`referenceImages`), not a saved identity, and can
be combined with a `@Name` for "this identity, in this look".

See [REFERENCE_STRATEGIES.md](https://github.com/ffroliva/gflow-cli/blob/develop/docs/REFERENCE_STRATEGIES.md) for the full decision guide.

## Images through the Gemini API

`gflow image t2i`, `gflow image i2i` and `gflow image generate` take `--provider flow|gemini`.
The default is `flow`. `--provider gemini` calls Google's paid Gemini API with the user's own
key. It needs no `gflow auth login`, profile or browser. No setting changes the default, so API
money is spent only when a command names the provider. `image batch`, `gflow run`, video
commands and the OpenAI-compatible endpoint of `gflow serve` do not take it.

```bash
gflow config set GFLOW_CLI_GEMINI_MEDIA_API_KEY        # hidden prompt, or --stdin
gflow image t2i "a red bicycle" --provider gemini --aspect 16:9
gflow image i2i "make the bicycle blue" --provider gemini --ref bicycle.jpg
```

**Billing.** Google bills each call to the Google Cloud project of that key. No Flow credits are
used. `-n N` makes N separate billed calls, one after another; each image is saved and recorded
before the next call, and the run stops at the first failure.

| `--model` | Gemini API model | Most `--ref` images |
|---|---|---|
| `nano2` | `gemini-nano-banana-2.1` | 10 |
| `nano3` | `gemini-nano-banana-3` | 14 |
| `nano-pro` | `gemini-3-pro-image` | 10 |
| `nano2-lite` | `gemini-3.1-flash-lite-image` | 3 |

The `image4` / `imagen4` aliases are refused. Every `--aspect` value is accepted and the size is always 1K.
`--out` and `--out-file` behave as for Flow, and the extension follows the returned bytes (usually
JPEG). `--json` adds `"provider": "gemini"`, with `"route": "api"` and `"project_id": null`.
When the returned bytes are not a recognised image, the file is renamed to the type the provider
declared, if that gives a different name from the requested one. If that name already exists, the
existing file is kept, the image is saved under the requested name and the result carries a
`declared_suffix_kept_existing` warning (`declared_suffix_unverified` when the cloud check for that
name fails; the same warnings appear in the MCP `warnings`). When the declared type matches the
requested name, nothing is renamed and no name check runs.

Every saved PNG, JPEG, WebP and GIF is then checked. With Pillow installed (for example through the
`[chain]` extra) its pixels are decoded, for an animation those of the first frame; without it, or when
Pillow's error does not prove bad pixels, only its container is (for a GIF, only the header). A file that
fails stays at its output location and is catalogued when the catalog can be written, no second request is sent, and the
run ends with `WireFormatError` (by default exit 7, `charged: yes`; exit 80 when `-n` saved an earlier image).

**References.** A local `--ref` file is sent with the request: PNG, JPEG or WEBP, at most 14 MB
in total. References are sent in the order the `--ref` options are given. A media id names an image in the local catalog, made by either provider, and its local
copy is sent. When the only reference is an image the Gemini API made with the same model and
stored, and storage is still on, gflow sends the earlier interaction id instead of the file. This
saves the upload but is billed the same as sending the image (measured: 1140 input tokens against
1133). If Google no longer has that interaction (HTTP 404), gflow sends the local copy once.

**Storage and privacy.** Storage is on by default: Google keeps each interaction, including the
prompt, the reference images and the result, for 55 days on the paid tier (configurable in AI
Studio to 7, 14, 28 or 55 days) and 1 day on the free tier.
`GFLOW_CLI_HISTORY_PROMPTS=redacted` affects the local history only and does not limit what
Google stores. To turn storage off for later requests:

```bash
gflow config set GFLOW_CLI_GEMINI_STORE false
```

**Flow-only features.** Projects, characters, instruction cards and scenes belong to Flow. With
`--provider gemini` the following stop the command with exit 11 before any network call:
`--profile`, `--project`, `--project-name`, `--reference-entity`, `--reference-entity-name`,
`@Name` mentions, `--instruction`, `--ui-mode`, `--thinking-level`, `--transport`, `--tool`,
`--browser-visibility`, several prompts, `--prompts-file` and `--stdin`. A project set in the
configuration is ignored.

**Media ids.** Gemini images are recorded in the local catalog under the reserved profile name
`gemini.api`. Their ids work with `gflow image i2i --provider gemini --ref ID` and with the local
catalog commands, such as `gflow data media ID` (without `--check`). Flow commands refuse them
before any upload or submit: Flow `image i2i`, `image upscale`, `image layers`, `image svg`,
`instructions`, `video i2v` frames, `video extend`, `video edit`, `video upscale`,
`media trash`, `media restore` and `data media --check`.

Errors, `charged` values and partial results are listed in
[ERRORS](ERRORS.md#gemini-api-images).

## `gflow image batch`

Generate multiple images from a single manifest file. The format is dispatched by file extension (`.json` or `.tsv`). `--browser-visibility auto|headless|headed` overrides `GFLOW_CLI_BROWSER_VISIBILITY`; a batch drives Flow's UI, so `auto` runs it headed ([BROWSER_MODES.md](BROWSER_MODES.md)).

### TSV manifest

Tab-separated columns. Only `prompt` is required; remaining columns fall back to the CLI defaults.

```
prompt<TAB>count<TAB>aspect_ratio<TAB>model
```

Lines starting with `#` and blank lines are skipped. Example: [`test_assets/sample_batch.tsv`](https://github.com/ffroliva/gflow-cli/blob/develop/test_assets/sample_batch.tsv).

```tsv
a small calico kitten sitting on a windowsill
a watercolor sunset over rolling hills	2	16:9
an isometric pixel-art bakery	1	1:1	nano2
```

### JSON manifest

`gflow image batch` refuses any `ref` or `reference_entity` in a row (exit 11) —
`"ref": "batch:N"` and local files included. Use `gflow run --config`
([earlier row](#referencing-an-earlier-row), [local file](#referencing-a-local-file)).

```json
[
  {"text": "a small calico kitten sitting on a windowsill"},
  {"text": "a watercolor sunset over rolling hills", "count": 2, "aspect_ratio": "16:9"},
  {"text": "an isometric pixel-art bakery", "count": 1, "aspect_ratio": "1:1", "model": "nano2"}
]
```

Example: [`test_assets/sample_batch.json`](https://github.com/ffroliva/gflow-cli/blob/develop/test_assets/sample_batch.json).

### Session behaviour

All prompts in a batch share one Flow project. The editor is opened once and stays mounted; the transport is **strictly serial** — each prompt is configured, submitted, and its generation awaited before the next prompt is submitted, so only one generation is in flight at a time. The small random pause between submissions (default 0.5–1.5 seconds; tune with `--jitter` or `GFLOW_CLI_JITTER_RANGE`) is a **submission-cadence anti-bot-detection measure** on top of that serial rhythm. The command returns once every row has resolved (success or failure). See [DEBUGGING § WAF cadence](DEBUGGING.md#waf-cadence) for when to widen the range.

### Flags

- `--continue-on-error` / `--fail-fast` — keep going past row failures or stop at the first one (default: `--continue-on-error`, matching the CLI flag default). On fail-fast, already-completed images are downloaded before the error is surfaced.
- `--jitter SPEC` — anti-bot pause between submissions: `MIN-MAX` seconds (e.g. `10-30`), a single number for `0`–`N`, or `0` to disable. Default `0.5-1.5`; widen if runs hit WAF 403s. `GFLOW_CLI_JITTER_RANGE` overrides the default, the flag beats both.

### Limits

- `MAX_BATCH_PROMPTS = 5` (defined in `src/gflow_cli/image_batch.py`). To raise, edit the constant.

### Batch exit codes

- `0` — all rows succeeded.
- `1` — invalid manifest (file not found, parse error, unknown aspect/model).
- non-zero (other) — transport-level failure.

### Observability

`gflow image batch` emits four structlog events per run, useful for debugging throttling regressions:

- `image_batch.submission_attempt {row_idx, prompt_hash, aspect, model, jitter_enabled, t_since_prev_submit_ms, project_id}`
- `image_batch.submission_result {row_idx, outcome, latency_ms, ...}`
- `image_batch.row_completed {row_idx, file_path, sha256_prefix}` (per image)
- `image_batch.inter_submission_latency_ms {row_idx, latency_ms}` (fires from row 1 onward)

> **Shared video flags** (`t2v` / `i2v` / `r2v`):
> `--model [omni-1.2-flash|omni-1.2|veo-lite|veo-lite-lp]`
> (omit → Flow's current UI default), `--duration [3..15]` (4/6/8 for Veo 3.1;
> every integer 3–15 for omni-1.2-flash (at most 10 with `--end-frame`); 4/6/8/10
> when `--model` is omitted),
> `--count INTEGER` (1–4; >1 multiplies credit cost), `--aspect [9:16|16:9]`,
> `--profile NAME`, `--out-dir DIR` (default `tmp/`), and `--max-credits INTEGER` (hard
> per-command cap; defaults to `GFLOW_CLI_MAX_CREDITS`).
>
> **Retired models ([#2068](https://github.com/ffroliva/gflow-cli/issues/2068)).** Flow has retired
> `omni-flash`, `veo-fast`, `veo-quality`, `nano-pro` and `image4`. gflow no longer offers them, and a
> Flow run that names one is refused before submit (exit 11, `charged: no`) with the replacement to
> use. `movie run` and image batches check every model still to be generated first, so nothing is
> created or billed. `video chain` accepts Veo models only: it refuses `--model omni-flash` with
> exit 2 and an `omni-flash` link with exit 17, also before anything is billed. gflow never switches models itself, since price and output differ.
> `nano-pro` still works with `--provider gemini`.
>
> When Flow dates another model, a run that uses it logs `model.retiring` on stderr (MCP: a `warnings`
> entry), and `gflow models` shows the date. From that date, once a gflow release
> carries it, the run is refused the same way when the
> profile's catalog snapshot (written by `gflow models`, `gflow_list_models` or `gflow doctor`, used
> for 24 hours) is complete and no longer lists the model. See
> [KNOWN_ISSUES](KNOWN_ISSUES.md#models-flow-has-retired).
>
> **`--duration` support across models**: Flow's settings
> popover is model- and cohort-conditional: Veo 3.1 models accept `4s/6s/8s` where the current Flow account/cohort exposes
> those controls (positive capture: a third, contributor-owned account on `labs.google`, 2026-09-04, PR #650;
> the historical negative matrix on `my-profile` remains valid for its cohort).
> 10s and longer needs `omni-1.2-flash` (above 10 needs a
> Google AI plan, else exit 11 before submit) and no `--end-frame` (with one, Omni 1.2 stops
> at 10s: Flow drops the end frame above that and bills a start-only clip). Passing `--duration 10` with a Veo model
> fails fast with exit 2 before any browser work. On a cohort where Flow renders no
> duration control for Veo, omit `--duration` to accept Flow's default.
> `--count` is enforced **fail-closed**: if Flow's count control cannot be
> located (selector drift), the run refuses with exit 23 *before* submitting
> instead of proceeding on Flow's sticky default (typically x2) and silently
> changing what the run bills.
> `t2v`, `i2v`, `r2v`, `video chain`, and `video extend` additionally take `--out-file PATH` (explicit file destination).
> `video chain` writes link i's clip to `<stem>_<i><suffix>` next to PATH (`--out-file out/clip.mp4` gives `out/clip_1.mp4`, `out/clip_2.mp4`, …), numbered over the whole manifest even for one link, so `--resume-from` writes the remaining links under the names a full run would; seed frames stay under `--out-dir`, and `--json` and the catalog report the numbered paths. An existing file or folder at a numbered path is never replaced: that clip, like one whose move fails, stays at its `--out-dir` path, is recorded there, and a warning names it ([#1293](https://github.com/ffroliva/gflow-cli/issues/1293)).
> For `t2v`, `i2v` and `r2v` the mp4 lands at `<output_file>` or `<out-dir>/<media_id>.mp4`.
>
> **`i2v` model rules (issues #125 / #626):** every model supports i2v with a **start frame** and with an **end frame**
> (`--end-frame`, first+last interpolation). The **default is `veo-lite`** (not
> Flow's UI default) because it is the cheapest, not because of any capability
> edge.
> History: Omni 1.1 Flash was excluded from i2v entirely after a 2026-05-30 wire
> capture showed Flow silently dropping the frames and billing the run as
> text-to-video. A 2026-08-03 route-aborted re-capture
> (`scripts/dev/capture_i2v_intercept_submit.py --model omni-flash
> --start-only`) proved Flow now routes omni + start frame to
> `batchAsyncGenerateVideoStartImage` with the frame bound, and a live x1
> 10s generation confirmed the output interpolates from the start frame. The
> end frame followed once Flow shipped first+last for Omni 1.1 Flash: on
> 2026-09-02 the same probe without `--start-only` captured
> `batchAsyncGenerateVideoStartAndEndImage` with both `startImage` and
> `endImage` non-null, reproduced on two accounts at zero credits (#626).
> Instead of a static per-model table, gflow now checks the route Flow
> **actually used** after submit: a run whose end frame was silently dropped
> fails loudly rather than reporting a clip that ignored it as a success.

**Per-command credit cap (#1355).** Billed video commands (`video t2v`/`i2v`/`r2v`/`generate`,
`video chain`/`extend`, and `movie run`) accept `--max-credits N`. `GFLOW_CLI_MAX_CREDITS=N`
sets the default; an explicit flag wins. Use `--no-max-credits` to ignore the environment
default for one CLI command. MCP calls use the environment default when `max_credits` is
omitted, and cannot clear that default for one call. On the migrated classic composer gflow reads the
integer from Flow's settings-pane quote before upload or submit. If the quote is unreadable,
or exceeds the cap, the command refuses with `CreditCapExceededError` (exit 45) and reports
`charged: no` when nothing was submitted. Chain, extend, and movie runs count prior quoted
spend against the same cap. On routes without a measured pre-submit quote, a set cap refuses
closed with exit 45. Image commands do not accept this option.

## `gflow video t2v`

Generate a video from a text prompt only. On Flow's agent-only composer (#799), t2v runs
through the agent driver (one 9:16 or 16:9 clip); see [`GFLOW_CLI_AGENT_CONFIRM`](CONFIGURATION.md#gflow_cli_agent_confirm). On Flow's 2026-11-20 build an account with no Agent switch is still reported as selector drift (exit 23) before submit: none has been observed there ([#1387](https://github.com/ffroliva/gflow-cli/issues/1387)).

```text
gflow video t2v PROMPT [--model] [--duration] [--resolution] [--count] [--aspect] [--ui-mode] [--browser-visibility] [--profile] [-t/--tool] [--project] [--out-dir] [--out-file]

Options:
  --resolution [360p|720p]
                        Video resolution ('360p' or '720p', supported on omni-1.2-flash; on any other
                        model, or on the labs editor, the run stops before submit with exit 11
                        and no credits spent).
                        Omit for Flow's default.
  --out-file PATH       Explicit destination file path for the generated asset
                        (e.g., `./out/clip.mp4`). Overrides automatic filename.
  --project ID          Generate in this EXISTING Flow project instead of a
                        scratch project (see "Sharing one project across calls").
  --ui-mode [auto|classic|agentic]
                        Auto and classic allow direct HTTP. The labs.google
                        UI requires the classic editor (exit 28 if unavailable).
                        UI recovery on flow.google.com can leave Agent off.
                        The CLI rejects agentic (exit 2). Also on video i2v.
  --browser-visibility [auto|headless|headed]
                            Browser window policy for this command; overrides
                            GFLOW_CLI_BROWSER_VISIBILITY. auto (default) runs a
                            measured shape headless and the rest headed
                            (docs/BROWSER_MODES.md). Also on `video i2v`,
                            `video r2v`, `video generate` and `video extend`.
```

> **Two Flow frontends (#639).** Under the default `GFLOW_CLI_FLOW_HOST=auto`, `t2v` with
> `--project <id>` runs on Flow's migrated `flow.google.com` host on every account; without
> `--project`, gflow first creates a project — through labs.google where that route answers,
> otherwise on flow.google.com ([#864](https://github.com/ffroliva/gflow-cli/issues/864)) —
> and the run then routes exactly as if you had passed it. `i2v` runs there too — from local
> `--initial-frame` / `--end-frame` files **or** image UUIDs the local catalog
> records in the same `--project` ([#1542](https://github.com/ffroliva/gflow-cli/issues/1542),
> caption optional since #2280; an image inside a collection must first be moved out with
> `gflow collection move`;
> see [`gflow video i2v`](#gflow-video-i2v)) — as does
> `r2v` from local `--ref` files (see [`gflow video r2v`](#gflow-video-r2v)). A frame
> given by a cross-project UUID or `@Name`, and video character references outside `r2v`,
> are not ported to the migrated composer yet; `r2v` takes a character with
> `--reference-entity` paired with `--reference-entity-name` (#723). `image t2i` and local-file `image i2i` also run on a moved
> account, and on images a character can be tagged with `@Name` or `--reference-entity`
> (see [REFERENCE_STRATEGIES § flow.google.com](https://github.com/ffroliva/gflow-cli/blob/develop/docs/REFERENCE_STRATEGIES.md#on-flowgooglecom-images-and-video-r2v-723)). An image `--ref <uuid>` is referenced in place, with no upload, when the
> local catalog records that image in the same `--project`
> ([#995](https://github.com/ffroliva/gflow-cli/issues/995); with `nano3` at count 1, 1 or 2
> distinct captioned in-project UUIDs also route over direct HTTP across the five classic measured
> aspects); one with no stored caption is refused
> on the UI path with exit 36. An uncaptioned in-project UUID can be sent over direct HTTP with
> the stand-in caption `image`, as the only reference: with `nano2` at one of the five classic
> measured aspects (count 1–4), or with `nano2-lite` or `nano3` at `9:16`, count 1
> ([#2111](https://github.com/ffroliva/gflow-cli/issues/2111)), and only
> when the request can go direct (no `--thinking-level`, no explicit `--resolution`, no `--ui-mode agentic`; see
> [DIRECT_TRANSPORT](https://github.com/ffroliva/gflow-cli/blob/develop/docs/DIRECT_TRANSPORT.md)). A dropdown ratio cannot go direct, so it is refused too (exit 36). Image UUIDs from another project, or ones
> gflow never catalogued, are sent by media id over direct HTTP only
> ([#933](https://github.com/ffroliva/gflow-cli/issues/933)): with `nano2`, 1 reference at one of
> the five classic measured aspects (`9:16`, `16:9`, `1:1`, `4:3`, `3:4`; count 1–4) or 2 to 4
> distinct captioned references at `9:16` and count 1; with `nano3`, 1 reference at `9:16` or 2 to 5
> distinct captioned references at `3:4` (count 1); with `nano2-lite`, 1 reference at `9:16` and
> count 1 ([#1906](https://github.com/ffroliva/gflow-cli/issues/1906), [#1922](https://github.com/ffroliva/gflow-cli/issues/1922), [#2142](https://github.com/ffroliva/gflow-cli/pull/2142)), and never with
> `--thinking-level` or `--resolution` (`nano3` only, [#1985](https://github.com/ffroliva/gflow-cli/issues/1985)), which send the request to Flow's page, where such a reference is refused; an id Flow does not
> find on the account exits 32 (`next_action: fix_input`). Any other UUID request, and
> instruction/Imagen-4 image forms, still exit 36. `flow.google.com` forces the migrated composer,
> `labs.google` switches it off — see [CONFIGURATION § GFLOW_CLI_FLOW_HOST](CONFIGURATION.md#gflow_cli_flow_host).

```bash
gflow video t2v "Slow cinematic push-in toward a candle flame"
gflow video t2v "Aerial shot of a coastline at sunset" --aspect 16:9 --out-dir ./out
gflow video t2v "A neon city timelapse" --model omni-1.2 --duration 10 --count 2
# Apply the creative-director tool (cinematic style) before generating
gflow video t2v "a dog surfing" --tool creative-director:style=cinematic
```

`-t` / `--tool` applies a prompt tool before generating — see
[prompt tools](#gflow-image-t2i) under `image t2i` for the full contract
(requires `GFLOW_CLI_LLM_API_KEY` and/or `GFLOW_CLI_LLM_BASE_URL`; degrades gracefully to the original prompt).

## `gflow video i2v`

Generate a video from an INITIAL frame (+ optional END frame) and a motion prompt.
Each frame is a local PNG/JPEG **or the media UUID of an existing in-project asset**
(#287 — the asset is selected in place, no duplicate upload; pair with `--project`
so the UUID's project is the one being generated in). A local file is bound into
the editor's frame slot via the media dialog, then Flow fires
`batchAsyncGenerateVideoStartImage` (initial only) or `…StartAndEndImage`
(initial+end interpolation).

> **On Flow's migrated `flow.google.com` host (#639)** — a moved account, or
> `GFLOW_CLI_FLOW_HOST=flow.google.com` — both **local** files and **in-project image UUIDs**
> are served for `--initial-frame` and `--end-frame` (including mixed local + UUID pairs,
> [#1542](https://github.com/ffroliva/gflow-cli/issues/1542)):
>
> - **Default shape (direct HTTP, since v0.108.0):** a local `--initial-frame` at 9:16 with
>   the default Veo 3.1 Lite model and no `--duration`, `--resolution`, `--end-frame`, or
>   `--max-credits` uploads the frame and submits over direct HTTP with a headless browser
>   ([DIRECT_TRANSPORT](https://github.com/ffroliva/gflow-cli/blob/develop/docs/DIRECT_TRANSPORT.md)).
> - **Local files (UI route):** other local start-frame shapes and local `--end-frame`
>   interpolation upload the file through the editor's own Upload entry (it stays in the
>   project's library like any upload — a second run uploads it again), find it in the Frames
>   picker under its run-unique upload name (`hero.png` uploads as `hero-a1b2c3d4.png`, #792),
>   and refuse to submit unless the app's own submit body carries that media id with an
>   i2v/interpolation model key (exit 7 otherwise, aborted before send so nothing is billed,
>   #1178).
> - **In-project image UUIDs (UI route, #1542):** when the local catalog records the UUID in
>   the target `--project` (a Flow caption extends picker search across the project, #2280;
>   without one, gflow matches only the recent options the unfiltered picker offers by
>   `/asb/<token>`, so older uncaptioned frames exit 32 and need a caption or a local file),
>   gflow reads its `/asb/<token>` from the
>   project grid (reloading up to ~90 s, plus at most one reload cycle, for a just-generated
>   tile; a live tile not rendered in the grid also times out with exit 32), binds the
>   matching option in the Frames picker with **zero `maseQ` upload** (on mixed local + UUID
>   pairs, only the local frame uploads), and asserts the outgoing `eb1hJf`/`nprQif` submit
>   body carries the exact UUID(s). Cross-project UUIDs still exit 36 at
>   zero cost before submit; `@Name` frames fail earlier with a CLI usage error (exit 2,
>   path does not exist). An account served labs.google keeps the labs driver for unported
>   forms.

```text
gflow video i2v --initial-frame INITIAL [--end-frame LAST] PROMPT [--model] [--duration] [--resolution] [--count] [--aspect] [--ui-mode] [...]

# Back-compat positional form (still supported):
gflow video i2v IMAGE PROMPT [--end-frame LAST] [...]

Arguments:
  PROMPT  Motion prompt.  [required]

Options:
  --initial-frame PATH|UUID  Initial frame to animate: local image path or in-project
                             asset media UUID. Canonical form; replaces the positional IMAGE.
  --end-frame PATH|UUID      Optional end frame — Flow interpolates initial frame -> end frame.
  --resolution [360p|720p]   Video resolution ('360p' or '720p', supported on omni-1.2-flash; on any other
                        model, or on the labs editor, the run stops before submit with exit 11
                        and no credits spent).
                             Omit for Flow's default.
  --project ID               Generate in this EXISTING Flow project instead of a
                             scratch project (see "Sharing one project across calls").
  --browser-visibility [auto|headless|headed]
                             Browser window policy for this command; overrides
                             GFLOW_CLI_BROWSER_VISIBILITY (docs/BROWSER_MODES.md).
  --out-file PATH            Explicit destination file path for the mp4 (parents
                             auto-created; overrides --out-dir).
```

```bash
gflow video i2v --initial-frame ./hero.png "Slow camera arc, soft golden light"
gflow video i2v --initial-frame ./first.png --end-frame ./last.png "morph between scenes" --model veo-lite
# Reference an existing in-project asset by media UUID (picker-selected via its
# catalog display name + exact-UUID tile since v0.58.0/#529; no re-upload):
gflow video i2v --initial-frame d6f1927a-3eae-4626-bc90-9a6ea7637bab "pan left" --project f6caf027-...
# Back-compat positional form:
gflow video i2v ./hero.png "Slow camera arc, soft golden light"
```

When a positional image and `--initial-frame` name different images (files or media IDs), `--initial-frame` wins and gflow warns on stderr which image it ignored. With `--initial-frame`, a lone positional argument is the PROMPT. An image file or media ID where the PROMPT belongs stops with exit 2 before anything is sent; `video t2v`, `video r2v`, `video extend`, `video edit`, `image t2i`, `image i2i` and `image svg` apply the same rule.

Local frame files follow the [`gflow image upload`](#gflow-image-upload) rules (header check,
20 MB cap), and a UUID must be catalogued in the same `--project` (exit 36 otherwise, see
[exit codes](#exit-codes)). Start+end submits were measured with Veo 3.1 Fast and Lite, and with
Omni 1.2 (which accepts at most 10 s with an end frame); Veo 3.1 Quality uses the same key family
as Fast but was not run live (#1594). On an account Flow served `flow.google.com`, the composer
accepted a 768×1376 portrait start with a 1376×768 landscape end at `--aspect 9:16`, and two
768×1376 portrait frames at the same aspect; it showed no warning in either case. A pair of
portrait frames was also accepted at `--aspect 16:9`, with no warning. On 2026-12-08, the aborted
`nprQif` bodies carried both media UUIDs, the selected aspect code (1 for portrait, 2 for
landscape), and a crop tuple for each frame: the mixed-ratio request kept the portrait start at
`[null, null, 1, 1]` and cropped the landscape end to `[null, 0.341796875, 1, 0.658203125]`; the
portrait pair at `16:9` used `[0.341796875, null, 0.658203125, 1]` for both frames. Both same-ratio
portrait frames used `[null, null, 1, 1]`. The bodies were aborted before leaving the browser, so
Flow's server-side acceptance is unmeasured. Text-to-image has no size option and returned 768×1376 for every portrait it produced. The comparison was completed with two locally
created and uploaded solid-colour PNGs: a 720×1280 start and a 1080×1920 end. Both bound in
the project at `--aspect 9:16`; the aborted `nprQif` body carried portrait aspect code `1`
and `[null, null, 1, 1]` crops for both frames. No warning element was present. The body was
aborted before leaving the browser, so server-side acceptance remains unmeasured.

Exit codes specific to this surface: **7** — Chrome lost the upload's reply and the
readback could not prove the upload saved (`RpcResponseUnavailableError`; check the
project before re-running); **27** — the upload of a local frame file failed
(`MediaUploadRejectedError`; follow its `next_action`: `fix_input` means Flow refused the
file, so try re-encoding, e.g. `ffmpeg -i in.jpg -q:v 2 -map_metadata -1 out.jpg`, or
reference the asset by UUID, or, when the message says a dialog was already open, close that
dialog by hand; `reconcile` means Flow may already hold it, so look in the project for the
`upload="<name>"` the message gives (a copy there is not in the local catalog, so re-running
is the simple path); `retry` means nothing reached Flow, so re-run; `retry_after` means wait
out Flow's upload quota or rate limit; `none` means read the dialog Flow opened, #1914); **9** — on `labs.google`, a frame UUID could not be located in the
project's media picker **and** had no integrity-verified local fallback to upload
(`TransportTimeoutError`; wrong `--project`, foreign UUID, or the recorded
local file is missing/changed — since v0.58.0 a reachable verified local file
rescues a picker miss instead of failing); **32** — on `flow.google.com` (#1542),
a same-project frame UUID's tile did not appear in the project grid within ~90 s or
was missing/ambiguous in the Frames picker (`ReferenceNotFoundError`; no local-file
upload fallback).

## `gflow video r2v`

Reference-to-video (Flow "ingredients"): condition a generation on reference
images, saved characters, or both. At least one `--ref` or `--reference-entity` is
required; with neither the command is a usage error (exit 2), the same rule as the MCP
tool's `mode="r2v"`. A video clip is not a reference: a clip in `--ref` exits 2 before any
browser starts and names `gflow video edit <clip> "<prompt>" --ref <image>` (#1540). Per-model cap, counting images and characters together:
`omni-1.2-flash` ≤7, the `veo-*` models ≤3. On flow.google.com a `--reference-entity`
without its `--reference-entity-name` is refused before submit (exit 36). Fires
`batchAsyncGenerateVideoReferenceImages`.

```text
gflow video r2v PROMPT [--ref IMG ...] [--reference-entity ID [--reference-entity-name NAME] ...] [--model] [--duration] [--resolution] [--count] [--aspect] [...]

Options:
  --ref PATH                Reference image; up to 7 (omni-1.2-flash) / 3 (veo), images + characters.
  --resolution [360p|720p]  Video resolution ('360p' or '720p', supported on omni-1.2-flash; on any other
                        model, or on the labs editor, the run stops before submit with exit 11
                        and no credits spent).
                            Omit for Flow's default.
  --project ID              Generate in this EXISTING Flow project instead of a scratch
                            project (see "Sharing one project across calls").
  --browser-visibility [auto|headless|headed]
                            Browser window policy for this command; overrides
                            GFLOW_CLI_BROWSER_VISIBILITY (docs/BROWSER_MODES.md).
```

```bash
gflow video r2v "a knight in this armor walks forward" --ref armor.png
gflow video r2v "blend these worlds" --ref a.png --ref b.png --ref c.png --model omni-1.2
gflow video r2v "she waves at the camera" --reference-entity <entityId> --reference-entity-name Ana
```

> **On Flow's migrated `flow.google.com` host (#639)** — a moved account, or
> `GFLOW_CLI_FLOW_HOST=flow.google.com` — only **local `--ref` files** are served, with
> `--project <id>`. Each file is uploaded through the editor's own Upload entry under a
> **run-unique** name — `hero.png` uploads as `hero-a1b2c3d4.png` (#792), so re-using the
> same reference across runs cannot bind an earlier copy — (the same
> path i2v uses, so it stays in the project's library like any upload) and then attached as
> an `@` **mention** in the prompt — references are not a chip slot on this host. A run
> whose references have not all attached is refused **before** submit (exit 32), and the
> app's own submit body must carry every uploaded media id with a reference-to-video model
> key (exit 7 otherwise, aborted before it is sent, so nothing is billed, #1178; see exit 7) — sent, that
> would have been a full-price clip with none of your references on it. A character entity is attached there through the composer's `@` picker when
> `--reference-entity` is paired with `--reference-entity-name` (#723), and its chip is
> verified before submit; an id without a name exits 36. A video `@Name` resolves against
> the active character catalog and attaches the same way; if that catalog cannot be read,
> it exits 29.
>
> **`--duration` on `r2v`:** Veo and unspecified models retain the 8s
> safety policy (exit 11 for other values): shorter Veo requests measured on
> 2026-09-06 dropped references and submitted text-to-video instead. Because the
> editor remembers its last duration, omitted r2v duration still pins 8s.

### Omni 1.2 Flash durations

Use explicit `--model omni-1.2-flash` (alias `omni-1.2`) with `video t2v`, `i2v`
or `r2v`. It accepts every integer `--duration` from 3 through 15, and optional
`--resolution 360p` or `720p`. Start+end `i2v` (`--end-frame`) works since v0.96.1 and stops
at 10: above that Flow
drops the end frame and bills a start-only clip, so gflow exits 2 before any upload. The short MCP and manifest aliases `omni` and `flash` select Omni 1.2 Flash (#1379); model defaults are unchanged.
On flow.google.com the driver binds the `flow-duration-slider` index and reads
back the displayed seconds. Missing/changed controls and unavailable durations
fail before Send; free accounts offer 3–10, Google AI plans offer 3–15.
`r2v` without an explicit duration pins 8 seconds. Agent-only and chained Omni
1.2 generation remain unsupported; this change adds no extend/edit operation.

```bash
gflow video r2v "a continuous scene" --ref scene.png \
  --model omni-1.2-flash --duration 15 --resolution 360p
```

## `gflow video edit`

Video-to-video editing on `flow.google.com` (RPC `jIps6`, Omni models only, default `omni-1.2`).
Accepts either a local video file (`.mp4`, `.m4v`, `.mov`, `.3gp`, `.avi`,
up to 1 GB) or an existing Flow clip media UUID, plus 0–5 `--ref` local reference images
and optional `--count 1..4` with a local file.

```text
gflow video edit SOURCE PROMPT [--ref IMG ...] [--model {omni-1.2|omni-1.2-flash}] \
  [--aspect {9:16|16:9}] [--resolution {360p|720p}] [--count 1..4] [--max-credits N] \
  [--project ID] [--out-dir DIR] [--out-file FILE] [--json]
```

```bash
# Edit a local video file with reference image guidance (Main Composer Ingredients)
gflow video edit clip.mp4 "shift lighting to warm golden lantern glow" \
  --ref palette.png --resolution 720p --max-credits 15 --json

# Iteratively edit an existing Flow video clip in place via the Clip Editor
gflow video edit 11111111-2222-3333-4444-555555555555 "add light drifting snow" \
  --project <project-id> --max-credits 15 --json
```

Flow keeps the source clip's media id when it edits an existing clip. The edited mp4 is saved as
`<media_id>_edit-<tag>.mp4`, so the source clip's file is not replaced.

A local file is uploaded with Flow's toolbar uploader and attached in the main composer's
Ingredients mode; a media UUID is edited in the clip editor. Uploaded clips and references are
attached through the `@` picker under a run-unique name once Flow has processed them (up to
90 seconds each). Flow's one-time "rights to use this
video" dialog is never accepted for you: accept it once by hand in Flow.

The settings are applied twice for a local file: once before anything is attached, and once
after, so they are in place as the request will be sent (and so the quote for `--max-credits`
can be read). On some accounts Flow's settings pane has no model picker once a clip is attached.
The first pass has already chosen the model, so when the second pass finds no picker button at
all, gflow logs `migrated_video_edit.model_picker_absent_after_attach` and goes on; the submitted
`jIps6` is still checked for its model family, and that check is the guard on this path. A picker
that is present but hidden or misbehaving, or the same missing picker before attaching, still
exits 23 before the submit.

### Flags

| Flag | Meaning |
|---|---|
| `SOURCE` | A Flow media UUID (a clip in the project) or a local `.mp4`/`.m4v`/`.mov`/`.3gp`/`.avi` file of up to 1 GB |
| `--ref PATH` | Local file SOURCE only: local reference image, repeatable, up to 5, attached in order (Flow drops references past 5 on `jIps6`). With a media UUID, `--ref` exits 11 (not ported yet); run `gflow data download MEDIA_ID --out DIR` and pass the downloaded file as SOURCE |
| `--model` | `omni-1.2` (default) or `omni-1.2-flash`; Flow edits with Omni models only. On an existing clip the editor may offer no model choice and show one model; another model is then refused (exit 11, nothing submitted) |
| `--aspect 9:16`\|`16:9` | Local file only: output aspect; omitted, Flow's current setting is kept. A clip is edited in its own aspect; a different `--aspect` exits 36 before the submit |
| `--resolution 360p`\|`720p` | Omitted, Flow's current setting is kept. `360p` needs a local file (the clip editor has no 360p toggle, exit 36 before any click) |
| `--count N` / `-n` | Local file only (`1–4`, default `1`): number of edited clip variants to generate in one submit ([#1948](https://github.com/ffroliva/gflow-cli/issues/1948)). When some requested clips fail, time out before terminal status (`outcome: "unknown"`), or fail relocation while at least one succeeds, the command still downloads succeeded clips, prints `Saved X/N clip(s):` (`--out-file` numbers files `_1`..`_N`), adds `partial: true`, `requested`, `returned`, `failed_count`, optional `pending_count`, `missing_media_ids`, `charged: "yes"`, `next_action: "reconcile"`, `results[]`, `local_paths`, and `media_ids` in `--json` (`request.count` is emitted for multi-variant edits and omitted for default `count=1`), and exits **80**; fails (exit 1) when 0 variants are delivered. `count > 1` with a media UUID exits 36 before any upload |
| `--max-credits N` | Refuse (exit 45, `charged: no`) unless Flow's pre-submit quote is readable and at most `N`. It is read once the settings (`x1`..`x4` quote scaling was measured on the main generation composer in [docs/superpowers/spikes/2026-11-20-credit-quote-before-submit.md](https://github.com/ffroliva/gflow-cli/blob/develop/docs/superpowers/spikes/2026-11-20-credit-quote-before-submit.md)), the clip, and the references are in place, and only after it has held one value for 3 seconds. On an existing clip (a media UUID) Flow may show the price only while the submit button is hovered, and it is read there. Default: `GFLOW_CLI_MAX_CREDITS`; `--no-max-credits` ignores it |
| `--project ID` | The project owning a `MEDIA_ID` (else the catalog's record, else `GFLOW_CLI_PROJECT`); optional for a local file |
| `--project-name NAME` | Local file: the name of the project created when none is given |
| `--tool NAME` | Prompt tool applied before submission (as on `video t2v`) |
| `--out-dir DIR` / `--out-file FILE` | Where the edited mp4 is written |
| `--json` / `--output-format` | Machine-readable result, or the media id only |

Refusals that cost nothing, all before any project is created or anything is uploaded: a
`SOURCE` that is neither a media UUID nor an existing file, or a missing `--ref` (exit 2, a
usage error), a file that is not a supported video or image or is over the size limit
(exit 11), a media UUID with no known project (exit 11), `--ref` with a media UUID (exit 11), `--count > 1` with a media UUID (exit 36), and `GFLOW_CLI_FLOW_HOST=labs.google` (exit 36: video
edit runs on `flow.google.com` only). While the edit is prepared, any submit the page sends is
aborted, and the submitted `jIps6` is checked against the request (source workflow, model,
resolution, aspect and reference set) before Flow sees it. The MCP twin is
[`gflow_edit_video`](MCP.md).

### Sharing one project across calls

By default each `video t2v` / `i2v` / `r2v` call creates its own scratch Flow
project. Pass `--project <id>` (same contract as `image t2i`/`i2i` — see
[`gflow image t2i`](#gflow-image-t2i)) to generate into an existing project
instead, e.g. to avoid one-throwaway-project-per-clip when scripting a
multi-clip storyboard:

```bash
gflow video t2v "establishing shot" --project PROJ123
gflow video t2v "close-up reaction" --project PROJ123
```

To make that the default, set **`GFLOW_CLI_PROJECT=<id>`** in the environment or
`.env` ([#1039](https://github.com/ffroliva/gflow-cli/issues/1039)). `image t2i`/`i2i`,
`video t2v`/`i2v`/`r2v`, `gflow run` and the MCP generate tools then generate into that
project whenever no project is named, and print `Using the default project <id>
(GFLOW_CLI_PROJECT).` on stderr. `--project` (or `"project"` in a `gflow run` config)
and `--project-name`, which asks for a new named project, both win over it. For
`video extend` and `video edit` on a Flow media id, the project the local catalog records
for that media wins over the pin, which applies only when the catalog has no project for
it; a local source file follows the pin. It never applies where `--project` names the
project that owns existing media (`image`/`video upscale`) or is required (`scene`,
`character`, `instructions`), and `image batch`, which has no `--project`, still creates
its own (`image upload` follows the pin). A
`GFLOW_CLI_PROJECT_NAME` set in the environment names the pinned project rather than
asking for a new one. Project
ids belong to one Google account, so a pin the local catalog records only under another
profile is refused (exit 2) before a browser starts.

```bash
export GFLOW_CLI_PROJECT=$(gflow project create --name my-batch --json | jq -r .project_id)
gflow image t2i "a red bicycle"      # lands in my-batch
gflow video t2v "a tram at dusk"     # so does this
```

`project create --json` reports `route`: `browser` (the default) or `direct`. With
[`GFLOW_CLI_WIRE_WRITES=1`](CONFIGURATION.md#gflow_cli_wire_writes), the default `direct_http`
transport (`GFLOW_CLI_TRANSPORT=ui_automation` or an experimental transport skips the direct
tier) and a host other than `GFLOW_CLI_FLOW_HOST=labs.google`, a standalone
`gflow project create` creates the project on flow.google.com with the profile's saved cookies
and starts no browser (#1798). If that stops before anything is sent, or Flow refuses it
outright (an HTTP 4xx other than 429, or an RPC error whose codes are all 3, 7 or 16),
gflow creates the project
through the browser instead. A throttle (HTTP 429 or RPC code 8) is reported as a rate limit
(`next_action: retry_after`), with no browser fallback. If the reply is lost or unreadable
after the request was sent (including a 5xx, any other RPC code, or a reply that names no
title or project id), the command exits 7
(`RpcResponseUnavailableError`, `next_action: reconcile`) without retrying: the project may
exist, so look for its title on Flow's projects page before creating it again.
Generation commands that create a project keep the browser path.

To read one project back from the local catalog, or rename it on Flow and in the catalog:

```bash
gflow project show PROJ123 [--json]
gflow project rename PROJ123 "Storyboard v2" [--json]
```

**Titles and character names gflow creates or renames** (#1808): `project create --name`,
`project rename NEW_TITLE`, a `--project-name` (or `GFLOW_CLI_PROJECT_NAME`) that titles a
new project, `character create --name`, and the `name` of a movie manifest character with
`identity = "entity"` that the run has not created yet (the only kind gflow creates in
Flow; a run resuming from its state file keeps the characters it already made). Each
value is stripped of surrounding whitespace, then refused when it is empty, longer than
255 code points, or holds a control character (Unicode category Cc), a bidi embedding,
override or isolate (U+202A–U+202E, U+2066–U+2069), U+FEFF, U+2060–U+2064, the line
or paragraph separator (U+2028, U+2029), or a lone surrogate. Zero-width
joiners (U+200C, U+200D), the directional marks (U+200E, U+200F) and tag characters are
kept, so emoji sequences and Persian or
Indic titles pass. Flow itself stores far longer titles; the 255 cap is gflow's
([spike](https://github.com/ffroliva/gflow-cli/blob/develop/docs/superpowers/spikes/2026-12-05-title-and-name-limits.md)). A refusal exits 2 with
`bad-parameter` before any Flow request, names the code point, never echoes the value,
and under `--json` lists `{"field", "rule", "limit"}` in `errors` ([ERRORS.md](ERRORS.md)).
Lookups stay lenient: `character show/rm --name`, a `GFLOW_CLI_PROJECT_NAME` naming the
`GFLOW_CLI_PROJECT` pin, and a `--project-name` given with `--project` accept any name Flow
holds and refuse only an empty one. `video extend --dry-run` previews without resolving the project, so it does not check
the title; the run itself does, before it asks to submit.

On `flow.google.com`, a project can keep a title other than the one requested. A newly
created project continues under Flow's title when the title reply is unavailable and gflow
can still verify the project, or when the reply names another title and a readback
confirms it. A standalone `project rename` continues only in the second case; a rename
whose reply is lost still requires confirmation of the requested title. If Flow reverts the
typed title before Enter (its bonus-credit promo can take focus from the title field), Enter
sends no rename request. gflow then types the title again, for up to three attempts, and never
once a request has left. If no attempt sends one, it reads the saved title back at once. The
command warns
about the title and continues with the same project ID. The warning is
`{"type": "project_title_unconfirmed", "project_id": ..., "saved_title": ...,
"message": ...}`. Every command that creates a project under a requested title reports it:

| Command | When it creates the project | Where the warning goes |
|---|---|---|
| `project create` | always | `--json` `warnings`, console line |
| `image t2i`, `image i2i` | no `--project`, and no `GFLOW_CLI_PROJECT` unless `--project-name` is given | `--json` `warnings`, console line |
| `image upload` | no `--project` or `GFLOW_CLI_PROJECT` | `--json` `warnings`, console line |
| `video t2v`, `i2v`, `r2v` | no `--project`, and no `GFLOW_CLI_PROJECT` unless `--project-name` is given | `--json` `warnings`, console line |
| `video extend`, `video edit` | a local source file, no `--project`, and no `GFLOW_CLI_PROJECT` unless `--project-name` is given | `--json` `warnings`, console line |
| `gflow run`, multi-prompt `image t2i` | no `--project`, `GFLOW_CLI_PROJECT` or config `project` | console line under the summary table |

Without `--project-name`, a video command titles the project it creates from the prompt (`video t2v "a sunset"` asks for `a-sunset`), so the warning can
appear without `--project-name`. A run whose title Flow kept adds no
`project_title_unconfirmed` warning; other warnings, such as an aspect warning, are unaffected.

A command that fails after Flow created or renamed its project still reports the title:
`project create` and `project rename` when the catalog write fails, `image upload` when the
upload fails, and the video commands (`t2v`, `i2v`, `r2v`, `extend`, `edit`). Under
`--json` the error object carries the same list as a `warnings` member, including the
`UnexpectedError` object of an error gflow did not classify, whose details stay private
and whose exit code stays 1; the console prints the line before the error. When the batch
of `gflow run` or a multi-prompt `image t2i` raises, the line is printed before the error.
Under `-o id`, stdout stays the bare id, the warning goes to stderr, and the exit code is
unchanged.

`project rename` returns the title Flow saved and catalogues that title, not the requested
one. When they differ, `--json` carries `"title"` with Flow's title and the same warning,
the console prints it, and `-o id` writes it to stderr. On `flow.google.com`, a rename
reply naming another title is accepted only when the project's saved title reads back the
same; otherwise it is a wire-format error. A rename whose reply is lost still requires
confirmation of the requested title.

## Batch video generation (shell loop)

`gflow video` has no `batch` subcommand — a manifest-driven video runner
was scaffolded early on but never worked and was removed. `gflow image
batch` (manifest-driven image generation) is unaffected and still ships. For
video, drive sequential generations through a plain shell loop instead.
Without `--project`, each `gflow video t2v` / `i2v` / `r2v` call opens its
**own Flow project**, so the resulting videos will NOT share a `project_id`
(unlike `gflow image batch`, which mounts one project across all prompts) —
but they DO get generated and downloaded. Pass the same `--project <id>` to
every call in the loop (see "Sharing one project across calls" above) if you
want them to land in one project instead:

```bash
# bash / WSL / macOS — one prompt per line
while IFS= read -r prompt; do
  gflow video t2v "$prompt" --aspect 9:16
done < prompts.txt
```

```powershell
# PowerShell — one prompt per line
Get-Content prompts.txt | ForEach-Object {
  gflow video t2v $_ --aspect 9:16
}
```

The trade-off vs. a manifest runner: separate `project_id`s mean each
generation re-mints a reCAPTCHA (a few extra seconds per shot) and the
videos won't appear together in your Flow gallery. The same pattern works
for `gflow video i2v <image> "<prompt>"` and
`gflow video r2v "<prompt>" --ref <img>`.

## Making a video longer than 8 seconds — which command?

A single Veo generation caps at **8 seconds**. Four commands can get you past
that and they are not interchangeable:

| You have / want | Use | Costs |
|---|---|---|
| Clips you already generated, want one file | `gflow scene create --out-file` | **Free** — server-side concat |
| One clip, want *more of the same shot* | `gflow video extend` | Credits per 8s segment |
| Several *distinct shots* with visual continuity | `gflow video chain` | Credits per link |
| A scripted multi-scene piece | `gflow movie` | Credits per clip |

The distinction that matters most: **`extend` continues a shot, `chain` cuts to
a new one.** Extend is seeded server-side from the source clip, so motion and
audio carry across the join; chain extracts the last frame locally and restarts
from a still, which is why it carries a fade-to-black guard. Use extend when a
cut would break the effect (a drone move, an establishing shot, footage timed to
a narration beat); use chain when a cut is what you want.

If you only need the clips joined and already have them, `scene` costs nothing —
reach for it before spending anything.

## `gflow video extend`

> **Where `SOURCE` comes from.** `SOURCE` is either a Flow clip `MEDIA_ID` — list yours
> with `gflow data list videos` (the `media_id` column) — or, on `flow.google.com`, a local
> video file (`.mp4`, `.m4v`, `.mov`, `.3gp`, `.avi`, up to 1 GB). The project is `--project`,
> else (for a `MEDIA_ID`) the project the local catalog records for the clip, else
> `GFLOW_CLI_PROJECT`. A `MEDIA_ID` with none of these exits 11; a local file with none gets a
> new project (named by `--project-name`). Inputs are validated before any project is created,
> so an unsupported or missing file exits 11 (`charged: no`) and leaves no empty project. The
> upload is given 120 s plus one second per MiB of the file (a 1 GB clip: about 19 minutes);
> Flow then has 90 s from the end of the upload to list the clip ready (with its size and
> length) and offer the timeline's add-clip button; still processing after that is exit 9,
> naming the uploaded media id to extend later. Once the clip is listed ready, a disabled
> Extend item is exit 35 (37 with Flow's insufficient-credits warning), as for any clip.
>
> **On flow.google.com: one segment per call.** gflow optionally uploads a local video file
> and `0–3` `--ref` reference images to the project, opens the clip's editor
> (`/project/<id>/edit/<media-id>`), and drives Flow's own Extend control; the page builds
> and signs the request itself. Before any click, Flow's project read must list the clip as
> a video (generated or uploaded) in the project (exit 11 otherwise), and every scene/extend
> request is checked at the route and aborted, before Flow sees it, if it names another clip,
> wrong `--duration`, wrong `--aspect`, or mismatched or unreadable `--ref` IDs. Optional
> `--duration` sets the extend slider to `3–10` seconds; without it Flow's extend settings keep
> whatever length they already hold, and `--json` reports the length actually sent
> (`request.duration`, read from the submitted key). `--max-credits` reads Flow's pre-submit
> credit quote in the extend settings popover after the references are attached and the
> slider is set, waits for the label to re-price, and refuses a missing, unconfirmed or
> over-limit quote (exit 45, nothing billed); `--no-max-credits` ignores
> `GFLOW_CLI_MAX_CREDITS` for the command. The settings popover is opened only when
> `--duration` or `--max-credits` needs it. `--browser-visibility auto|headless|headed`
> overrides `GFLOW_CLI_BROWSER_VISIBILITY`; extend drives Flow's UI, which is measured headless
> on flow.google.com, so `auto` runs it headless (`headed` shows the window; the labs.google
> extend stays headed) ([BROWSER_MODES.md](BROWSER_MODES.md)). When Flow shows the Extend menu item disabled,
> gflow does not click it and exits 35, or 37 when Flow also shows its insufficient-credits
> warning; nothing is submitted ([#1334](https://github.com/ffroliva/gflow-cli/issues/1334)).
> The result is downloaded to `--out-file` (default: `videos/<date>/<source>_extend.mp4` in
> the output directory, with a random tag added when that file already exists, so a same-day
> re-run keeps the earlier file). **Measured with Omni extend keys (`macaron_cookie_extend_<N>s`):**
> Flow grows the source clip **in place** under its own media id, so the file is the whole
> extended clip, the project lists no separate extension or earlier version, and `--json`
> reports `seconds_added`/`seconds_billed` from the key, plus `quoted_credits` (the pre-submit
> quote; `credits_spent` stays `null`, since Flow reports no final charge on this host).
> The catalog notes the extend on the source's row once Flow reports it done (`extended_by`,
> `extend_workflow_id`, `extended_at`) ([#1184](https://github.com/ffroliva/gflow-cli/issues/1184)).
> Not ported to flow.google.com yet, each refused with exit 36 before anything is billed:
> more than one PROMPT or `-n > 1`, `--scene`/`--resume-from`, `--seed`, and an `--aspect`
> other than the source clip's (leave `--aspect` off; the extension keeps the source's). To
> go further, extend the same clip again: each extend continues the newest version of the
> clip ([#1346](https://github.com/ffroliva/gflow-cli/issues/1346)). "Cost and safety" and
> "What it produces" below describe the labs.google arm.

Continue an existing clip (or a local video file on `flow.google.com`), then optionally
render the whole thing to one file.

```bash
# one continuation of an existing Flow clip (custom duration + ref + credit cap on flow.google.com)
gflow video extend <media-id> "the wave recedes back into the ocean" --project <id> --duration 6 --ref style.png --max-credits 20

# upload and continue a local video file directly on flow.google.com
gflow video extend clip.mp4 "camera glides forward through mist" --duration 5 --max-credits 20

# four continuations on labs.google, different beats, rendered to a single mp4
gflow video extend <media-id> \
  "the camera drifts upward" \
  "the coastline opens out below" \
  -n 4 --out-file long.mp4 --project <id>
```

`SOURCE` is the clip to continue; on labs.google each `PROMPT` describes one 8-second
segment. With `--segments/-n` greater than the number of prompts, the last
prompt is reused — so `-n 4` with one prompt continues the same idea four times.

**Overshooting is safe.** Generate more than you need and trim the tail; that
costs credits but never quality.

> ⚠️ **A segment carries ~7 seconds of real content, not 8.** Flow advertises 8s
> and bills for 8s, but the returned media measures 7.000s. When several segments
> are concatenated, each internal seam is preceded by ~1 second of **frozen frame
> and silence** as the shorter clip is padded into its 8s slot. A single-segment
> extend is unaffected. See
> [KNOWN_ISSUES](KNOWN_ISSUES.md#a-veo-extend-segment-is-7-seconds-not-the-8-flow-advertises-so-concat-pads-a-frozen-second)
> — render without `--out-file` and trim in post if the seam matters.

### What it produces

A Flow **Scene** containing the original clip plus each continuation — not a
single file. Pass `--out-file` to render it to one mp4 through Flow's
server-side concat, which is credit-free. Without `--out-file`, render later with
`gflow scene create --out-file <path>`.

### Cost and safety

- The exact credit cost is **shown before anything is submitted**, and a
  pre-flight balance check refuses a run your balance cannot finish.
- `--dry-run` prints the plan without opening a browser or spending.
- Segments submit **one at a time**, with a random pause between them
  (`--jitter`, defaulting to [`GFLOW_CLI_JITTER_RANGE`](CONFIGURATION.md#gflow_cli_jitter_range)).
  Generation itself takes ~2 minutes per segment, so a chained run is naturally
  paced — see [ACCOUNT_SAFETY](ACCOUNT_SAFETY.md).
- A refusal **aborts and keeps** the segments already generated; nothing is
  auto-retried. Re-running into a block only raises the profile's score.
- Ctrl+C reports what was spent and the scene to resume from.

### Flags

| Flag | Meaning |
|---|---|
| `-n`, `--segments N` | How many 8s continuations (1–30). Default: one per prompt |
| `--out-file PATH` | labs.google: render the whole scene (source clip + extensions) to one mp4 (free). flow.google.com: save the clip Flow returns; with an Omni key Flow grows the source clip in place, so that is the whole extended clip |
| `--aspect 9:16`\|`16:9` | Portrait or landscape. **No square** — Flow has no square extend model. Default 9:16 on labs.google; flow.google.com keeps the source clip's aspect |
| `--project ID` | The project owning a `MEDIA_ID` (else the catalog's record, else `GFLOW_CLI_PROJECT`); optional for a local file |
| `--project-name NAME` | flow.google.com, local file: the name of the project created when none is given |
| `--duration N` | flow.google.com: extension length, 3–10 seconds. Omitted: Flow's current setting |
| `--ref PATH` | flow.google.com: local reference image, repeatable, up to 3, attached in order |
| `--max-credits N` | Refuse (exit 45) unless Flow's pre-submit quote is readable and at most `N` |
| `--scene ID` | Extend inside an existing scene instead of creating one |
| `--resume-from ID` | Continue an interrupted run's scene — appends after the clips already there |
| `--seed N` | Fixed seed, for a reproducible run |
| `--jitter S` | Max seconds of pause between submissions |
| `--dry-run` / `--yes` | Print the plan and stop / skip the confirmation (a run that would submit needs `--yes` when stdin is not a terminal, else exit 2 before submitting; `--dry-run` never needs it) |

### Model selection

You do not pick the model. Flow's extend family is **tier-gated** — the `_ultra`
variants are Advanced-only and unavailable elsewhere — so `gflow` reads your
account's capability listing and picks the cheapest model it can actually order,
which is what Flow's own UI does. The chosen key is recorded in the
`extend_model_resolved` log event.

## `gflow video chain`

Render a JSONL manifest of *links* into one continuous last-frame I2V chain.
Link 0 is a text-to-video (T2V) generation; every later link is an
image-to-video (I2V) generation **seeded by the extracted last frame of the
previous clip**, giving visual continuity with no server-side stitching.

> ⚠️ **Each link is a pending video generation operation.** A chain submits N
> sequential Veo generations that may consume credits; current cost varies by
> model, duration, account tier, and Flow policy — check Google Flow before
> submitting. An accepted operation may consume credits even if later polling
> or download fails. Run `--dry-run` first to print the plan without
> submitting anything. The confirmation prompt is shown unless you pass
> `-y` / `--yes`; when stdin is not a terminal there is no prompt, and a run that
> would submit exits 2 without `--yes`, before submitting.

> **Requires the `chain` extra.** The last-frame extractor decodes the previous
> clip with [PyAV](https://pyav.org/) (no system ffmpeg needed) and writes the
> seed JPEG with [Pillow](https://python-pillow.org/); the extra carries both.
> Without it, `gflow video chain` fails up front with exit `20`
> (`FrameExtractionError`) before reading the manifest or prompting for cost —
> on `gflow-cli` ≤ 0.74.0 it was a generic exit `1` instead, and Pillow had to be
> installed by hand (see [KNOWN_ISSUES.md](KNOWN_ISSUES.md)). Install it with:
>
> ```bash
> pip install 'gflow-cli[chain]'
> # or:  uv tool install 'gflow-cli[chain]'
> ```

```text
gflow video chain MANIFEST [OPTIONS]

Arguments:
  MANIFEST                  JSONL manifest, one link per line. [required]

Options:
  --model [veo-lite|veo-lite-lp]
                            Veo 3.1 model for every link.    [default: veo-lite]
  --max-links INTEGER       Cap link count; error (exit 11) if the manifest
                            has more links than this.
  --max-credits INTEGER     Refuse before submit if Flow's quote exceeds this
                            cap (default: GFLOW_CLI_MAX_CREDITS).
  --no-max-credits          Ignore GFLOW_CLI_MAX_CREDITS for this command.
  -y, --yes                 Skip the per-credit cost confirmation prompt.
  --dry-run                 Resolve the manifest, print the plan + credit cost,
                            and spend nothing.
  --resume-from CHAIN_ID    Resume a prior chain by its id; already-paid links
                            are skipped (not re-billed), and the next link is
                            seeded from the last paid clip, which must still be
                            at its recorded path (exit 20 otherwise).
  --jitter FLOAT            Random 0..JITTER second pause between links
                            (anti-bot cadence).               [default: 0.0]
  --seed-offset INTEGER     Extract the seed frame this many ms before EOF
                            (fade-to-black guard).            [default: 0]
  --aspect [9:16|16:9]      Uniform aspect for every link.    [default: 9:16]
  --browser-visibility [auto|headless|headed]
                            Browser window policy for this command; overrides
                            GFLOW_CLI_BROWSER_VISIBILITY. auto (default) runs a
                            measured shape headless and the rest headed
                            (docs/BROWSER_MODES.md).
  --profile NAME            Profile name (overrides default).
  --out-file FILE           Write link i's clip to FILE's stem plus _i
                            (clip.mp4 -> clip_1.mp4, clip_2.mp4).
  --out-dir DIR             Directory for the seed frames, and for the link
                            mp4s unless --out-file is given.
  --json                    Emit a machine-readable JSON result.
```

> **`omni-1.2-flash` is rejected for chains.** Omni's single-clip start-frame i2v is
> wire-verified (2026-08-03, issue #125), but a chain renders N seeded links
> back-to-back and that has not been verified at chain scale — so `chain` stays
> on the Veo 3.1 family pending a chain-scale verification. The chain also
> aborts a link loudly (rather than reporting a fake success) if a generation
> is observed routing to the text-only endpoint — see
> [KNOWN_ISSUES](KNOWN_ISSUES.md).

### JSONL manifest format

One JSON object per line. Only `prompt` is required; `model`, `aspect`, and
`duration` are optional per-link overrides (omit to inherit the chain default).
Blank lines and `#`-prefixed comment lines are skipped.

> **`duration` in a chain**: per-link `duration` accepts `4`, `6`, or `8`
> seconds for Veo models, while `10` and non-standard durations are rejected
> during pre-flight before the first link is submitted (issue #634).
> Successful application of explicit duration depends on whether the active Flow
> account/cohort renders the duration control. A per-link `"model": "omni-1.2-flash"`
> override is rejected up front because Omni is not supported at chain
> scale (refs #125).

```jsonl
{"prompt": "a lone wolf on a snowy ridge at dawn, cinematic", "model": "veo-lite", "aspect": "16:9"}
{"prompt": "it lifts its head and turns to face the camera"}
{"prompt": "it bounds down the slope toward the valley"}
```

The chain enforces a **uniform aspect** across links for continuity, so the
chain-level `--aspect` is applied to every link (a per-link `aspect` override in
the manifest is currently informational).

### Output — N clips, not one file

Each link is saved as its own mp4 (plus a `linkN_lastframe.jpg` seed frame
between links) under `--out-dir` (or the default output dir). With
`--out-file out/clip.mp4` link i's clip is written to `out/clip_<i>.mp4`
instead (1-based over the whole manifest, so a `--resume-from` run keeps each
link's number); the seed frames stay under `--out-dir`. An existing file or
folder at a link's `--out-file` path is never replaced: that clip, like one whose
move fails, stays where it downloaded, recorded there, with a warning. A FILE under
an existing file is a usage error (exit 2) before anything runs. **Stitching the
clips into a single video is a separate step — use `gflow scene` to
concatenate them server-side.** Chain does not auto-concat: see the
*deferred auto-concat* entry in
[KNOWN_ISSUES](KNOWN_ISSUES.md) for why.

The chain waits for each link in turn, so total wallclock is the sum of all link
waits; `--jitter` pauses only between links, never before link 0. `--max-credits`
caps the quoted spend of the whole chain: each link is capped at what the earlier links
left, and a link whose quote exceeds it exits 45 before that link is submitted, while
earlier links stay submitted and charged. Chain links are recorded in the
catalog (`GFLOW_CLI_DB_PATH`) for `--resume-from`. For predictable external storage
keys, set the bucket prefix in `GFLOW_CLI_STORAGE_URI` and leave `--out-file` and
`--out-dir` unset.

**Examples:**

```bash
# Preview the pending video operation plan — submits nothing
gflow video chain story.jsonl --dry-run

# Generate the chain (one pending video operation per link), no confirmation prompt
gflow video chain story.jsonl --model veo-lite --aspect 16:9 --yes

# Resume a chain that died partway — already-completed links are skipped
gflow video chain story.jsonl --resume-from 1f2e3d4c-...

# Seed 150 ms before EOF to dodge a fade-to-black final frame
gflow video chain story.jsonl --seed-offset 150 --yes
```

## `gflow instructions`

Manage a project's **Agent Instruction cards** — the brief Flow's agent consults when it
generates. Enabled cards steer output (style, references) on **agentic-cohort** sessions.
Setting up cards is **credits-free**. Full guide: [INSTRUCTIONS.md](INSTRUCTIONS.md).

**Shipped (v0.28.0):** the ephemeral `-i / --instruction "text"` flag on `gflow image t2i` /
`i2i` adds a one-off enabled text card for that generation.

```bash
gflow image t2i "a cat on a chair" -i "flat 2D children's crayon drawing"
```

**Persistent cards:** the `gflow instructions add/list/enable/disable/rm/apply/toggle-mode`
CRUD group manages a project's brief, with a single generic `--ref` per card that accepts an
image path, a generated-image UUID, or a character id/name (image → `imageReferenceMediaIds`,
character → `characterReferenceEntityNames`). Cards are selected by **title** (case-insensitive)
by default, or by the stable server `--id` for the ambiguous-title / scripting case (mirrors
`gflow character`'s `--name` / `--entity-id`). Every subcommand requires `--project`. See
[INSTRUCTIONS.md](INSTRUCTIONS.md) for the full reference.

```text
gflow instructions add   TITLE --text TEXT [--ref REF]... --project ID [--disabled]
gflow instructions list  --project ID [--json]
gflow instructions enable  (TITLE | --id ID) --project ID
gflow instructions disable (TITLE | --id ID) --project ID
gflow instructions rm      (TITLE | --id ID) --project ID
gflow instructions apply   FILE  --project ID     # declarative full-sync (TOML/JSON)
gflow instructions toggle-mode (--on | --off) --project ID
```

## `gflow tools`

Discover and run **prompt tools** — named, single-purpose transforms applied to a prompt
before generation. The first built-in is `creative-director` (the Gemini "Creative Director").
Apply a tool inline on any generation command with `-t/--tool` (see [prompt tools](#gflow-image-t2i)),
or use this group standalone. Full reference: [TOOLS.md](TOOLS.md) · [PROMPT_EXPANSION.md](PROMPT_EXPANSION.md).

```text
gflow tools list [--json]
gflow tools show NAME
gflow tools run NAME "INPUT" [--style MODE] [--panels N] [--json]
```

- **`list`** — registered tools (name, title, category, description). Includes your own
  "My Tools" TOMLs from `<GFLOW_CLI_HOME>/tools/*.toml`.
- **`show NAME`** — full spec incl. required env and available `--style` modes.
- **`run NAME "INPUT"`** — run the tool standalone (no generation, no credits); pipeable.
  Emits `{name, original, expanded, was_expanded}` with `--json`.

```bash
gflow tools list
gflow tools show creative-director
# Preview an expansion (needs GFLOW_CLI_LLM_API_KEY or _BASE_URL)
gflow tools run creative-director "a cat on a couch" --style cinema --json
# Request six storyboard panels (1..20, default 4)
gflow tools run storyboard "a rooftop chase" --panels 6
```

To author your own tool, drop a TOML in `<GFLOW_CLI_HOME>/tools/` — see
[TOOLS.md § My Tools](TOOLS.md).

## `gflow video assemble`

Join one or more local video files or catalog media IDs into an MP4. This command
works entirely on your machine and uses no Flow credits. Catalog IDs need a local
copy whose recorded size and SHA-256 still match. Assembly decodes with PyAV, so it
needs the `chain` extra (install line under
[`gflow video transcribe`](#gflow-video-transcribe-and-gflow-video-captions)).

```text
gflow video assemble CLIPS... --out-file PATH [OPTIONS]

Options:
  --music PATH                Optional local music audio file.
  --voiceover PATH            Optional local voiceover audio file.
  --clip-volume FLOAT         Clip audio gain, 0–1 (default 1).
  --music-volume FLOAT        Music gain, 0–1 (default 0.3).
  --voiceover-volume FLOAT    Voiceover gain, 0–1 (default 1).
  --duck / --no-duck          Duck music and clip audio under voiceover (default on).
  --profile NAME              Profile to resolve catalog IDs.
  --out-file PATH             Required output path. Existing outputs are refused, except an empty leftover older than 60 s from an interrupted run, which is cleared.
  --json                      Emit the result as JSON.
```

The output uses the first clip's dimensions and frame rate. If either first-clip dimension is odd, it rounds down to the nearest even value. Clips with aspect ratios differing by more than 1% are refused; clips at the same ratio can be resized. Audio is normalized
to stereo 44.1 kHz AAC. A volume outside 0–1, unreadable input, or output path
that aliases an input fails before replacing source media; a failed render removes
its partial output.

```bash
gflow video assemble intro.mp4 scene.mp4 outro.mp4 --music score.wav \
  --voiceover narration.wav --out-file finished.mp4 --json
```

For clips already in a Flow project that need no audio mix, use
[`gflow scene create`](#gflow-scene) for server-side composition instead.

## `gflow scene`

Compose ordered, trimmable video clips into a Flow **Scene** (the "Add Clip"
timeline). This is a **credit-free, reCAPTCHA-free** REST path: it arranges
*existing* clips (e.g. the per-link mp4s from `gflow video chain`) — it does not
generate anything. Each clip is referenced by its **workflow id**, optionally
trimmed with a `start-end` window in seconds.

### `gflow scene create`

```text
gflow scene create CLIP_REFS... [OPTIONS]

Arguments:
  CLIP_REFS...              One or more clips, in order. Each is
                            `workflowId[:start-end]` (trim in seconds, start<end).
                            [required]

Options:
  --project PROJECT_ID      Flow project id.                          [required]
  --out-file PATH           Render the composed scene into ONE extended .mp4 at
                            PATH (server-side, credit-free, no local ffmpeg).
                            Without it, only the Flow scene is composed (no file).
  --force                   Overwrite --out-file if it already exists.
  --profile NAME            Profile name (overrides default).
```

With `--out-file`, gflow calls Flow's server-side `runVideoFxConcatenation` to
stitch the clips into a single extended video. The render is **credit-free** and
needs **no local ffmpeg** — Flow returns the encoded video inline (base64) and
gflow writes it to PATH (a `.mp4` suffix is enforced; takes up to ~3 min). The
compose is **persisted to the local catalog before** the render, so a render
failure is recoverable without re-composing. A non-`.mp4` `--out-file` is
rewritten to `.mp4`; an existing file errors unless `--force` is passed.

**Examples:**

```bash
# Compose three chain clips into a scene (no local file)
gflow scene create wf-aaa wf-bbb wf-ccc --project proj-123

# Same, but also render one extended .mp4 (credit-free, server-side)
gflow scene create wf-aaa wf-bbb wf-ccc --project proj-123 --out-file story.mp4

# Trim the middle clip to its 2.0–6.5s window before concatenating
gflow scene create wf-aaa wf-bbb:2.0-6.5 wf-ccc --project proj-123 --out-file story.mp4 --force
```

### `gflow scene show`

```text
gflow scene show --scene SCENE_ID --project PROJECT_ID [--profile NAME]

Options:
  --scene SCENE_ID          Scene id to read back.                     [required]
  --project PROJECT_ID      Flow project id.                           [required]
  --profile NAME            Profile name (overrides default).
```

Reads a scene back and prints each clip's position, workflow id, trim window,
source duration, and the composed total duration.

## `gflow character`

Create and manage reusable **Flow Character entities** — project-scoped,
broadly-available identities you can reuse across generations (#145). Full
design + wire protocol: [CHARACTER](CHARACTER.md). Every subcommand takes
`--project <id>` (required); use `--id`/`--name` flags, never a positional.

### `gflow character create`

> ⚠️ **Spends image quota with `--face-prompt`.** The prompt-generated `create` runs **two image
> generations**: a face reference (slot 0), then a front/side/back triptych body (slot 1).
> On an account served flow.google.com they are driven in Flow's character editor and cost
> image quota, no credits (see below). With `GFLOW_CLI_FLOW_HOST=labs.google` the labs path
> runs as a **persist-before-spend, crash-recoverable saga** — the entity id and workflow
> rows are recorded before the generation, so a crashed run is recoverable. Generation
> requires a Chrome-strategy profile. `--image` / `--body-image` generates nothing and
> spends neither (see below).

```text
gflow character create [OPTIONS]

Options:
  --project PROJECT_ID      Flow project id.                           [required]
  --name NAME               Display name for the new character.        [required]
  --face-prompt TEXT        Prompt for the face reference image. Required
                            unless --image is given.
  --image FILE              Build the character from this local image as its
                            portrait instead of generating one
                            (flow.google.com). Nothing is generated.
  --body-image FILE         Local image for the body slot; only with --image.
  --body-prompt TEXT        Body/outfit DESCRIPTION (not a full prompt). gflow
                            wraps it in a self-contained front/side/back triptych
                            instruction seeded by the generated face, so one
                            generation yields all three angles. Omit to skip the
                            body step.
  --voice NAME              Preset voice (e.g. Charon); case-insensitive,
                            validated against `gflow character voices`.
  --personality TEXT        Personality notes for the character.
  --model [nano2]           nano2 = Nano Banana 2.                [default: nano2]
  --format-prompt           Click Flow's in-editor Format button so Flow rewrites
                            the prompt before submit (generated images only;
                            slower, best-effort).
  --profile NAME            Profile name (overrides default).
  --locale TEXT             BCP-47 locale for the character editor URL. When
                            omitted, flow.google.com receives no hl parameter;
                            Flow uses the account's locale.
  -o, --output [json|table|id]
                            Output format.                       [default: table]
  --json                    Alias for `-o json`.
```

**From your own images (`--image`, flow.google.com).** `--image FILE` (and
optionally `--body-image FILE`) builds the character from local files instead
of generating them: gflow uploads the portrait through Flow's character editor,
which creates the character, then sets the name and personality, uploads the
body image into slot 1, and sets the voice. **Nothing is generated: no credits,
no image quota.** Each file is checked before anything is uploaded (it exists,
is at most the upload size limit, and has an image header). `--face-prompt` and
`--image` are mutually exclusive; `--body-prompt`, `--model`, `--format-prompt`
and `--locale` apply to generated images only and are refused with `--image`
(exit 2). If a step after the portrait upload fails, the error names the
character's entity id when it is known and otherwise says a character may exist;
it is marked not retryable, so check `gflow character list` before re-running.
gflow deletes nothing. The MCP twin is `gflow_character_create`. `--image` is refused
(exit 11) when `GFLOW_CLI_FLOW_HOST=labs.google`, where building from local files is not
ported yet ([#639](https://github.com/ffroliva/gflow-cli/issues/639)).

```bash
gflow character create --project <id> --name "Nora"   --image ./nora-face.png --body-image ./nora-body.png --voice Aoede
```

**From prompts on flow.google.com (`--face-prompt`).** gflow types `--face-prompt` into
the character editor's draft page and clicks generate: Flow creates the character and
generates its face. With `--body-prompt` it then generates the body into slot 1 from the
same triptych instruction, and sets the name, personality and voice as `--image` does.
`--format-prompt` asks Flow to rewrite each prompt before submission; if Flow does not
apply the rewrite, gflow submits the typed prompt and logs a warning. `--locale` selects
the editor language through its `hl` URL parameter, using the primary BCP-47 subtag;
underscores are normalised to hyphens. When omitted, flow.google.com receives no `hl`
parameter and uses the account's locale. Invalid locale syntax is refused with exit 2.
These generations spend image quota, no credits. The measured editor on 2026-12-08 offered
Nano Banana 2 Lite, 2.1 and 3, but no Nano Banana Pro, which Flow has retired; `--model nanopro` is
refused before anything is created (exit 11, `charged: no`, #2068); use `nano2`, the default. There is no
resume saga on this path: a failure after the character is created names its entity id
when it is known, is marked not retryable, and gflow deletes nothing. The MCP twin is
`gflow_character_create` with `face_prompt`, `body_prompt`, `format_prompt` and `locale`.

```bash
gflow character create --project <id> --name "Nora" --face-prompt "a calm studio portrait" --body-prompt "red wool coat" --voice Aoede
```

There is **no aspect-ratio control** for characters. On the labs path, generated images are
**downloaded** to local (or cloud) storage; the signed `fifeUrl` is used only at
download time and never persisted. The result reports the entity id, the bound
workflow ids, and each saved slot's local path (face, body). On the labs path (and in
`gflow movie run`, which creates `identity = "entity"` characters the same way on either host),
each slot's media id is read from Flow, from flow.google.com's project read when the labs listing
refuses (#1811). When gflow cannot read a generated slot's media id, the slot shows
`(not saved)` and the command prints a yellow warning (on stderr with `-o id`); `--json` carries
it in `warnings` as `{"type": "character_media_unread", "slot", "workflow_id", "message"}`, and
`movie run` prints it under the character. The image is still bound to the character in Flow;
only gflow's copy of its media id and the local file are missing. When the media id is known
but no local copy is available (Flow returned no download URL, the download failed, or a saved
file is gone or unreadable when an interrupted create resumes), the entry is
`{"type": "character_image_download_failed", "slot", "media_id", "message"}`; open the
character in Flow to view or save the image.

The flow.google.com editor paths (`--image`, `--face-prompt`) download no file. A media id
Flow did not report is read back from the character and the project; one that stays unread
is returned in `warnings` as `character_media_unread`, in `--json` and in the
`gflow_character_create` reply.

**Running it twice with the same `--name` creates two characters, not one.** The
command is not idempotent on name: each successful run mints a fresh entity and spends
face (and body) image quota again. Check with `gflow character list` before re-running,
and remove a duplicate with `gflow character rm`. On the labs prompt-generated path, what *is*
guaranteed is **resume after an interrupted run**: if a create is killed mid-saga, the next run with the same name
picks up the recorded entity instead of minting a second one, so a crash costs no extra
quota. The flow.google.com paths (`--image`, and `--face-prompt` in the editor) have no
resume: a failure after the character is created is not retryable, so check `gflow character list` before re-running.

### `gflow character list`

```text
gflow character list --project PROJECT_ID [--json] [--profile NAME]
```

Lists every Character entity in a project (name, entity id, voice, reference
count), including on accounts Flow serves from `flow.google.com` (#875, #987).

### `gflow character show`

```text
gflow character show --project PROJECT_ID (--id ENTITY_ID | --name NAME) [--json] [--profile NAME]
```

Shows one character's detail (entity id, project, voice, personality, reference
workflow ids), including on accounts Flow serves from `flow.google.com`. Provide **exactly one** of `--id` or `--name`. An ambiguous
`--name` (multiple characters share it) exits with code **11**.

### `gflow character rm`

```text
gflow character rm --project PROJECT_ID (--id ENTITY_ID | --name NAME) [--yes] [--json] [--profile NAME]
```

Removes a Character by `--id` or `--name`. On `flow.google.com` it moves the
character to the project's Trash, where it can be restored. Trashed characters
are omitted from `character list` and `character show`. JSON
output names the removed character under `trashed`. On the labs host, the
command deletes the character and JSON output uses `deleted`.

Provide exactly one of `--id` or `--name`. The command asks for confirmation
unless `--yes` or a machine-readable output format is supplied. Unknown IDs
and ambiguous names exit with code **11**. Neither path spends credits.

### `gflow character voices`

```text
gflow character voices [--json]
```

Lists the **30 preset Gemini voices** available for character TTS — each with a
name, description, and sample URL. These names are what `--voice` validates
against (case-insensitively) on `gflow character create`.

## Catalog aliases

Both spellings accept the same arguments and flags and produce the same output.

| Alias | Canonical command |
|---|---|
| `gflow download MEDIA_ID` | `gflow data download MEDIA_ID` |
| `gflow generations list images` | `gflow data list images` |
| `gflow generations list videos` | `gflow data list videos` |
| `gflow generations list projects` | `gflow data list projects` |
| `gflow generations list profiles` | `gflow data list profiles` |
| `gflow generations list errors` | `gflow data list errors` |
| `gflow generations show MEDIA_ID` | `gflow data media MEDIA_ID` |
| `gflow generations purge` | `gflow data prune` |

Use a Flow video media ID with `gflow download`. To preview which missing local file
records would be removed, run `gflow generations purge --dry-run`.

## `gflow data list`

Read-only browse over the local SQLite catalog. Shipped in v0.9.0.

```text
gflow data list projects   [--profile NAME] [--limit N] [--offset N] [--json]
gflow data list images     [--profile NAME] [--limit N] [--offset N] [--json] [--all-copies]
gflow data list videos     [--profile NAME] [--limit N] [--offset N] [--json] [--all-copies]
gflow data list profiles                    [--limit N] [--offset N] [--json]
gflow data list errors     [--profile NAME] [--limit N] [--offset N] [--json]

Options:
  --profile NAME        Filter to one profile (not available on `profiles`).
  --limit N             Max rows returned. Range 1..1000. Default 20.
  --offset N            Rows to skip (pagination). Default 0.
  --json                Force JSONL output (one record per line).
  --all-copies          Show every local file copy separately (images/videos only).
```

By default, `images` and `videos` aggregate rows by Flow media ID. If an asset
has multiple local copies (e.g. re-downloaded to different paths), they appear
as a single row with a `COPIES` count and the path of the latest copy. Use
`--all-copies` to see every path as a separate row. Copies superseded by an in-place
`video extend` ([#1299](https://github.com/ffroliva/gflow-cli/issues/1299)) are not
listed or counted; see [DATA_LAYER.md § Superseded copies](DATA_LAYER.md#superseded-copies).

A project's `title` is the one gflow recorded when it first saw the project: the real title
for one `gflow project create` made, but a placeholder (`gflow-cli video`, or empty for an image
run) for one first met through a generation. `gflow project create` / `rename` replace it. A generation into an existing `--project`
never rewrites it ([#1022](https://github.com/ffroliva/gflow-cli/issues/1022)).
The catalog does not import titles set on the website, so a project renamed there keeps
its old title here.

Output:
- TTY stdout → Rich-formatted table.
- Pipe / non-TTY / `--json` → JSONL.

Default sort: newest first (by `created_at`). Exit codes: 0 success (including the empty-catalog case — a missing/freshly-created DB is auto-migrated and returns 0 with no rows) / 2 Click usage / **16** `DataStoreError` family (migration mismatch, permission denied, corrupt schema). See [#88](https://github.com/ffroliva/gflow-cli/issues/88).

**Examples:**

```bash
# Newest 20 projects across all profiles
gflow data list projects

# All images for one profile, aggregated by asset by default
gflow data list images --profile ffroliva --limit 50 --offset 0

# Show every local file copy separately
gflow data list images --all-copies

# Videos as JSONL for piping into jq
gflow data list videos --json | jq '.media_id'

# Profiles with at least one recorded generation
gflow data list profiles

# Failed generations, newest first (v0.39.0+, #341): started_at, command, mode,
# model, profile, error_type (waf-rejection, content-policy, ...), redacted detail
gflow data list errors --profile my-profile --json | jq '{started_at, error_type}'
```

`errors` lists terminal `status="failed"` operation rows — every paid
generation that raised (WAF 403, content policy, cohort pin, timeout, auth)
is recorded before the CLI exits, so block onset/recovery windows are
measurable. `error_detail` is redacted before persistence (no tokens, cookies,
or signed URLs). See
[`DATA_LAYER.md § Failure recording`](DATA_LAYER.md#failure-recording-341-v0390).

> **`data list profiles` vs `gflow auth list`** — `data list profiles` shows profiles that have **recorded generations** in the catalog; `gflow auth list` shows profiles that have ever **logged in** via `gflow auth login`. A profile that logged in but never generated anything will appear in `auth list` but not in `data list profiles`.

For full schema details and JOIN semantics, see [`docs/DATA_LAYER.md § Querying the data layer`](DATA_LAYER.md#querying-the-data-layer).

## `gflow data errors export | prune`

`gflow data errors export` writes every recorded failed operation as JSONL, newest first
(`--profile`, `--older-than 90d`, `--out-file FILE`; stdout by default). Archive with it, then
reclaim the space with `gflow data errors prune`. Prune keeps a failed Gemini API operation that
saved an image.

```bash
gflow data errors export --older-than 90d --out-file failures.jsonl
gflow data errors prune --older-than 90d
```

## `gflow data prune`

Remove `local_files` database entries whose local paths no longer exist on
disk. Shipped in v0.9.1.

```bash
gflow data prune [--dry-run] [--profile NAME]
```

Useful after test runs that wrote to temporary directories, or after manually
deleting media files. Only **local files** (where `storage_provider` is NULL)
are scanned; cloud-stored assets are ignored to prevent accidental pruning of
remote objects.

Options:
  --dry-run             Preview dead rows without deleting.
  --profile NAME        Limit scan to a specific profile.

## `gflow data download`

Fetch an already-generated **video** from Flow by its media ID, for the case where the
generation succeeded but its download did not.

> **Video only.** The signed URL this needs comes from a record Flow emits when a clip's
> own route loads, and an image's route does not carry one. An image media ID is refused
> immediately with exit 11 and a message saying so — it does not open a browser or wait.
> Tracked in [#877](https://github.com/ffroliva/gflow-cli/issues/877).

That case is real and costs money: on `flow.google.com` a generation can finish and bill
while its download fails, which exits 6 (`MediaDownloadError`) **after the credit has been
spent**. The clip is in the Flow project and the catalog has a row for it, so this command
fetches it without a second generation.

Recovering costs **nothing**. The asset was already billed.

The transfer **retries a dropped connection by itself** — three attempts, sub-second
backoff, all inside the same timeout rather than multiplying it. A reset that survives
all three exits **6** (`NetworkError`, retryable) and says what to do, instead of the
bare `Unexpected error` it used to raise
([#895](https://github.com/ffroliva/gflow-cli/issues/895)). Re-running is safe and still
costs nothing: each attempt asks Flow for a fresh signed link.

**An image whose download fails is still recorded**
([#1035](https://github.com/ffroliva/gflow-cli/issues/1035)). Flow generates the image,
and spends that model's daily quota, before gflow writes it. When the write then fails
(an `--out` directory it cannot write to, a locked file, a dropped transfer), `image t2i`,
`image i2i`, `image batch` and `gflow run` keep the image's media id in the catalog with no
local copy, under one FAILED operation in its project, and `t2i` / `i2i` print the media
id(s) and the project URL on stderr (also under `--json`). The exit code is the error's own:
a write refused by the OS is exit 11 ("Could not write the output file", with a hint to point
`--out` somewhere writable) since [#1091](https://github.com/ffroliva/gflow-cli/issues/1091);
it was exit 1 before. To get the file, open the project in
Flow; `gflow data list images` shows the row with `copy_count` 0. A download interrupted
with Ctrl-C leaves that operation STARTED, which `gflow doctor` reports as stuck after 24 h.

**Some images saved is a partial result, exit 80**
([#1477](https://github.com/ffroliva/gflow-cli/issues/1477)). With `--count` above 1, when
the download of one image fails after at least one was saved, `image t2i` and `image i2i`
keep and print the saved files, name the missing media id(s) and the project URL on stderr,
and exit **80**. `--json` lists the saved images and adds `partial: true`, `requested`,
`returned` (images saved), `missing_media_ids`, `charged: "no"`,
`next_action: "reconcile"` (fetch the missing ids rather than regenerate) and `retryable: false`. The catalog records the run as succeeded, with the missing
images' rows kept and no local copy. Exit 0 means every image was saved; a script that
accepts partial results can test `|| [ $? -eq 80 ]`
([ERRORS](ERRORS.md#partial-image-results)). `image batch` and `gflow run` still report
such a row as failed, with its saved files kept.

```text
gflow data download MEDIA_ID [--out DIR] [--profile NAME] [--json]

Arguments:
  MEDIA_ID              Flow media UUID of the asset to fetch. [required]

Options:
  --out DIR             Directory to write into.
                        Default: $GFLOW_CLI_OUTPUT_DIR.
  --profile NAME        Scope the catalog lookup to a specific profile.
                        Default: search all profiles.
  --json                Emit a JSON summary instead of a table.
```

The command opens the clip's own route in Flow, takes the signed URL Flow reports for it,
and **verifies the bytes against the size Flow records** before writing. That size check
is not belt-and-braces: the same asset is also served as 360p and 720p re-encodes that
carry valid MP4 magic bytes, so a magic-byte check alone would happily save the wrong
file. A mismatch is an error, never a warning.

On success the `local_files` row is written too, so `gflow data list videos` stops
reporting `copy_count: 0` for an asset that is now on disk. If `<media_id>.mp4` already
exists in the output directory with different bytes (such as an earlier version before an
in-place edit or extend), gflow keeps the earlier file and writes the recovered clip to a
tagged `<media_id>_<tag>.mp4` filename (re-downloading an already matching file reuses it).
Earlier local file rows for that asset stay active only if their recorded hash matches the
download; rows with a different hash, or none recorded, are superseded, so `video assemble` and
`video captions` use the newer version. The asset is marked
successful and its started operation is completed. An operation already recorded as
failed, for example by a failed download, stays failed.

**Example:**

```text
$ gflow data download 9ad33c78-5762-4cbc-bcbe-07a4c3b061c7
          gflow data download
┌────────────┬──────────────────────────────────────┐
│ media_id   │ 9ad33c78-5762-4cbc-bcbe-07a4c3b061c7 │
│ profile    │ ffroliva                             │
│ project_id │ 339f65ee-fec3-436e-bdd1-fa2acdbf4afd │
│ path       │ ./out/9ad33c78-....mp4               │
│ bytes      │ 2702168                              │
└────────────┴──────────────────────────────────────┘
```

Exits 16 when the catalog has no row for the media ID (or the ID exists under several
profiles — pass `--profile` to disambiguate), and 7 when Flow does not report a usable
media URL for it, which is also what you get for a clip that has been moved to trash.

See [#865](https://github.com/ffroliva/gflow-cli/issues/865) and
[#871](https://github.com/ffroliva/gflow-cli/issues/871).

## `gflow data media`

Look up a media ID in the local catalog. By default, prints the stored record: profile, media ID, Flow project ID, kind (image/video), the original prompt, and any local paths or cloud URIs; after `--tool` also the prompt Flow received and each tool step with its outcome. Use `--check` to load the clip's Flow route and read the same generation record used by `gflow data download`; this opens the profile browser but does not download the clip or spend credits. The result distinguishes `generated`, `still_running`, `failed`, `unknown` (Flow returned a record with no readable status), and `not_found_on_flow` (neither a record nor an error reply arrived). A clip in Flow's Trash still reads as `generated`, since Trash keeps it restorable. A status number other than done or running reads `failed`, with the number or Flow's own message in `failure_message`. If every load loses an unreadable reply, the command raises the same typed wire-format error as download recovery, with a one-time rerun hint; a status reply that carries an error instead of a record raises it too. A profile with no saved session exits `8`. It also reports the catalog status plus existing local files. A media ID must already be in the local catalog so gflow can resolve its profile and project.

Without `--profile` the lookup spans **every profile** in the catalog — matching the cross-profile default of `gflow data list`. Pass `--profile NAME` to scope to a specific profile (this is the way to disambiguate the rare case where two profiles share the same Flow `media_id`; the command refuses to guess and lists the candidates annotated with `kind`). See [#87](https://github.com/ffroliva/gflow-cli/issues/87).

```text
gflow data media MEDIA_ID [--profile NAME] [--check] [-o json|table]

Arguments:
  MEDIA_ID              Flow media UUID (e.g. ddb6ef97-262d-49f4-8269-4a28c0fae6a2). [required]

Options:
  --profile NAME        Scope the lookup to a specific profile.
                        Default: search all profiles.
  --check               Read Flow's generation status without downloading media.
  -o, --output          Output format (json|table).
  --json                Alias for -o json.
```

Without `--check` the JSON object has `media_id`, `profile`, `project_id`, `kind`, `prompt`, `submitted_prompt`, `tools` and `local_files`, read from the catalog with no call to Flow (MCP twin: `gflow_show_media`). `submitted_prompt` equals `prompt` when no tool rewrote it. Each `tools` entry has `name`, `version`, `config_hash`, `outcome` (`applied`, `skipped` or `truncated`) and `text`, plus `model` and `params`, which `GFLOW_CLI_HISTORY_PROMPTS=redacted` replaces with `params_hash`; in that mode `prompt`, `submitted_prompt` and every `text` are `null`. `gflow data list images --json` and `list videos --json` carry the same `prompt`, `submitted_prompt` and `tools`.

With `--check` the JSON object has `media_id`, `state`, `profile`, `project_id`, `workflow_id`, `flow_status`, `failure_message`, `local_state`, `catalog_status`, and `local_files`. `state` is Flow's answer: `generated`, `still_running`, `failed`, `unknown`, or `not_found_on_flow`. `local_state` is `stored` when a recorded local file exists, `generated_not_stored` when the asset status is successful but no local file exists, `failed` when the operation or asset failed, or `pending` for an unfinished asset. A successful asset status takes precedence over a failed download operation. The check refuses an ID absent from the local catalog because it cannot determine the owning profile and project.

**Example output:**

```text
Profile:    default
Media ID:   ddb6ef97-262d-49f4-8269-4a28c0fae6a2
Project ID: f1a2b3c4-0000-0000-0000-000000000001
Kind:       image
Paths:
  /home/user/Downloads/gflow-cli/images/2026-05-24/ddb6ef97_1.png
  /home/user/Downloads/gflow-cli/images/2026-05-24/ddb6ef97_2.png
```

When [`GFLOW_CLI_STORAGE_URI`](EXTERNAL_STORAGE.md) was active for the run, the
same command prints `cloud_uri_1`, `cloud_uri_2`, and so on instead of
`local_path_N` rows.

Exit codes: `0` success (including `not_found_on_flow` with `--check`), `7` unreadable or error status reply, `8` no saved session for the profile, `11` unsupported media kind, `16` database error or media ID missing from the catalog (see exit code table below).

## `gflow media trash` and `gflow media restore`

Move generated media items (images, videos) and uploaded images to Flow's Trash or restore them back to the project ([#1363](https://github.com/ffroliva/gflow-cli/issues/1363)).

Flow provides a restorable Trash: moving an item to Trash removes it from Flow project views and collections without permanently destroying it. Trashing and restoring are **credit-free** (0 credits) and execute directly over the wire using batchexecute RPC `pGCYOe`. When the direct read is off or unavailable, the same RPC is sent from a flow.google.com page in a headless browser under the default `auto` visibility; `GFLOW_CLI_BROWSER_VISIBILITY=headed` shows it ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)). The `--json` result reports `route` (`direct` or `ui`) and `visibility` (`null` on the direct route).

### `gflow media trash`

```text
gflow media trash ID [OPTIONS]

Options:
  --project PROJECT_ID           Flow project ID; the ID is still resolved
                                 through the local catalog.
  --profile TEXT                 Profile name to disambiguate or scope the lookup.
  -y, --yes                      Confirm trashing media without an interactive prompt.
  -o, --output [json|table|id]   Output format (json|table|id). [default: table]
  --json                         Alias for -o json.
```

- Accepts a Flow media UUID (`flow_media_id`), local catalog asset ID, or workflow UUID.
- An image is trashed by the id Flow's Trash takes for it, its workflow id, while the output and the restore hint keep the media id gflow reports for it ([#1451](https://github.com/ffroliva/gflow-cli/issues/1451)). A video is trashed by its media id. The catalog has no workflow id for an uploaded image, so gflow reads it from Flow's project listing first. Flow takes a few seconds to list a new upload; gflow waits up to about 45 s, then stops with exit 11 and sends nothing; run the command again in a minute.
- When `--project` is passed, the project comes from the option; the ID is still looked up in the local catalog under the profile, so a cataloged image is sent by its workflow id. An ID the catalog does not know is looked up in the project's listing, and sent as given if it is not there. An ID that matches several cataloged items under the profile resolves to the one in that project; if that still leaves more than one, the command refuses with exit 16 before anything is sent.
- Resolves the Flow project ID from the local catalog when `--project` is omitted.
- If the identifier matches assets across multiple profiles and `--profile` is unset, raises exit 16 (`DataStoreError`) requesting `--profile`.
- In interactive environments, prompts `Move <kind> <id> in project <project_id> (profile: <profile>) to Flow's Trash? [y/N]: ` unless `--yes` (`-y`) is supplied.
- In non-interactive environments (scripts, CI), `--yes` is required (exits 2 if omitted; emits JSON problem document when `--json` is set).

### `gflow media restore`

```text
gflow media restore ID [OPTIONS]

Options:
  --project PROJECT_ID           Flow project ID; the ID is still resolved
                                 through the local catalog.
  --profile TEXT                 Profile name to disambiguate or scope the lookup.
  -o, --output [json|table|id]   Output format (json|table|id). [default: table]
  --json                         Alias for -o json.
```

- Restores a trashed media item back to its Flow project over the wire.
- Takes the same IDs as `gflow media trash` and sends an image by its workflow id the same way; `--project` works the same way too.
- Clears the `metadata.archived` flag via `pGCYOe`.

Exit codes: `0` success, `2` confirmation missing in non-interactive shell or usage error, `16` ambiguous asset across profiles or catalog record missing.

**Local folders follow collections.**

Images generated with `--collection "World/Props"` (CLI or MCP) are saved in
`<output dir>/World/Props/`. `collection move` and `collection rename` move those files with their
collection and update the catalog.

- Only files gflow put in a collection folder are moved. Files saved with `--out` or an output
  file stay where you asked for them.
- Folder names are made safe for the file system (`..`, separators, reserved Windows names), nothing
  is written outside the output directory, and no file is overwritten (`name_2.png`).
- When sibling collections would share a folder (`What?` and `What*`, or `Props` and `props`), the
  others get a short id suffix (`What_~3f2a`). Files already saved stay until their next move or
  rename.
- A note is printed (and returned in `local_files.notes`) when a folder name differs from the
  collection title. Pass the Flow title to `--collection`, not the folder name.
- Folders are shared by projects that use the same collection names.
- If Flow succeeds and the local move fails, the file is kept and the command says where it is
  (`local_files.errors` in `--json`).

**Out of sync: gone from Flow, still local.**

When an item is deleted in Flow, its local file is kept and flagged **out of sync**; gflow never
deletes it. `collection delete` and `media trash` flag at once (`media restore` clears the flag).
Deletions made in the browser are noticed only when gflow reads the project again:
`collection list` and `data sync`. A failed read flags nothing. An empty listing flags nothing, a
partial one flags only items it names as trashed, and a file saved in the last 10 minutes is not
flagged for being absent. Only generated images and videos and uploaded images are: Flow's list
can leave out a character image, and edited or extended clips are not measured. `data sync` visits projects with nameless assets first, then projects
with downloads (newest first), and counts those `--max-projects` left out
(`downloaded_projects_unchecked` in `--json`). `--limit` caps them too. With `--since`, a project
is checked only if it has nameless assets in that range, not merely because it has downloads.

The flag shows in `collection list`, `data list images`, `data list videos` and `data media`, and in
the MCP tools `gflow_list_collections` and `gflow_show_media`. To put a flagged image back, upload
it: `gflow image upload <file> --project <id> --collection <path>` (MCP `gflow_upload_image`).
A successful upload clears the flag. Videos cannot be uploaded this way.

## `gflow data sync`

Reconcile the local catalog's display names against Flow's own project listings —
the source of the captions the media picker searches by. On labs.google that is
`flow.projectInitialData`; on flow.google.com it is the project page's `Zzl0ze` read
(below). **Credit-free**: one listing read per project (~0.5s, session-cookie auth);
no generation surface is touched. **Writes by
default** — pass `--dry-run` to preview.

**On flow.google.com: project titles, then captions and presence ([#1799](https://github.com/ffroliva/gflow-cli/issues/1799), [#1815](https://github.com/ffroliva/gflow-cli/issues/1815)).** Flow retired the labs
listing endpoint on flow.google.com (it answers 404), so there `--names` first syncs
**project titles**: it pages through Flow's own project listing
(`UpteDb`, 100 projects per call, the largest page Flow accepts) with a direct
read, no browser, and sets the stored title of every catalog project Flow lists.
Flow's title wins; `source` and `created_at` keep their own rules, a project the
catalog does not hold is never inserted, and an unchanged title is not counted.
Every page is read before anything is written, and the titles are written in one
transaction, so a failure on any page or row changes nothing. It then syncs **media display
names and presence** exactly as the labs sync below does, project by project, but reads each
project's contents from the project page's own listing (`Zzl0ze`) with a direct read and no
browser, so one call per nameless project, credit-free. That listing carries each item's
caption, and an item it no longer lists is ghost-marked only when the listing is known
complete: no page marker anywhere in the reply and fewer records than the largest reply
measured complete (377). Otherwise the captions are written, no ghost marks are set, and
the run counts the project in `incomplete_projects` with a warning. In one measurement an
item moved to Flow's Trash was still listed (so not ghost-marked); that is not guaranteed
for every item. A project deleted in Flow (Flow answers status 5, not found) is skipped and
counted in `projects_gone` with a warning; its rows are left as they are and the run does not
fail. Like the labs sync, this sweep needs `GFLOW_CLI_WIRE_READS` on. The route follows the host Flow served:
`GFLOW_CLI_FLOW_HOST=flow.google.com`, or `auto` (the default) when the profile's
last observed host is flow.google.com; otherwise the labs sync below runs.
`--project` limits which catalog projects are written, and paging stops once
every one of them is listed; `--project`, `--limit`, `--since`, `--all` and `--max-projects`
scope the caption sweep as they do the labs sync, and do not change the title sync (their
`--help` says so). Under `auto`, a profile
with no observed host runs the labs sync. When that sync ends in exit `7`, or in
exit `3` because the labs listing answered 401, the error's hint starts by saying to
run `gflow credits user --profile NAME` once for that profile, which records the
host if Flow now serves the account on flow.google.com; for exit `3` the sign-in
advice follows it. A profile with a recorded host does not get this hint.

- Output: `Sync titles: N project(s) listed in P page(s), W title(s) written.`, then the
  labs sync's `Sync: …` line for the captions. `--json` returns `mode: "titles_and_media"`,
  `route: "project_titles_wire"`, `media_route: "project_contents_wire"`,
  `projects_listed`, `pages`, `titles_written`, `truncated` and `warnings`, plus the labs
  sync's counts (`projects_visited`, `names_written`, `ghosts_marked`, `ghosts_cleared`,
  `rows_still_nameless`, `failures`), `projects_gone` and `incomplete_projects`. When the
  sweep fails after the titles were written, the `--json` error carries those fields in
  `error.sync_report`, so what was written is not lost.
  With `--dry-run`, `titles_written` counts the titles that would change; nothing
  is written. In text mode, `reading page N` goes to stderr for each page, unless
  text logs at INFO or DEBUG are on, which replace the progress lines and log no
  page; `--json` prints no progress.
- Paging stops at the last page (no next token), on a repeated token, or at a
  cap of 50 pages (5,000 projects). The last two set `truncated: true` and print
  a warning; projects past that point are not synced. An empty first page with
  no next token is an account with no projects; an empty page after the first,
  an empty page that still carries a next token, a reply that is not a list, or
  a page whose rows are not a list, is an unreadable listing (`unparseable`,
  below).
- When the direct read is unavailable, the command says so and changes nothing.
  The exit codes below are the legacy ones; with `GFLOW_CLI_EXIT_CODES=2` they
  follow the [stable core mapping](ERRORS.md#legacy-to-stable-core-mapping).
  Signed out (`signed_out_shell`, `http_401`, `redirect`) is exit `3`
  (`AuthExpiredError`, run `gflow auth renew --profile NAME` for the profile the
  sync used); an unreadable profile
  (`store_unreadable`, `no_chrome_version`) is exit `8` (`AuthMissingError`); a
  network failure is exit `6` (`NetworkError`); Flow refusing the read
  (`http_400`, `http_error`, or an in-band status code, `rpc_error`) is exit `1`
  (`FlowApiError`); a reply gflow cannot read (`unparseable`, `unexpected`) is
  exit `7` (`WireFormatError`); `GFLOW_CLI_WIRE_READS=0` (the macOS default) or
  a configured proxy is exit `11` (`ConfigurationError`; `gflow doctor` shows
  the direct read's health). Each names the route `project_titles_wire` (a caption read:
  `project_contents_wire`, recorded per project like any labs listing failure, exit `34` when
  some projects fail; signed out stops the run), reads
  `charged: no` and names the reason in its detail. A throttle (HTTP 429, or the
  in-band status code 8) is exit `4` (`RateLimitError`) and an HTTP 503 exit `6`
  (`NetworkError`), both with this route and `charged: no`.
- The read is fresh and uncached, and no generation command sends it.
- A row whose title is missing, blank or only control characters is skipped, so it
  never overwrites a stored title. Measured on 2026-12-05 over a 2,198-project
  listing: every row carried a non-blank title; none was empty, equal to its
  project id, or a placeholder such as "Untitled".

```text
gflow data sync --names [OPTIONS]

Options:
  --names               Sync display names + presence; on flow.google.com,
                        project titles too (required; the only sync mode,
                        explicit by design).
  --project ID          Limit the sweep to specific Flow project id(s); on
                        flow.google.com, also the projects whose titles are
                        written. Repeatable.
  --limit N             Visit at most N projects: nameless ones first,
                        then downloaded ones. On flow.google.com it bounds
                        the caption sweep, not the title sync.
  --since DATETIME      Only consider rows created at/after this time
                        (e.g. 2026-08-01 or 2026-08-01T12:00:00). On
                        flow.google.com it scopes the caption sweep, not
                        the title sync.
  --all                 Explicit full sweep of all nameless projects
                        (this is also the default scope). On
                        flow.google.com the title sync always reads every
                        project.
  --max-projects N      Hard cap on projects visited per run. On
                        flow.google.com it caps the caption sweep, not the
                        title sync.  [default: 50]
  --dry-run             Fetch listings and preview what would be written
                        (no DB writes). Without it, sync WRITES by default.
  --json                Emit a JSON summary instead of text.
  --profile NAME        Profile whose catalog rows to sync.
```

**What it fixes.** Rows recorded before the caption existed (Flow computes
display names asynchronously server-side), or recorded by a pre-0.58.0
version, have no stored name — so `--ref <uuid>` runs fall back to a duplicate
re-upload instead of a picker selection. One sync pass restores the names and
the picker path works again.

**Scoping.** The default sweep visits every project that still has nameless,
non-ghost rows, newest first. `--project` restricts to explicit project ids,
`--limit` caps how many nameless projects are considered, `--since` drops rows
created before the cutoff, and `--max-projects` is the hard visit cap on top
of whichever scope applies.

**Multiple profiles.** Sync operates on **one profile per run** — the
resolved default, or the one named with `--profile`. With several profiles,
run it once per profile. `gflow doctor` shows the per-profile split in its
catalog counts (e.g. `12 asset(s) have no display name (my-profile: 9, work: 3)`)
so you can see which profiles still need a pass.

**Ghost marking.** When a listing is provably complete (no pagination
markers) **and** contains at least one media item (a mass-tombstone guard
against a Flow shape drift hiding the whole `media[]` array), cataloged rows
whose media no longer exists remotely are flagged
`sync.status = "missing_remote"` — a tombstone, **never a deletion**: the
row and its provenance stay queryable, and tombstoned rows are skipped by
later sweeps. On a partial listing absence proves nothing, so nothing is
ghost-marked.

**Un-ghosting.** A tombstoned row whose media reappears in a later listing
has its tombstone cleared automatically; if still nameless it rejoins the
next sweep.

**Privacy gate.** Display names are prompt-derived captions, so under
`GFLOW_CLI_HISTORY_PROMPTS=redacted` sync refuses up front (exit `11`) with a
remediation naming the env var — nothing is fetched or written.

**Exit codes.** `0` success (including a no-op run); `34` partial failure —
some projects failed, at least one succeeded (`SyncPartialError`, retryable:
completed writes stay committed and a re-run resumes where it left off); `11`
redacted-mode refusal; `2` usage error (e.g. missing `--names`).

```bash
# Preview the full sweep without writing
gflow data sync --names --dry-run

# Restore names for one project
gflow data sync --names --project 6e4460fb-e955-4a44-806c-9b34d4998c9f

# Bounded background-friendly sweep, machine-readable summary
gflow data sync --names --limit 10 --json
```

Sync is **idempotent**: a second run over an already-reconciled catalog visits
nothing, writes nothing, and leaves every row's metadata byte-identical — safe
to schedule or re-run after a partial failure.

## `gflow data usage`

Count the images gflow generated against Flow's daily image limits, with the estimated reset
(#2000). Read-only, from the local catalog: no browser, no request to Flow, no credits. The CLI's usual
update check and telemetry upload still apply, as for every command.

```bash
gflow data usage [--profile NAME] [--json]
```

Flow limits image generation per model per day and resets a limit 24 hours after the first
generation with that model ([Flow help](https://support.google.com/flow/answer/16729550)). The
command lists each profile's open windows per limit pool (Nano Banana 2.1 and 2 Lite share one):
the images generated, the first use and the estimated reset. `--json` prints
`{"windows": [...], "note": "..."}` with UTC timestamps; the MCP twin `gflow_image_usage` returns
the same object. An image refused with `model-quota-reached` carries the same estimate for its
limit as `resets_at`.

This is not Flow's quota. Flow reports no count, and the command prints no limit or remaining
figure, because limits depend on the Google AI plan. Generations made in the web app or on
another machine are missing, so counts are a minimum and reset times are estimates. Images made with
`--provider gemini` use no Flow limit and are not counted. Nano Banana
3 has separate 1K and 2K limits, which are counted together. Image upscales,
`image layers`, `image svg`, file-built characters (`character create --image`,
which generate nothing), and character images recorded without a model are not counted;
unfinished or failed character creations are not counted.

## `gflow data stats`

Summarize local usage statistics over the last N weeks (default: 12). Shipped in v0.94.0 (#1164).

```text
gflow data stats [--weeks N] [--json]

Options:
  --weeks INTEGER RANGE  Number of weeks to summarize (1..53). [default: 12]
  --json                 Emit one JSON object instead of tables.
```

Displays:
1. **Top commands**: Invocation counts across CLI and MCP surfaces from local weekly telemetry counters (kept in `<home>/telemetry.db`). When telemetry is disabled or killed, reports that usage counters are off and names the switch in force.
2. **Generations**: Aggregated generation operations from the local catalog grouped by command, model, status, and month.
3. **Telemetry state**: The current telemetry state (`on` or `off`) and active kill switch, if any.

Spends no credits and makes no network requests of its own. Both `--json` and its MCP twin tool `gflow_usage_stats` emit the same structured output.

## `gflow config list | get | set | unset | path`

Reads and changes gflow's settings in the two `.env` files it loads: `<home>/.env` (machine-wide) and either the file given by `--env-file PATH` / `GFLOW_CLI_ENV_FILE` or `./.env` in the current directory, which wins over it for the same spelling of a key; where a key has an alias, the canonical spelling wins over the alias in either file. The environment wins over both. Global options (`--env-file`, `--verbose` / `-v`) work before or after subcommands (except `gflow update`, which defines its own `-v`/`--verbose`).

```text
gflow config list [--show-origin] [--all] [--json]
gflow config get KEY [--show-origin] [--json]
gflow config set KEY [VALUE] [--local] [--stdin]
gflow config unset KEY [--local]
gflow config path [--local]
```

- **`gflow config list`** — Prints `KEY=value` for each setting that has a value, then any unknown `GFLOW_*` or `FLOW_CLI_*` key by name and file (never its value), then a count line: `N keys set, M unknown; K keys use their defaults (gflow config list --all)`. A key that only a deprecated key sets is listed with what applies and the key that sets it, `GFLOW_CLI_BROWSER_VISIBILITY=headless   (from GFLOW_CLI_HEADLESS)`. `--all` adds the keys left at their default; `GFLOW_CLI_HOME` is also listed without it when a `<home>/.env` line sets it to no effect, and the note goes to stderr. `--show-origin` prefixes each line with where the value comes from: the absolute path of the file, or `env` or `default` when there is no file. With `--json`, every row carries `state` (`set` or `unset`), `value` (as stored, `null` when no source holds it) and `effective` (what gflow applies); adding `--show-origin` gives each row `origin` (`env`, `./.env`, `env-file`, `<home>/.env`, `config.toml`, `telemetry` or `default`), `path` and `note`. Secrets are masked: a value of 12 or more characters shows its last 4, a shorter one shows none, and the browser proxy never shows a suffix. In the URL keys `GFLOW_CLI_LLM_BASE_URL` and `GFLOW_CLI_STORAGE_URI`, everything before the URL's last `@` is hidden (`https://••••@host`), so a `user:password@` never prints, even when the password holds `@`, `/` or `#`; an `@` in the path hides the host too.
- **`gflow config get KEY`** — Prints the value gflow applies for `KEY`, alone on stdout, and exits 0; when no value applies (unset with no default, or a stored value the key refuses, which stops every other command) it prints nothing and exits 1, as `git config --get` does. Notes and errors go to stderr: a deprecated key prints its stored value and the note `deprecated; applies as GFLOW_CLI_BROWSER_VISIBILITY=headless`. `--json` exits 0 for any known key whose files can be read (an unknown key exits 2, an unreadable file 11) and prints `key`, `state`, `value`, `effective`, `sensitive`, `via`, `origin`, `path` and `note`; `via` names the deprecated key that sets the value, if any.
- **`gflow config set KEY [VALUE]`** — Writes `<home>/.env`, or the active named/CWD `.env` file with `--local`, after validating the value with the rules startup applies. It prints nothing on success; when another source still takes precedence over the written value (the environment, the named/CWD `.env` over `<home>/.env`, or the canonical spelling over an alias), a warning on stderr names it. The written value is the string typed. Two `set` commands run at the same time on the same file can lose one change; run them one after another. Refusals exit 2:
  - A secret (`GFLOW_CLI_LLM_API_KEY`, ...) given on the command line is refused with advice to rotate it, since it is now in shell history. Omit `VALUE` for a hidden prompt, or pipe it in with `--stdin`. An empty `--stdin` is refused: use `unset` to remove a key.
  - A value that starts with `-` needs `--` before it (`gflow config set KEY -- -value`).
  - A `${NAME}` reference is refused, because the dotenv reader would expand it.
  - A value containing CR, LF or NUL is refused.
  - An unknown key is refused with a "did you mean" hint.
  - *Environment-only* keys (`GFLOW_CLI_ENV_FILE`, `GFLOW_CLI_PROJECT_NAME`, `GFLOW_CLI_AUTH_BROWSER`, `GFLOW_CLI_LOG_REQUEST_HEADERS`, `GFLOW_CLI_EXPERIMENTAL_TRANSPORTS`) are refused; `list` and `get` show them from the environment only.
  - Deprecated keys (`GFLOW_CLI_HEADLESS`, `GFLOW_CLI_PREFER_CLASSIC`, `GFLOW_CLI_FORCE_AGENT_UI`) are refused, naming the successor.
  - `GFLOW_CLI_HOME` is writable only with `--local`.
  - The last three refusals come before any value is asked for: no prompt is shown and `--stdin` is not read.
  - `GFLOW_CLI_PROFILE` is stored by `gflow auth use` and `GFLOW_CLI_TELEMETRY` (`on` or `off`) by `gflow telemetry on|off`, with the same output; neither accepts `--local`.
- **`gflow config unset KEY`** — Removes every spelling of `KEY` from the file, whether or not the key is deprecated, so it is also the repair path for a stale line. An unknown `GFLOW_*` or `FLOW_CLI_*` key that `list` reports is removed from that file too, printing `removed KEY from PATH`; a key in no file is refused with exit 2 and the closest known or present key. Unsetting a delegated key is refused with exit 2, because neither dedicated command has an unset: `GFLOW_CLI_PROFILE` is managed by `gflow auth use NAME` and stored in `config.toml`, and `GFLOW_CLI_TELEMETRY` is managed by `gflow telemetry on|off`, where consent is an explicit act. `config.toml` and the telemetry state are left untouched.
- **`gflow config path`** — Prints the file `set` writes (`./.env`, or the active `--env-file` / `GFLOW_CLI_ENV_FILE`, with `--local`).

Every `.env` file `gflow config` writes is owner-only (mode `0600` on POSIX, a user-only ACL on Windows) and is replaced atomically. The `config.toml` and `telemetry.off` writes of the two delegated keys are not.

`config` runs even when an invalid value in a `.env` stops every other command (exit 11), so it can show and repair that value. That error names the key, its masked value, its source and the repair, on stderr: `-> Fix it: gflow config set KEY <value> --local`, `or use the default: gflow config unset KEY --local` ([CONFIGURATION § Troubleshooting](CONFIGURATION.md#troubleshooting)). It still stops with exit 11 when a `.env` cannot be read or is not UTF-8, or when a write would go through a symlink. The exception for an invalid value is `set GFLOW_CLI_PROFILE`: the profile store reads those files too, so it still exits 11, with a hint to find the value with `gflow config list --show-origin`. These commands spend no credits and make no network requests. Its MCP twin is the read-only resource `gflow://config`; writes are CLI-only ([MCP](MCP.md#resources-context-feeds)). Background and the full rules: [CONFIGURATION § Changing settings with `gflow config`](CONFIGURATION.md#changing-settings-with-gflow-config).

## `gflow telemetry status | show | on | off`

Inspect and control local weekly usage counters and the weekly usage upload. After a one-time notice in an interactive terminal, gflow sends one report of allow-listed weekly totals per completed week; no identifier is sent. In the EU/EEA uploads stay off until you run `gflow telemetry on`. Full privacy allowlists, local SQLite retention, and kill switches are documented in [TELEMETRY.md](TELEMETRY.md).

```text
gflow telemetry status [--json]
gflow telemetry show
gflow telemetry on
gflow telemetry off [--delete]
```

- **`gflow telemetry status`** — Displays what is counted locally, where the database lives (`<home>/telemetry.db`), and the active kill switch (`GFLOW_CLI_TELEMETRY`, `DO_NOT_TRACK`, or `<home>/telemetry.off`). Pass `--json` for a machine-readable summary.
- **`gflow telemetry show`** — Prints the complete weekly usage report for the current ISO week as JSON to stdout: exactly the report that would be uploaded for that week.
- **`gflow telemetry on`** — Allows weekly uploads. Required in the EU/EEA (explicit consent, recorded in `<home>/telemetry.consent`); elsewhere it clears an earlier `off`.
- **`gflow telemetry off [--delete]`** — Stops local counting and weekly uploads (writes `<home>/telemetry.off`). `--delete` also removes the local usage data. `GFLOW_CLI_TELEMETRY=0` or `DO_NOT_TRACK=1` do the same without a command.

These commands spend no credits and make no network requests themselves. The upload runs from other gflow commands, in a detached background process.

## `gflow feedback`

Drafts a GitHub issue from the newest complete incident bundle, or from the bundle with
`INCIDENT_ID`, and prints the title, the Markdown body and a URL that opens the
repository's Bug report form, prefilled. It sends no incident data, starts no process for the draft and opens no
browser; the form is reviewed before anything is filed. 0 credits, no Flow account.

```text
gflow feedback [INCIDENT_ID] [--json]
```

The body holds allow-listed manifest fields only: versions, OS, the command and its flag
names (never values), the error class, exit code and the Flow host served, never a project
or media id; the incident id is a local correlation id. A value gflow does not write (outside
its enum, class set or pattern) renders `unknown`. `--json` returns `{status, title, body, url}`; the MCP twin `gflow_feedback` returns the same
draft. Exit 2: unsafe incident id, nothing read. Exit 11: no complete bundle, or a linked
incidents folder, with a message naming `GFLOW_CLI_INCIDENT_CAPTURE`. Details:
[DEBUGGING § Filing an issue from a bundle](DEBUGGING.md#filing-an-issue-from-a-bundle-gflow-feedback).

## `gflow doctor`

Read-only pre-flight diagnostics over the local catalog, database, and
environment. Doctor **diagnoses, never heals**: nothing is migrated, repaired,
or written — not even pending schema migrations. All database access is
strictly read-only (SQLite may create transient `-wal`/`-shm` sidecar files
during the read-only open; the database itself is never modified), so it is
safe to run against a live catalog at any time. Two checks use the network,
both for the default profile: `auth.wire_read` sends one GET and one POST to
flow.google.com, and `models.catalog_drift` at most one more GET and one more
POST. Neither sends anything when `GFLOW_CLI_WIRE_READS=0` or a proxy is configured.

```text
gflow doctor [--json] [--composer PROJECT_ID [--profile NAME]]

Options:
  --json                  Emit a machine-readable JSON report
                          (experimental; shape may change).
  --composer PROJECT_ID   Also report which composer Flow serves on this
                          flow.google.com project (opens a browser).
  --profile NAME          Profile for --composer (default: the default profile).
```

Fifteen checks run on every invocation:

| Check id | Detects | Suggested remediation |
|---|---|---|
| `catalog.display_name_missing` | Assets with no recorded display name (the picker search key) | `gflow data sync --names` |
| `catalog.local_file_missing` | Cataloged local files that no longer exist on disk | `gflow data prune --dry-run` |
| `catalog.sha256_null` | Local files with no recorded sha256 | `gflow data sync` |
| `db.migration_drift` | Schema does not match the packaged migrations, or was written by a newer gflow-cli | `gflow data sync` / `gflow update` |
| `db.wal_state` | Stale `-wal`/`-shm` sidecars next to a non-WAL database; `PRAGMA quick_check` anomalies | Close other gflow processes and re-run; restore from backup on quick_check failures |
| `operations.stuck_started` | Operations in `started` for over 24h with no completion | `gflow data errors prune` |
| `queue.stuck_processing` | Queue tasks claimed as `processing` for over 24h | `gflow data prune --dry-run` |
| `env.deprecated_vars` | Deprecated env vars still set (`GFLOW_CLI_PREFER_CLASSIC`, `GFLOW_CLI_FORCE_AGENT_UI`, `GEMINI_API_KEY`, `GFLOW_CLI_HEADLESS` — its successor is `GFLOW_CLI_BROWSER_VISIBILITY`, and `false` now maps to `auto`), or `GFLOW_CLI_DB_PATH` disagreeing with the resolved settings path | Unset the variable / switch to its successor |
| `env.unknown_keys` | A `GFLOW_*` or `FLOW_CLI_*` key in `<home>/.env` or `./.env` that nothing reads (a misspelling, a removed setting, or `GFLOW_CLI_HOME` inside `<home>/.env`, which has no effect because the home is resolved before that file is read); the finding names the key and file, never the value, and exits `33` | Correct or remove the key in that file (`gflow config unset`); `gflow config list --all` lists the keys gflow reads |
| `env.browsers_missing` | Playwright Chromium is not installed, and no `CHROME_BINARY` is configured (only info when Gemini image generation needs no Flow profile) | `playwright install chromium` |
| `env.browser_binary` | Reports `CHROME_BINARY`, the browser every launch drives: `info` with its path, `pass` when unset, `warn` when the value is not an executable file (exit `33`, like any warn) | Point it at a Chromium-based browser, e.g. `/usr/bin/helium-browser` ([CONFIGURATION](CONFIGURATION.md#chrome_binary)) |
| `env.saved_logs` | The logs Claude Desktop keeps of gflow hold session cookies, tokens or signed links that gflow before v0.123.0 logged; the values are never shown | Close Claude Desktop, then `gflow logs clean --yes` |
| `auth.files_present` | No auth profiles, or profiles without saved cookies. With `GFLOW_CLI_GEMINI_MEDIA_API_KEY` set and no profile, the finding is `info` only because Gemini image generation needs none | `gflow auth login` |
| `env.gemini_api` | Reports, offline, whether `GFLOW_CLI_GEMINI_MEDIA_API_KEY` is set and whether Gemini interaction storage (`GFLOW_CLI_GEMINI_STORE`) is on; never the key, and never changes the exit code | [Images through the Gemini API](#images-through-the-gemini-api) |
| `env.browser_proxy` | Reports whether `GFLOW_CLI_BROWSER_PROXY` is set (`scheme://host:port`, never credentials); informational, never changes the exit code | Use the same proxy for `HTTPS_PROXY` and for signing in ([CONFIGURATION](CONFIGURATION.md#gflow_cli_browser_proxy)) |
| `auth.wire_read` | Whether the default profile's direct (browser-free) credits read works: `status=accepted build=<Flow build>` passes; any other status (`signed_out_shell`, `store_unreadable`, `disabled`, `proxy_configured`, `throttled`, `no_profile`, …) is info only and never changes the exit code, because credits then read through the browser. `account_mismatch` is the exception: a failed `gflow auth login --account` marked the profile, every command refuses it, and the finding warns (exit 33). One of the two network checks: one GET and one POST to flow.google.com, nothing with `GFLOW_CLI_WIRE_READS=0` | The finding's own hint (e.g. close Chrome on the profile, or `gflow auth login`) ([CONFIGURATION](CONFIGURATION.md#gflow_cli_wire_reads)) |
| `models.catalog_drift` | Whether Flow's model catalog (`HTrJv`, read directly with no browser, zero credits) still matches gflow's model list ([#1550](https://github.com/ffroliva/gflow-cli/issues/1550)): a mapped family Flow no longer lists before the retirement date gflow carries for it, an image model key Flow dropped, or a retirement date moved earlier on a mapped video or image family is a `warn` naming each difference (exit `33`), as is a reply with no model families; a family, image key or retirement date Flow added that gflow does not carry, a retiring family gone on or after its date, a change to a family gflow ignores (upscalers, text-to-speech), or a changed or unreadable credit cost on a tracked usage key (`credit cost of KEY (tier N) changed WAS -> NOW` or `... unreadable`; tiers 1-2 were measured equal to Flow's quote, tier 3 is copied from the catalog and unmeasured; [#1555](https://github.com/ffroliva/gflow-cli/issues/1555); `--max-credits` still caps by Flow's own quote) is `info` only (the finding still names it) unless a warning is also present; `N families, all mapped` passes. When the catalog cannot be read (direct reads off, a proxy, no profile, a signed-out or throttled session, a reply that cannot be decoded, or an unexpected read error) the check is `info` and starts with `skipped` | `gflow update --check`: a newer gflow may know the new models |

**`--composer PROJECT_ID` (opt-in, [#1386](https://github.com/ffroliva/gflow-cli/issues/1386)).**
Adds one check, `composer.served`, that opens the project on flow.google.com in the profile's
browser (headed, under the profile lease, so it waits for or refuses a profile another gflow
process holds) and reports which composer rendered. It waits at most 30 s for the composer and
**clicks nothing on the project page**: it does not close the agent panel, switch agent mode
off, or dismiss a dialog or the cookie bar, so the agent settings are left as they were. As for
every browser command, the startup before the page may pick the profile's own account on
Google's account chooser and refresh the profile's cached account locale. One page load is a
snapshot; Flow has been observed serving a different composer on a later load. A typed refusal
(a missing project, a signed-out session, a profile another process holds) is a `fail` finding
carrying gflow's own message and remediation. `--profile` without `--composer` is a usage
error (exit 2).

| Verdict | Meaning | Severity |
|---|---|---|
| `classic` | The classic composer, ready to drive | `pass` |
| `direct_command` | The UI uses Flow's `/` menu ([#2109](https://github.com/ffroliva/gflow-cli/issues/2109)). Generation through this menu stops with exit 11 unless `GFLOW_CLI_AGENT_CENTRIC_COMPOSER=1` accepts its unmeasured credit cost | `info` |
| `agent_mode` | Flow's Agent switch is on; a run that needs the classic composer switches it off first | `info` |
| `agent_panel` | The agent panel is open; a run that needs the classic composer closes it and switches agent mode off first | `info` |
| `agent_only` | The agent-only composer ([#799](https://github.com/ffroliva/gflow-cli/issues/799)): text-to-image and text-to-video only | `info` |
| `unknown` | None of the above rendered (a slow load, a landing page, or changed selectors) | `warn` (exit `33`) |

If a generation switches Agent off to reach the classic editor, the switch stays off.
See [UI mode and the Agent switch](CONFIGURATION.md#gflow_cli_ui_mode).

The MCP twin is the read-only tool `gflow_doctor_composer(project, profile)`
([MCP](MCP.md)), which returns the same verdict.

**Severity model.** Every check reports `pass`, `info`, `warn`, or `fail`.
`info` is worth knowing but not a defect — it never flips the overall status
or the exit code; only `warn`/`fail` do. On a fresh install before any
generation or sync creates `gflow.db`, the seven catalog, database,
operations, and queue checks report `info` (`no catalog database yet`) without
creating the database and without flipping the exit code to `33`; an existing
but corrupt or unreadable database still reports `fail` and exits `33`. In the
brew-doctor spirit the report itself says it best: findings are diagnostic
signals, not a to-do list — if everything is working as expected, there is no
need to chase them.

**Exit codes.** `0` when every check passes (info findings included), `33`
when any warn/fail finding is present — a successful diagnosis, not an error
class. Internal errors keep their standard typed codes (e.g. `16` when the
database cannot be opened at all — see the exit-code table below).

**`--json` (experimental).** Emits a machine-readable envelope whose contract
keys are `overall_status` (`ok`/`issues`) and `checks[]`, each entry carrying
at least `check` (the id from the table above) and `severity`. The shape may
grow; treat unknown keys as forward-compatible.

**Redacted history.** Doctor output is redaction-safe: rows are identified by
UUID only (never display-name values), and paths are sanitized. Under
`GFLOW_CLI_HISTORY_PROMPTS=redacted` the `catalog.display_name_missing` check
reports `info` instead of `warn` — name backfill is deliberately suppressed by
that privacy setting, so missing names are expected, not a defect.

### `gflow logs clean`

Finds session cookies, tokens and signed links in saved logs, and removes them on request. gflow before v0.123.0 could
log these values when a browser request failed
([GHSA-55jr-fh48-3x3f](https://github.com/ffroliva/gflow-cli/security/advisories/GHSA-55jr-fh48-3x3f)). No call to Flow,
no credits.

```bash
gflow logs clean [-f|--file PATH ...] [--dry-run | -y|--yes] [--json]

gflow logs clean                            # dry run on the logs Claude Desktop keeps of gflow
gflow logs clean --file run.log -f out/     # dry run on a file, and the logs in a folder
gflow logs clean --file run.log --yes       # remove the values, keep the rest; no backup
```

- gflow writes its log to stderr and keeps no log file, so name the files you saved. In a folder, only files ending in
  `.log`, `.txt`, `.json`, `.jsonl`, `.ndjson`, `.err` and `.out` are read; links and junctions in it are not followed.
- A dry run is the default, and `--dry-run` says so explicitly; only `--yes` changes a file. Values are counted, never
  shown.
- Close the program that writes a log first. A log seen to change during the clean is left as it is
  and reported, but a line written in the last moment before the file is replaced is lost.
- A program that wraps long lines can cut a value in two, and a part that no longer looks like a cookie or a token is not
  recognised. Delete a log you do not need instead of cleaning it.
- Cleaning a file does not end the session. If you shared one, remove that session at
  <https://myaccount.google.com/device-activity> or change the Google password, then run `gflow auth login`.

Exit code `0` when nothing is left, `33` when values or unreadable files remain.

## `gflow setup`

Run `gflow setup` after `uv tool install gflow-cli`, or rerun it to connect an
assistant later. Leave sign-in and assistant selection blank to skip both.
You can also run `gflow auth login --browser chrome` separately with a display.
The wizard spends no credits, accepts no upload terms and generates no media.

For a computer without uv, look for **INSTALL.md** in the assets of a
[stable release](https://github.com/ffroliva/gflow-cli/releases/latest).
Review the script for your platform before copying the matching command.
If the asset is absent, use the [manual uv installation](https://docs.astral.sh/uv/getting-started/installation/).
The command downloads a versioned script, checks its SHA-256 digest and runs it
with terminal input available. The digest identifies the script from that release.
You still trust the release publisher, uv, PyPI and the installed packages.
The script installs the current stable package, which can be newer than the script.

The installer uses a temporary working directory so a project's local `.env`
does not configure first sign-in. Running `gflow setup` yourself uses the normal
configuration for your current directory. Follow any PATH instructions printed
by the installer. If a download or checksum fails, check your connection, proxy
and release version before retrying. Keep verification enabled.

The wizard lists detected assistants. Enter comma-separated numbers, review
the selection and confirm it. Each selection uses [MCP setup](MCP.md) for
that client. Existing server entries are preserved. Restart changed clients.
The registered server can expose paid tools. If you need a credit-free server,
skip this step and configure `gflow mcp run --no-spend` manually.

For unattended installation, run the verified file with
`bash install.sh --non-interactive` or `.\install.ps1 -NonInteractive`.
For an installed CLI use `gflow setup --non-interactive`. CI and redirected
input or output also suppress prompts. Setup then runs only `gflow doctor`,
which can make read-only requests using an existing profile.

Exit 33 means diagnostics found something to inspect. The package can be
installed successfully even when a profile or Playwright Chromium is missing.
Exit 11 indicates a configuration or bootstrap failure. Resolve a conflicting
install with its original package manager. Use `gflow update` for upgrades.
To uninstall a uv tool use `uv tool uninstall gflow-cli`. Profiles, assistant
configuration and generated files are separate from the tool installation.
`uv tool upgrade` keeps the version constraint of an install: an exact pin such as
`gflow-cli==0.123.0` never moves, and a range such as `<0.124` stops at its limit. When
the installed version has no `gflow setup`, the installer names the constraint and prints
the `uv tool install "gflow-cli[<extras>]@latest"` command that removes it and keeps extras
such as `[tts]`. Add any `--with` package again; that command does not keep it.

## `gflow update`

Upgrade gflow-cli in place, through the package manager that installed it.
**Stop every other `gflow` process first** — see below.

```text
gflow update [--check] [-v|--verbose] [--json]
```

The installer is read off the install itself, never guessed from `PATH`:

| Marker in the install's venv root | Installer | Command run |
|---|---|---|
| `uv-receipt.toml` | `uv tool` | `uv tool upgrade gflow-cli` |
| `pipx_metadata.json` | `pipx` | `pipx upgrade gflow-cli` |
| neither | plain venv or user install | `<that interpreter> -m pip install --upgrade "gflow-cli[<extras>]"` (adds `--user` for a user-site install) |

**Extras are kept.** pip upgrades only what it is asked for, so on a pip install `gflow update`
requests every extra whose requirements are all installed (for example `gflow-cli[patchright]`),
and the extra's own pin moves with the release (#1322). `uv tool upgrade` and `pipx upgrade`
already reinstall the extras recorded at install time. The repair commands gflow prints carry
the same extras.

> [!NOTE]
> **One-time manual upgrade for pip installs at 0.101.2 and below ([#1322](https://github.com/ffroliva/gflow-cli/issues/1322)):**
> an install at <= 0.101.2 runs its *existing* `gflow update` code, which upgrades only
> `gflow-cli` and leaves an extra's pin behind. Upgrade once by hand with the extras named,
> for example `pip install -U 'gflow-cli[patchright]'`; every later `gflow update` keeps them.

`gflow update` first asks PyPI for the latest version (when PyPI answers, this
refreshes the once-a-day notice cache too). If you are already current it says so and runs
nothing. Otherwise it runs the manager with output captured (pass `-v`/`--verbose` to view it, or see it on failure), then re-reads the
venv's Playwright version: when the upgrade moved it, a hint gives you the exact
`<that venv's python> -m playwright install chromium` so the browser build matches. If PyPI is
unreachable the manager still runs — it is the authority on what is installable.

`--check` only reports installed vs latest plus the command that *would* run;
`-v` / `--verbose` streams the package manager's output live (with `--json` it stays
captured, so stdout is one JSON document; the root `gflow -v` only raises log verbosity);
`--json` returns `{status: "ok", installed, latest, update_available, installer,
command, upgraded, notes, blocked_by_python, reinstall_command}` (`latest` / `update_available` are `null` when PyPI could not
be reached; after an upgrade `latest` is the version the venv actually reports;
`notes` carries the Playwright hint and the Windows launcher caveat below;
`blocked_by_python` and `reinstall_command` are `null` unless the newest release excludes this Python, see below;
a `gflow update` that stops with the error below prints no JSON, so they appear only with `--check` or on a
report that did not fail).

**A release this Python cannot install is named, not retried.** The newest release declares the
Python versions it supports (`Requires-Python`). When the interpreter running gflow is outside that
range (for example Python 3.15 once a release carries `<3.15`), the manager only sees releases that
fit: it installs an older one, or exits 0 having installed nothing. `gflow update --check` reports the
release, the Python it needs, and the command that reinstalls gflow under a supported one
(`uv tool install --python 3.14 --force "gflow-cli"`; a `pipx` install gets the `pipx` form; a plain `pip`
install gets no command, because it lives in an environment you chose). `gflow update` runs the manager
first, and when that leaves the version unchanged it stops with exit 11 naming the Python instead of the
bare "still X". The daily update notice says the Python the release needs instead of "run `gflow update`"
and points to `gflow update --check`. When PyPI cannot be asked which Python a release needs, nothing
is flagged and the manager stays the authority.

`ConfigurationError` (exit 11) cases:

- **before anything is spawned** — an editable / local-path / VCS / source
  install (PEP 610 `direct_url.json` present): update those the way they were
  installed (`git pull`, reinstall from the checkout); `uv` / `pipx` detected
  but not on `PATH`, or a plain venv with no `pip` module (a `uv venv`): the
  message carries the exact command to run yourself; on Windows under pip, a
  launcher held by another program or missing from an interrupted update; on Windows
  under `uv tool`, another process running this install's launcher or interpreter;
- **after the manager ran** — first, the venv can no longer import gflow-cli at
  all (see below); then, the venv still reports the old version (a receipt
  pinned to one version makes `uv tool upgrade` a silent no-op, for instance),
  or the version could not be re-read at all. When the cause is that the newest
  release needs a Python this install does not run, the error says so and names the
  reinstall command (a `pip` install gets only the requirement). The manager's own
  output is above the error. One carve-out: when PyPI was unreachable *and* the manager exited 0
  *and* nothing changed, the manager simply found nothing newer — exit 0.

**A half-replaced environment is detected, not reported as a version.** Managers
replace files in place, so an interrupted run can leave a venv whose *metadata*
reads perfectly and whose *imports* are dead — measured on Windows in
[#848](https://github.com/ffroliva/gflow-cli/issues/848), where an aborted native
dependency swap left every command dying on `AttributeError: module 'greenlet'
has no attribute 'greenlet'` while the version still read `0.69.0`. After the
manager runs, `gflow update` therefore imports gflow-cli in a fresh isolated
interpreter before it looks at any version. If that import fails the command
exits 11 saying the install is unusable and quoting the interpreter's own last
line, and the remediation is a **forced reinstall**
(`uv tool install "gflow-cli==<version>" --force --reinstall`, or the pipx / pip
equivalent) — a plain `upgrade` cannot repair that state, because it reads the
metadata, finds it current and changes nothing.

The venv is the truth, not the manager's exit code: after the manager runs,
`gflow update` re-reads the installed gflow-cli version from a fresh interpreter
and reports *that*. **Windows:** on `uv tool upgrade`, the new wheel installs into
site-packages before updating entrypoints, then uv exits 1 copying the launcher
("os error 32"). The upgrade *did* happen — the launcher only points at the venv's
python — so `gflow update` reports it as upgraded, prints the manager's captured
output, and adds a note quoting its exit code. On `pipx`, the running trampoline is
outside the venv, so pip upgrades the venv cleanly and pipx skips overwriting the
bin copy.

Under a **pip virtual environment or user install**, on Windows `gflow update`
renames the running console-script launchers aside before pip runs
([#1298](https://github.com/ffroliva/gflow-cli/issues/1298)). Pip can then uninstall old
files and create fresh launchers cleanly. User-site installs (`pip install --user`)
are detected and upgraded with `--user` so pip does not create a duplicate shadowing
copy. If another running gflow process (an MCP server, `gflow serve`) holds a
launcher, the update stops before changing anything (exit 11) to protect the
environment. Any launcher pip did not recreate is restored. On any other rename error
(for example access denied on an all-users Python), the update runs as before without
the guard. Leftover launcher backups (`*.gflow-update-<pid>.old`) from an earlier update
are removed on subsequent runs, including `gflow update --check`.

> [!NOTE]
> **One-time manual upgrade for Windows pip installs at 0.99.0 and below ([#1298](https://github.com/ffroliva/gflow-cli/issues/1298)):**
> Because installs at <= 0.99.0 run their *existing* `gflow update` code, upgrading
> directly via `gflow update` hits the old launcher lock and leaves the environment
> stripped of `gflow_cli`. Close every gflow process, then run this one-time command
> instead:
>
> Virtual environment:
> ```powershell
> <venv>\Scripts\python.exe -m pip install --upgrade gflow-cli
> ```
>
> Name any extras you installed in the spec (for example `"gflow-cli[patchright]"`), or
> pip upgrades gflow-cli alone and the extra's pin stays behind. The same applies when you
> already run the latest release with an outdated extra: `gflow update` finds nothing newer
> and changes nothing, so run `pip install --upgrade "gflow-cli[patchright]"` once by hand.
>
> User-site install (`--user` — use the interpreter that owns the install, where `3.12` is the Python version gflow was installed under; `gflow --version` does not show it, but `py -0p` lists the interpreters):
> ```powershell
> py -3.12 -m pip install --user --upgrade gflow-cli
> ```
>
> Once upgraded past 0.99.0, normal `gflow update` handles future upgrades cleanly.

Under a **`uv tool` install on Windows**, `gflow update` first lists the running processes
([#2208](https://github.com/ffroliva/gflow-cli/issues/2208)). When another process runs this
install's `gflow.exe` launcher or its `python.exe`, the command exits 11 before it starts `uv`,
names each such process by pid and executable name, and changes nothing. The process running
the update and its own launcher are not counted; a `gflow` server whose terminal runs the update is. Close the processes it names, then
run `gflow update` again. A process whose image Windows does not let `gflow update` open (an
elevated process, or one of another user) is not counted. `gflow update --check` does not run
this check. An update goes ahead when Windows does not give the process list or the install's
launcher list is damaged; when that list is missing, only `python.exe` is looked for.

**Stop every other `gflow` process BEFORE you upgrade — not after.** On a Windows pip
install, another gflow process holding a launcher causes `gflow update` to refuse before
`pip` runs, which protects the install, and on a `uv tool` install it refuses before `uv`
runs when another process runs this install's launcher or interpreter; under `pipx` and on
other platforms nothing checks. An interrupted or failed `pip` / installer run can
still leave `gflow` unimportable, and the repair is the force-reinstall command `gflow update`
prints. The holder
reported so far is **`gflow mcp run`**: an editor with gflow registered as an MCP server
starts one per session, and they outlive the command that started them. Reported with a
reproduction in
[#848](https://github.com/ffroliva/gflow-cli/issues/848#issuecomment-5704903340):
`uv tool install --force` failed with *"Access is denied"* on
`…\uv\tools\gflow-cli\Scripts` and left the install answering
`No module named 'gflow_cli'` until those processes were stopped and the install
re-run.

Close the editor sessions (or stop the servers) first. On Windows,
`tasklist | findstr gflow` lists image names only — a server registered as
`uv run gflow …` shows up as `uv.exe`, not `gflow.exe`; elsewhere
`pgrep -fa gflow` prints the command line it matched, so you can see what you
are about to stop. The `uv tool` check on Windows sees only processes that run this
install's launcher or interpreter, so a server started through another program is not
named. If an upgrade does abort anyway, the exit-11 **forced
reinstall** above is the repair — run it from a shell with no gflow running.

Restart any running `gflow serve` / MCP server afterwards too; a long-lived
process keeps the old code until it restarts. There is deliberately no MCP twin
of this command: a server must not replace its own code underneath itself.

Every command (other than `gflow update` itself) also prints an **update banner** on stderr (a one-line notice when
stderr is not a terminal) when a newer release is known — see
[CONFIGURATION § GFLOW_CLI_UPDATE_CHECK](CONFIGURATION.md#gflow_cli_update_check)
for the once-a-day cache and how to silence it.

## `gflow cancel`

Abort a queued job by id (#1198). **Abort** is local: gflow drops the job, or stops a
claimed one before it submits. **Cancel** would be server-side, and gflow cannot do it:
once a gflow worker has submitted a generation to Flow, Flow cannot be told to stop it, so
it may keep running and may still be charged (`cancel.server` is `no`). The command reads
and writes only the local queue and sends nothing to Flow. The MCP twin is `tasks/cancel`,
which calls the same function.

```text
gflow cancel TASK_ID [--json]
```

| Job state | What happens | Exit | `--json` |
|---|---|---|---|
| queued (`pending`), or claimed by a worker that has not submitted it yet | state `cancelled`; a worker that claimed it stops before submitting; nothing is charged | 0 | `state: cancelled`, `charged: no` |
| submitted by a gflow worker (`processing` past its submit), or already `abandoned` | state `abandoned`: Flow cannot cancel it, so the generation may keep running; a worker still running it keeps polling to record the result | 22 | `state: abandoned`, `cancel.server: no`, `charged: maybe`, `next_action: reconcile`, plus the `server-cancel-unavailable` problem details under `error` |
| finished (`completed`, `failed`, `indeterminate`) or already `cancelled` | nothing changes; the state is echoed | 0 | `state: <state>` |
| unknown id | `TaskNotFoundError` | 1 | `status: fail`, `error.type: …/task-not-found` |

The check and the write happen in one transaction, and a worker re-reads its row at the
moment before it submits, so `cancelled` means nothing was submitted. A cancelled or
abandoned row keeps that state: if the worker finishes later, the queue row still reads
`abandoned`, and what Flow produced is recorded in the local catalog (and the row's
`flow_media_id`), which is where [`gflow reconcile`](#gflow-reconcile) looks. Once reconcile has
recorded the outcome, cancelling again echoes it with exit 0. Exit 22 is shared with
`UpscaleUnavailableError` (a capability that is not available; do not retry) until the
exit-code redesign in #1202; branch on the `type` URI
(`https://gflow-cli.dev/errors/server-cancel-unavailable`, [ERRORS.md](ERRORS.md)).

The `cancel.server` key has a dot in it, so `jq` needs it quoted:

```bash
gflow cancel 3f2c… --json | jq '{state, charged, next_action, server: ."cancel.server"}'
```

## `gflow reconcile`

Settle a queued job whose outcome gflow lost (#1199): a `wait=false` job that a restart, a crash or
`gflow cancel` stopped after its submit (`indeterminate`, `abandoned`, or `processing` with no gflow process
left running it), or a `failed` one whose error says `next_action: reconcile`. The command
reads the job's Flow project once, with no browser and for 0 credits, and records what Flow shows. It
submits nothing and downloads nothing. The MCP twin is `gflow_reconcile_task`.

```text
gflow reconcile TASK_ID [--json]
```

| Flow's listing | `outcome` | Queue row | Exit | `charged` / `next_action` |
|---|---|---|---|---|
| every clip or image of the job, finished | `completed` | `completed` | 0 | `yes` for a video, `no` for an image / `none` |
| every clip of the job, failed | `failed` | `failed`, with Flow's reason | 0 | `maybe` / `none` |
| a clip still being generated | `running` | unchanged (¹) | 26 | `maybe` / `wait` |
| anything else | `unknown` | unchanged (¹) | 26 | `maybe` / `reconcile` |

(¹) A `processing` job whose process died becomes `indeterminate`. `charged` stays `yes` when the job
already recorded a charge.

A job in any other state is echoed with `outcome: null` and exit 0; one whose process died before the
submit is recorded as `failed` with `charged: no`. An unknown id is `TaskNotFoundError`
(exit 1), and a Gemini API job is refused (exit 11).

The job is matched only by the media ids Flow returned for it, never by its prompt. `reason` says why a job
stays `unknown`:

- the job stopped before Flow answered its submit, or recorded no media id or project;
- it recorded fewer results than it asked for;
- Flow's listing does not name one of its results, names results with different outcomes, or may be
  incomplete (377 or more items; a result it lists as finished still settles);
- the job changed while Flow was being read (run the command again);
- the project no longer exists;
- it is a movie, edit or extend job, which can hold several generations.

An `unknown` job may still have been charged: a result missing from the listing is not proof that nothing
was generated.

A job that MCP clients already read as cancelled keeps its state, because a cancelled task stays cancelled
under SEP-2663. The outcome is recorded next to that state, and `outcome` and `charged` report it.

The read uses the profile's saved session and needs `GFLOW_CLI_WIRE_READS` (off by default on macOS; not
used with a proxy). When it is not available the command exits 11, names the setting and records no outcome.
`charged` in an error of this command is the job's: `yes` when that is recorded, else `maybe`, although the read is free.

```bash
gflow reconcile 3f2c… --json | jq '{outcome, state, charged, next_action, reason, media_ids}'
```

## `gflow models`

Print the image and video model catalog — the source of truth for what
`--model` accepts on the generation commands. Defaults to a Rich table; pass
`--json` for a single machine-readable object.

```text
gflow models [list] [--profile NAME] [--refresh] [--json]
gflow models show MODEL_ID [--profile NAME] [--refresh] [--json]
```

Bare `gflow models` is an alias of `gflow models list`: same options, same output.

Per model the catalog reports: `name`, `label` (image models: the name Flow's
model menu shows, read on English accounts, such as `Nano Banana Pro`; display
only), the CLI aliases the matching generation command's `--model` choice
actually accepts, `ref_cap` (max reference images),
plus `default` and `providers` (image models) and `max_duration` (video models). `providers`
lists what serves the model: `flow`, and `gemini` for the models `image t2i` / `i2i` also take with
[`--provider gemini`](#images-through-the-gemini-api) (`nano2`, `nano3`, `nano-pro`, `nano2-lite`). Because it is
built from the same `Model` / `VideoModel` enums + alias maps the generation
commands use, any alias it prints is guaranteed to be accepted back by
`--model` — a UI populating its model picker from `gflow models --json` can
round-trip every value. MCP clients read the same object from
`gflow_list_models` ([#883](https://github.com/ffroliva/gflow-cli/issues/883)).

```bash
# Human-readable table
gflow models

# Machine-readable catalog for a worker / model picker
gflow models --json

# Read retirement dates directly from Flow's live model catalog for one profile (no browser, no spend)
gflow models list -o json --profile myprofile --refresh

# One model's limits: aliases, ref cap, durations (video) or Flow name (image), aspects
gflow models show omni-1.2

# The same object gflow_list_models carries for that model (#1196)
gflow models show NARWHAL --json
```

`show` takes a model's `name` or any spelling the generation commands' `--model`
resolves (`omni-1.2`, `veo_lite`, `NARWHAL`, ...). Its `--json`
emits that model's catalog entry exactly as `gflow_list_models` returns it, so a
script reading one model needs no list parsing. Video entries carry `durations`,
the clip lengths `--duration` accepts for that model (Veo 3.1 Lite: 4, 6, 8;
Omni 1.2 Flash: 3 to 15), next to `max_duration`. Image and video entries carry `retires_on` (the
ISO date Flow retires the model or `null`; the table shows it as the `retires on`
column) and per-model retirement provenance (`retires_on_source`: `"live"` or `"static"`, and
`retires_on_observed_at`: UTC ISO-8601 timestamp or `null`). The top-level JSON
object carries `provenance: {"source": "live" | "static", "observed_at": ...}`
([#1375](https://github.com/ffroliva/gflow-cli/issues/1375)).

When a profile is available and direct reads are enabled (`GFLOW_CLI_WIRE_READS`),
`gflow models` reads Flow's `HTrJv` model catalog directly without starting a
browser and caches parsed family-level fields (`key`, `enabled`, `retires_on`) per
profile under `GFLOW_CLI_HOME` (mode `0600` / owner-only ACL, atomic write) for
24 hours. When a reply omits a mapped family, readable dates from the remaining
mapped families are still cached for 24 hours without replacing a fresh complete
snapshot and without treating absent families as retired; empty or unmapped-only
replies are not saved. Pass `--refresh` to fetch live dates again even when
a snapshot is fresh; an incomplete reply still does not replace a complete one;
any wire failure, disabled direct read, or missing profile falls back to a fresh
snapshot (if present) and then to the built-in static table, never launching a
browser. Generation commands never hit the network for retirement dates — they
consult at most the profile's local snapshot (falling back to static). The table
view adds the model's section aspects and retirement provenance for context. An
unknown id exits 2 and names up to three closest models. That is a Click usage
error: the message goes to stderr and stdout stays empty, even with `--json`. The
catalog does not carry per-model generation modes or host availability, so `show`
does not report them.

## `gflow capabilities`

Declare what this gflow can drive: one value per capability (`yes`, `no`,
`partial`, `unknown`), with a note on every `partial`. It makes no call to Flow and
opens no browser; its inputs are `GFLOW_CLI_FLOW_HOST` (`host` reports that setting) and
the host an earlier command recorded Flow serving the profile (`host_observed`:
`{"host", "observed_at", "age_seconds"}`, or `null` when nothing was recorded; a dated
observation, never a basis for a capability). `--profile NAME` selects the profile and
refuses one with no directory (exit 2). MCP clients read the same document from the
resources `capabilities://self` and `capabilities://self/{profile}` (except on a no-spend
server, where generation is `no`)
([#1197](https://github.com/ffroliva/gflow-cli/issues/1197),
[#1212](https://github.com/ffroliva/gflow-cli/issues/1212)). Every key's meaning:
[CAPABILITIES.md](CAPABILITIES.md).

```bash
gflow capabilities                       # table
gflow capabilities --json                # {"schema": 1, "adapter": ..., "host": ..., "host_observed": ..., "capabilities": {...}, "notes": {...}}
gflow capabilities --profile NAME --json # that profile's host_observed
```

```json
"host_observed": {"host": "flow.google.com", "observed_at": "2026-12-03T19:00:00Z", "age_seconds": 42}
```

## JSON output (`--json`)

The generation commands (`image t2i` / `image i2i`, `video t2v` / `i2v` /
`r2v`, and the `image generate` / `video generate` bridges that resolve to them), `auth list`, `gflow models`, `gflow capabilities`, and `gflow docs` accept `--json` for machine-to-machine
use. When set:

- The command emits **one** parseable JSON object (or array, for `auth list`)
  on **stdout** and nothing else — progress chatter is suppressed and structured
  logs go to **stderr**, so `json.loads(stdout)` always succeeds.
- `image t2i/i2i` emits the complete `GeneratedImage` result (`media_name`,
  `workflow_id`, `seed`, `prompt`, `model_name_type`, `aspect_ratio`,
  `dimensions`, `fife_url`, `is_signed_url`) plus the on-disk `local_path`;
  `ref_count` is included on `i2i`. When Flow returns fewer images than `--count`,
  the returned ones are saved, the exit code is 0, a `client.images_missing` warning
  is logged on stderr, and the object carries
  `"warnings": [{"type": "images_missing", "requested": 4, "returned": 3}]`
  (no `warnings` key otherwise); without `--json` one `3 of 4 images returned` line
  follows the table, and `--out-file` keeps the numbered names whenever `--count` is
  above 1. Multi-prompt `t2i`, `gflow run` and `gflow image batch` mark the row
  `3 of 4 images returned`; `gflow run --resume` generates a short row again in
  full. Runs that read the images off the page instead of
  Flow's reply (Agent mode, an agent-only composer, a lost reply) fail when some
  are missing. Every saved image is also checked against the request, at no cost
  (one read of the file just written): a decoded size more than 5 % off the requested
  aspect (`{"type": "aspect_mismatch", "requested": "16:9", "width": 1024, "height": 768}`),
  a result byte-identical to a local reference image (`{"type": "echoed_reference"}`),
  and a file under 8 KB (`{"type": "tiny_file", "bytes": 512, "min_bytes": 8192}`). Each
  entry carries the image's `media_name` and joins the same `warnings` list, after a
  `project_title_unconfirmed` entry when a project gflow created kept another title; without
  `--json` it is a yellow line under the table, and `gflow run` / `gflow image batch`
  add it to the row. A check never fails the run and never moves or deletes the file.
  Single-prompt only — `--json` rejects
  multi-prompt batches with a Click usage error.
- Every `image t2i/i2i` and `video t2v/i2v/r2v` result also carries `route`
  (`direct` when the request went over direct HTTP, `ui` when Flow's UI was driven),
  `visibility` (`headless` / `headed`, `null` when unknown) and `retried` (`true` when
  Flow refused the first direct submit unbilled and the single retry produced the
  result); see [BROWSER_MODES](BROWSER_MODES.md).
  **`model_name_type` is `null` when Flow served the account from
  `flow.google.com`** — that host's reply carries no model field, and gflow
  reports what it observed rather than echoing your `--model` back (#789; on
  the agent-only composer too, #1012). It is
  also `null` in the `model` column of `gflow data` for those assets. On
  `labs.google` it is Flow's own value, e.g. `"NARWHAL"`.
- `video t2v/i2v/r2v` emits the `VideoResult` (`status`, `command`, `media_id`,
  `generation_status`, `succeeded`, `local_path`, `failure_reasons`,
  `error_message`) plus the request echo (`model`, `mode`, `aspect`,
  `duration`, `resolution`, `count`, `seed`). `model`, `duration` and `resolution` report the
  request that was sent to Flow (`VideoResult.sent_request`) when the direct path resolved
  one: a bare `video t2v` names no model, and `model` then carries the account's selected
  model, with `duration` and `resolution` as sent. Otherwise they echo the parsed request,
  and `resolution` is `null` when none was set.
- `image generate` / `video generate` emit the payload of the verb they resolved to, plus a
  top-level `"mode"` (`t2i`, `i2i`, `t2v`, `i2v` or `r2v`), on success and on failure.
- On failure, the command still emits a JSON payload — an RFC 9457
  problem-details object including a `retryable` flag that a worker scheduler
  can key its retry-vs-absorb decision off (by default true for WAF /
  rate-limit / network / timeout, but read the emitted value: a video poll that
  times out after the submit reads `false` with `next_action: "reconcile"`), plus
  `charged` (`no` / `maybe` / `yes`) and
  `next_action` (#1201) — and exits with the same non-zero code as the Rich path.
  Every `type`, its exit code and those defaults: [ERRORS.md](ERRORS.md).
- A failure before the command runs is a JSON error too, with exit 2 and `charged: "no"`, using
  the same `type` the MCP server returns for it: no profile, or no saved session for it
  (`no-profile`, `next_action: "reauth"`); several profiles and no default
  (`no-default-profile`, `fix_input`); a usage error raised by the command, such as an
  unresolvable `--project` or a malformed media id (`bad-parameter`, `fix_input`). An option
  Click rejects while parsing the command line (an unknown option, a value outside a choice
  list) still prints Click's text error
  ([#1589](https://github.com/ffroliva/gflow-cli/issues/1589)).
- One exception: a `video t2v/i2v/r2v` that Flow accepted and then reported
  failed emits the `VideoResult` above with `status: "fail"`, not a
  problem-details object. It has no `type` or `retryable`; it carries
  `charged: "maybe"`, `next_action: "reconcile"` and the clip's media id as
  `operation_id` at the top level.

The data-layer recorder fires regardless of `--json`, so audit history is
independent of the output channel.

## `gflow mcp`

Model Context Protocol server for IDE/agent integration. Full reference: [MCP.md](MCP.md).

- **`gflow mcp run [--profile NAME] [--no-spend]`** — start the MCP server over **stdio** (Claude Desktop, Cursor, VS Code). Auto-selects your default profile; pin one with `--profile` or `GFLOW_CLI_PROFILE`. `--no-spend` (#496) never registers the credit-spending tools (`gflow_generate_image`, `gflow_generate_video`, `gflow_upscale_video`, `gflow_extend_video`, `gflow_edit_video`, `gflow_movie_run`, `gflow_generate_audio`), so a connected agent cannot even see them in `tools/list` — read-only tools stay available. Image upscale stays available for `2k` and refuses `4k` before opening a browser. `GFLOW_MCP_NO_SPEND=1` does the same and also covers `gflow serve` (which takes the same flag). See [CONFIGURATION § GFLOW_MCP_NO_SPEND](CONFIGURATION.md#gflow_mcp_no_spend).
- **`gflow mcp setup [--target claude-desktop|cursor|vscode|codex|claude-code]`** — add the gflow server, with the full path to `gflow`, to a client's config; without `--target`, to every client found on the machine (exit 11 when none is found or one cannot be configured). Non-destructive: existing content is merged, an existing `gflow`/`gflow-cli` entry is left untouched ("Already configured"), a pre-existing file is backed up once as `<name>.gflow-backup`, and a corrupt config fails loud (exit 11) without being modified. Claude Code is the exception: it is configured through `claude mcp add --scope user`, so gflow writes no backup for it. See [MCP.md § Setup Instructions](MCP.md#4-setup-instructions).

For MCP over HTTP, see `gflow serve` and [MCP.md](MCP.md).

## `gflow run`

Sequential JSON-described batch image generation. New in v0.5.0a1.

```text
gflow run --config FILE [--output-dir DIR] [--profile NAME] [--project ID] [--resume] [--continue-on-error|--fail-fast] [--browser-visibility auto|headless|headed]
```

`--browser-visibility` overrides `GFLOW_CLI_BROWSER_VISIBILITY` for the run: under `auto`, a run
whose rows are all measured shapes runs headless, and a run with any row that needs Flow's UI
launches headed for the whole run ([BROWSER_MODES](BROWSER_MODES.md)).

The config is a JSON file with a top-level `prompts` array; each entry
produces 1–4 images through one `FlowApiClient` session (one Playwright
browser, one Flow project; prompts run one after another).

By default each run creates a new Flow project titled `gflow-cli run`. Pass
`--project ID` (or set `"project"` in the config; the CLI wins) to generate every
row into an existing project instead, as `gflow image t2i --project` does: no
project is created, and a title already in the local catalog is kept (a project the
catalog has not seen yet is recorded without one, as with `t2i --project`).

### Config schema

```json
{
  "profile": "<your-profile>",
  "output_dir": "out/example-batch",
  "prompts": [
    {
      "text": "a quiet mountain lake at dawn, cinematic photography",
      "aspect_ratio": "9:16",
      "model": "nano2",
      "count": 1,
      "output_filename": "lake_scene"
    },
    {
      "text": "a sunlit forest path in autumn",
      "aspect_ratio": "16:9"
    }
  ]
}
```

| Key | Required | Default | Notes |
|---|---|---|---|
| `prompts` | **yes** | — | 1–50 entries. |
| `prompts[].text` | **yes** | — | 1–2000 chars. |
| `prompts[].aspect_ratio` | no | `9:16` | `9:16` / `16:9` / `1:1` / `4:3` / `3:4`, or Flow's 9 aspect-dropdown ratios (`8:1` / `4:1` / `21:9` / `3:2` / `5:4` / `1:8` / `1:4` / `2:3` / `4:5`, UI-routed on `flow.google.com`; exit 11 on accounts without the dropdown). |
| `prompts[].model` | no | `nano2` | Any image `--model` value: `nano2`, `nano21`, `nano2.1`, `nano-2.1`, `nano2-lite`, `nano3`, `nano-3`. |
| `prompts[].count` | no | `1` | 1–4. |
| `prompts[].output_filename` | no | `prompt_<index>` | Filename stem; saved as `<stem>_<image-index>.png`. |
| `prompts[].ref` | no | — | `"batch:N"` (generate from row N's image) or a local image file. See [Referencing an earlier row](#referencing-an-earlier-row) and [Referencing a local file](#referencing-a-local-file). |
| `profile` | no | active profile | CLI `--profile` overrides. |
| `transport` | no | unset (`GFLOW_CLI_TRANSPORT`, default `direct_http`) | `ui_automation` sends every row through Flow's UI. Experimental strategies need `GFLOW_CLI_EXPERIMENTAL_TRANSPORTS=1`. |
| `output_dir` | no | `<output root>/images/<YYYY-MM-DD>/` | CLI `--output-dir` overrides. The output root is `GFLOW_CLI_OUTPUT_DIR` (default: `gflow-cli` in your platform's Downloads folder, typically `~/Downloads/gflow-cli`). |
| `project` | no | new `gflow-cli run` project | Existing Flow project id (letters, digits, hyphens) to generate every row into. CLI `--project` overrides. |

### Error semantics

`--continue-on-error` (default): one prompt failing logs the error and continues. Final exit code is the max per-prompt exit code (so a `WafRejectionError` anywhere in the batch makes the whole run exit 10).

`--fail-fast`: first failure stops the batch. Remaining prompts are reported as SKIPPED in the summary table.

A row skipped because its parent failed (see below) is not an error of its own: the run exits with the parent's code.

### Referencing an earlier row

A row can generate from the image another row made: set `"ref": "batch:N"`, where `N` is
that row's position in `prompts` (0-based).

```json
{
  "prompts": [
    {"text": "a single red apple on a wooden table", "aspect_ratio": "1:1"},
    {"text": "the same apple, now green", "aspect_ratio": "1:1", "ref": "batch:0"},
    {"text": "the green apple on a blue plate", "aspect_ratio": "1:1", "ref": "batch:1"}
  ]
}
```

- **Nothing is uploaded.** Row N's image is already in the run's Flow project, so it is
  referenced where it is, by the handle Flow returned when it was generated. The project
  holds no duplicate.
- **Order.** Rows run in file order; a row that references a later row waits only until
  that row has run. Output names and the results table keep each row's own number.
- **A referenced row must make one image** (`"count": 1`, the default), so `batch:N`
  names exactly one image. Anything else is refused before the browser starts (exit 11),
  as are an out-of-range row, a row referencing itself, a cycle, and any form other than
  `batch:<number>` (no spaces, signs or leading zeros).
- **A failed parent.** Its direct dependents are skipped with "parent row N failed",
  and theirs with "parent row M was skipped"; none is submitted without its reference. A parent whose image
  was generated but whose download failed still counts as generated: its children run.
- **Tracking.** Each row is recorded in the local catalog; a referencing row is recorded
  as image-to-image with its parent as the input (`gflow data`).
- **Resume with `--resume`** ([#934](https://github.com/ffroliva/gflow-cli/issues/934)).
  Re-run the same config into the same project (`--project` or `"project"`; without one,
  exit 11) and output folder. A row whose files (`<stem>_<n>.<ext>`, e.g. `prompt_0_0.jpg`) are all there and are
  recorded in the local catalog as images of that project is shown as `RESUMED` and not
  submitted; its `batch:N` children reference it in place. Every other row is generated.
  The default output folder is dated, so to resume on another day pass the same
  `--output-dir` (or `output_dir`). Without `--resume`, a re-run regenerates every row.
- **`batch:N` or a local file.** A media id or `reference_entity` in a row is refused
  (exit 11); for those use `gflow image i2i --ref` or `--reference-entity`.
- **A parent Flow returned without a caption** cannot be found in the composer's `@`
  picker. Its child references it over direct HTTP with the stand-in caption
  `image` ([#1906](https://github.com/ffroliva/gflow-cli/issues/1906)): with `nano2` at one of the
  five classic measured aspects (`9:16`, `16:9`, `1:1`, `4:3`, `3:4`; count 1–4), or with
  `nano2-lite` or `nano3` at `9:16`, count 1 ([#2111](https://github.com/ffroliva/gflow-cli/issues/2111)).
  With an uncaptioned parent, a `nano3` child at another aspect or a request for a
  dropdown ratio such as `4:5` fails before submission (exit 36). An uncaptioned
  reference needs direct HTTP. If that route cannot start, for example because
  of a proxy, the row stops with exit 11 and names the cause.
- **Measured on flow.google.com** (2026-10-01). An account served labs takes a different
  driver, which references the image by its media id; that arm has not been observed.

### Referencing a local file

A row's `ref` can also be a local image: `"ref": "refs/product.png"`.

- **Resolved against the config file's folder** (an absolute path also works), so a config
  and its images move together. The file must exist and be a real image (PNG, JPEG, WebP or
  GIF, up to 20 MB) before the browser starts; anything else is refused (exit 11).
- **Uploaded once per run.** The first row that names a file uploads it into the run's
  project; every row that names the same file references that upload in place. The
  project holds one copy.
- **A failed upload** fails that row with the reason; a later row naming the same file
  tries the upload again.
- **Not resumable.** A re-run uploads the file again, into its new project (or, with
  `--project`, into that same project).
- **Measured on flow.google.com** (2026-10-01). When Flow serves the project from labs,
  the file goes through the REST upload instead; that path has not been observed live.
  `GFLOW_CLI_FLOW_HOST=labs.google` on a project Flow serves from flow.google.com is
  refused (exit 36), not rerouted.

### Example

```bash
GFLOW_EXAMPLE_PROFILE=<your-profile> python examples/batch_from_config.py
```

The bundled `examples/sample_config.json` produces three images at three aspect ratios in `gflow-output/example-batch/`. Copy and edit for your own scenes.

## `gflow movie`

Sequential TOML-described multi-scene AI movie generation. New in v0.14.0.

### `gflow movie template`

Writes a starter `movie.toml` template.

```text
gflow movie template [OUTPUT] [--force]
```

* `OUTPUT`: The destination path for the template file (defaults to `./movie.toml`).
* `--force`: Overwrite the destination file if it already exists.

### `gflow movie run`

Generates individual video clips sequentially from a single TOML manifest file, maintaining crash-recoverable state in a local state JSON file.

```text
gflow movie run MANIFEST [--out-dir DIR] [--profile NAME] [--continue-on-error|--fail-fast] [--dry-run] [--stitch] [--max-credits N | --no-max-credits]
```

Refer to the complete [Movie Manifests Guide](MOVIE.md) for detailed syntax, character entity creation, and style consistency features.

### Parameters

* `MANIFEST`: Path to your `movie.toml` manifest file (required positional argument).
* `--out-dir DIR`: Output directory for generated video clips and the handoff file. Without it, the manifest's `output_dir` applies when set (the generated template sets `./out/my-movie`); otherwise the default is `<output root>/videos/<YYYY-MM-DD>/`, where the output root is `GFLOW_CLI_OUTPUT_DIR` (default: `gflow-cli` in your platform's Downloads folder, typically `~/Downloads/gflow-cli`).
* `--profile NAME`: Specify Google Flow profile to use.
* `--continue-on-error`: Skip failed scenes and continue generating subsequent scenes (default).
* `--fail-fast`: Terminate immediately on the first failed scene generation.
* `--dry-run`: Parse the manifest, estimate credits, and print the generation plan without calling Google Flow.
* `--stitch`: Run a post-generation preview stitch using ffmpeg to concatenate clips into a single video file.
* `--max-credits N`: Refuse before submit if Flow's quote exceeds this per-command cap (default: `GFLOW_CLI_MAX_CREDITS`).
* `--no-max-credits`: Ignore `GFLOW_CLI_MAX_CREDITS` for this command.

Re-running a manifest skips completed scenes, and downloads by media id any scene Flow
billed whose clip is not on disk, without a new generation. The command exits 0 when every
scene's clip is on disk, 80 when only some are, and with the first scene's error when none
is ([MOVIE.md](MOVIE.md), [#1717](https://github.com/ffroliva/gflow-cli/issues/1717)).
A run stopped by `--fail-fast` or by the credit cap exits with that error's code, as before.
The MCP twin is `gflow_movie_run`, which requires a credit cap and confines every path the call names, and every clip it writes, to the output directory ([MCP](MCP.md), [#1459](https://github.com/ffroliva/gflow-cli/issues/1459)).

### Manifest structure (movie.toml)

```toml
title = "My Cinematic Film"
project = "Cinematics"

[style]
look = "3d animation"
mood = "mysterious"
negative = "text, watermark"
prefix = "Cinematic film still, high detail."
suffix = "Shot on IMAX 70mm, unreal engine 5 render."

[style.variants.warm]
suffix = "Golden hour light, warm color grading."

[[characters]]
name = "Stickman"
identity = "text"
voice = "alnilam"

[[scenes]]
id = "scene_01"
action = "A mysterious stickman walks slowly through a dark forest."
framing = "wide"
duration = 4
characters = ["Stickman"]

[[scenes]]
id = "scene_02"
action = "Close up of the stickman looking back in shock."
framing = "close-up"
duration = 4
characters = ["Stickman"]
style_variant = "warm"
```

### Outputs

1. **Clip Files:** Individual video files saved under `<out_dir>/scene_<id>.mp4` (or other formats).
2. **State File:** A `<stem>-state.json` file recording completed operations, seeds, and metadata, allowing a run to resume without wasting credits.
3. **Handoff Manifest:** A `<stem>-handoff.json` file that projects the run's metadata and clip paths, designed for downstream assemblers.

## Recipes

### Burn through a directory of inputs

```bash
mkdir -p out
for img in ./inputs/*.png; do
  name=$(basename "$img" .png)
  gflow video i2v "$img" "Cinematic push-in" --out-dir out
done
```
PowerShell:

```powershell
New-Item -ItemType Directory -Force -Path out | Out-Null
Get-ChildItem ./inputs/*.png | ForEach-Object {
    gflow video i2v $_.FullName "Cinematic push-in" --out-dir out
}
```
### Fan out an image prompt 4-way

```bash
gflow image t2i "variations of a minimalist fox logo" -n 4 --aspect 1:1 --out ./logos/
```

### Run two profiles concurrently

```bash
# Terminal 1
gflow image batch ./batch-a.tsv --profile work

# Terminal 2 (different profile = different Chromium context = OK)
gflow image batch ./batch-b.tsv --profile personal
```

(Same profile concurrently → the second invocation fails fast with `ProfileLockedError`, exit code 11, before any Chrome process starts. Use different profiles or wait — or set `GFLOW_CLI_LEASE_WAIT_SECONDS=N` (v0.56.0, [CONFIGURATION](CONFIGURATION.md#gflow_cli_lease_wait_seconds)) to have the second invocation poll the lease and take over as soon as the holder finishes.)

### JSON logs for piping into Loki/Datadog

```bash
GFLOW_CLI_LOG_FORMAT=json gflow image t2i "..." 2>&1 | jq .
```

> Piping stderr into `jq`? Set `GFLOW_CLI_UPDATE_CHECK=0` too — the update
> notice (v0.56.0; a banner on a terminal, one plain-text stderr line when piped)
> would break the parse the day a newer version publishes.

## Exit codes

Phase 4 (v0.4.0a1+) maps every `GFlowError` subclass to a stable exit code so
shell scripts can branch on the failure mode without parsing stderr. With `--json`, the
envelope also says whether Flow may have billed and what to do next; see
[ERRORS.md](ERRORS.md).

The table below is the default (legacy) set. `GFLOW_CLI_EXIT_CODES=2` opts in to the stable core:
`4→40`, `5→41`, `6→42`, `7→43`, `8→3`, `9→44`, everything else unchanged, and `--json` errors carry
`exit_code_legacy` beside `exit_code`. It becomes the default in a later release; see
[ERRORS.md](ERRORS.md).

| Code | Error class           | Meaning                                          | Remediation                                                |
|------|-----------------------|--------------------------------------------------|------------------------------------------------------------|
| `0`  | —                     | Success                                          | —                                                          |
| `1`  | unhandled / unmapped  | Anything not derived from `GFlowError`, a typed error with no code of its own (e.g. `VideoAssemblyError` for local media processing, or a reCAPTCHA mint failure, `type` `…/errors/recaptcha-mint`, [#915](https://github.com/ffroliva/gflow-cli/issues/915) — branch on the `--json` `type`) — **or a deliberate CLI verdict**: `gflow auth status` exits 1 for a dead/unverifiable session | Re-run with `--verbose`; for `auth status` follow the printed hint; file a bug if it persists |
| `2`  | usage error (Click)   | Bad usage / missing arg / profile missing        | Standard CLI usage error                                   |
| `3`  | `AuthExpiredError`    | Session cookies rejected by Flow (401/403), or Flow served one of its OAuth/sign-in routes instead of the page gflow asked for ([#756](https://github.com/ffroliva/gflow-cli/issues/756)) | `gflow auth login --profile <name>` — **but read the error's own `remediation_hint` first.** `AisandboxAuthError` shares this code. (Before v0.87.1, when `gflow credits` failed on an account migrated to `flow.google.com`, re-logging in could not help and could roll the profile's browser-strategy marker back ([#795](https://github.com/ffroliva/gflow-cli/issues/795), [#791](https://github.com/ffroliva/gflow-cli/issues/791)).) Since v0.87.1 a credits exit 3 means a sign-in landing, fixable with `gflow credits --refresh` |
| `4`  | `RateLimitError`      | Quota / rate limit hit, exhausted retries        | Wait + reduce `GFLOW_CLI_CONCURRENCY`                      |
| `5`  | `ContentPolicyError`  | Flow rejected the prompt (200 + empty `media[]`) | Soften prompt wording                                      |
| `6`  | `NetworkError`        | Network failure persisted across 3 attempts. A failed download of media Flow already made (`MediaDownloadError`) is `retryable: false` ([#941](https://github.com/ffroliva/gflow-cli/issues/941)): use `gflow data download` instead of re-running — including a signed-media download whose connection dropped on every attempt ([#895](https://github.com/ffroliva/gflow-cli/issues/895)), or whose signed URL answered an HTTP error such as an expired link (exit 7 until #941 part 2) | Check connectivity — **but read the error's own `remediation_hint` first.** When a *generation* download fails this way the clip was already produced and billed: the hint names it, and `gflow data download <media_id>` recovers it for free. An image is saved from the Flow project. Re-generating pays twice |
| `7`  | `WireFormatError`     | Unexpected response shape — Flow API changed. **Also a refused video submit** (flow.google.com, [#1178](https://github.com/ffroliva/gflow-cli/issues/1178)): the submit was not the run asked for (a dropped frame, another asset) and gflow aborted it before it was sent — the hint then says *billed nothing*; without that hint it was already sent and may be billed, so check the project before re-running. **Also `RpcResponseUnavailableError`** (flow.google.com): Chrome lost the reply body of a project create, rename or upload ([#1009](https://github.com/ffroliva/gflow-cli/issues/1009)), or a project create or rename got no reply within 120 s ([#1037](https://github.com/ffroliva/gflow-cli/issues/1037)), and gflow could not confirm the outcome by reading the project back | File a bug (do NOT include captured tokens or signed URLs). **For `RpcResponseUnavailableError` the write may have saved:** open the project and check its title or the uploaded file before re-running, or you may get a duplicate (see [KNOWN_ISSUES](KNOWN_ISSUES.md)) |
| `8`  | `AuthMissingError`    | Required auth credential is absent from profile   | `gflow auth login --profile <name>`                        |
| `9`  | `TransportTimeoutError` | Browser/API operation exceeded its timeout (incl. an i2v frame UUID not found in the media picker, #287; or a wedged submission stage — the error names the stage and your Playwright version) | Retry; raise the relevant timeout. **If the detail says `clicking submit`, `not terminal`, `unreadable` or `was lost`, or `--json` shows `retryable: false`, the submit already went out ([#1010](https://github.com/ffroliva/gflow-cli/issues/1010)): check the project in Flow before re-running, because a re-run bills again.** A lost **image** reply is recovered from the project grid since v0.89.1 ([#1075](https://github.com/ffroliva/gflow-cli/issues/1075)), so exit 9 there means the grid did not show exactly the requested images. A lost **video** reply is followed to the clip when the run uploaded a file (`--ref`, `--initial-frame`, `--end-frame`; [#1112](https://github.com/ffroliva/gflow-cli/issues/1112)), so exit 9 with `unreadable` there means no clip, or more than one, carried the upload. A one-clip t2v run is followed by its exact prompt and model ([#1141](https://github.com/ffroliva/gflow-cli/issues/1141)), so `was lost` there means the project listing could not name exactly one clip; t2v with `--count` above 1 and character-only r2v still exit 9. A video edit is followed too, a local-file edit by its `--ref` uploads (by the video it uploaded when there are none) and an existing clip's edit by the version edited and its prompt ([#2041](https://github.com/ffroliva/gflow-cli/issues/2041)). On the agent-centric layout a single-result run also ends early, with exit 9, when the composer card shows an error row ([#2168](https://github.com/ffroliva/gflow-cli/issues/2168)). For a frame-UUID miss verify the UUID belongs to the `--project` passed; for a `stage_stalled` abort check your Playwright is in range (see [KNOWN_ISSUES](KNOWN_ISSUES.md)) |
| `10` | `WafRejectionError`   | Flow security layer rejected the request          | A `PUBLIC_ERROR_UNUSUAL_ACTIVITY` refusal is not caused by the prompt. Follow the error's `next_action`: `reconcile` (a 4K upscale, or a refusal after Flow accepted the request) means check the Flow project and credit balance before running again; `wait` means wait out the cooldown first. A second such refusal on a direct submit is final (`next_action: wait`): wait out the cooldown in [ACCOUNT_SAFETY.md](ACCOUNT_SAFETY.md). On the agent-centric composer a single-result run reads the refusal from the channel's stream and reports it the same way when the reason is read (otherwise the run can still end as exit 9), with `next_action: reconcile` ([#2226](https://github.com/ffroliva/gflow-cli/issues/2226)); a refusal from real Flow on that stream is not yet measured |
| `11` | `ConfigurationError`  | Local configuration or browser mode is invalid, including a malformed row in a `gflow run` config, an `image batch` manifest, a `movie` manifest or a `video chain` manifest (#935: `image batch` reported these as exit 2 before); a `--project` id Flow answers with its `/404?reason=project` page, meaning not found or not accessible to this account ([#974](https://github.com/ffroliva/gflow-cli/issues/974), [#1053](https://github.com/ffroliva/gflow-cli/issues/1053)); an output folder gflow cannot write to (`--out`, `GFLOW_CLI_OUTPUT_DIR`, `GFLOW_CLI_STORAGE_URI`), after a generation that succeeded: the asset is still in the Flow project ([#1091](https://github.com/ffroliva/gflow-cli/issues/1091); a generated video clip keeps exit 6); a cloud `GFLOW_CLI_STORAGE_URI` combined with `video t2v`/`i2v`/`r2v --out-file`, `video chain` or `movie run --stitch`, refused before billing ([#1008](https://github.com/ffroliva/gflow-cli/issues/1008)) — on the migrated `flow.google.com` host also a request the host cannot take as given (no `--project`, a model its menu does not offer, a `--duration` its settings pane renders no control for); includes `ProfileLockedError` (same-profile lease contention: another `gflow`/daemon/MCP call already owns this profile; also a Chrome window you opened yourself holding the profile, [#984](https://github.com/ffroliva/gflow-cli/issues/984) — close it or use another `--profile`), `ProfileAccessError` (Windows Chrome cannot write the profile directory; raised at the generation client's launch), `BrowserSandboxUnavailableError` (Chromium cannot start its sandbox during sign-in, `gflow auth renew`, the session check, or Flow commands), and `ProfileEngineDowngradeError` (the profile was last written by a newer Chromium major than the bundled engine about to open it — see [AUTHENTICATION § Chromium downgrade guard](AUTHENTICATION.md#chromium-downgrade-guard)) | Fix the option/env var shown in the error; for lease contention wait, use a different `--profile`, or set `GFLOW_CLI_LEASE_WAIT_SECONDS=N` to wait bounded; for profile access denial grant write access to the complete profile directory or use a writable profile; upgrade gflow-cli/Playwright or re-run `gflow auth login` for a downgrade refusal; for `BrowserSandboxUnavailableError`, follow its AppArmor remediation |
| `12` | `AuthLoginTimeoutError` | Browser sign-in was not completed in time       | Re-run login or raise `GFLOW_CLI_AUTH_LOGIN_TIMEOUT`       |
| `13` | `SecurityError`       | Unsafe local profile or secret handling blocked   | Follow the error's safety guidance                         |
| `14` | `AuthBrowserRejectedError` | Sign-in rejected the browser for `navigator.webdriver` | Raised only from the internal browser, which `auth login` uses when Google Chrome is not installed or with `--browser internal`, so a plain re-run repeats it: install Chrome, then `gflow auth login --browser chrome` with the same `--profile` |
| `15` | `BrowserSessionClosedError`, `RelaunchFailed` | The automation browser window was closed mid-operation; or (`RelaunchFailed`, `charged: "no"`) the browser could not be restarted for the refusal retry or a UI fallback | Re-run; keep the browser window open until the command finishes. Exit 15 is shared: read `type` / `charged` to tell the two apart |
| `16` | `DataStoreError`      | Local database cannot be opened, a migration failed, or the DB schema is newer than the installed gflow-cli | See below                                  |
| `17` | `ModelModeIncompatibilityError` | The chosen video model can't do the requested mode — today that is an Omni model for `chain` (issues #125, #626) | Use a Veo 3.1 model (`veo-lite` / `veo-lite-lp`) for `chain`. Single-clip `i2v` with `omni-1.2-flash`, `--end-frame` included, is accepted |
| `18` | `VideoModelSelectionError` | gflow could not select the requested video model in Flow's editor (model-picker option not found) | Nothing was submitted. Pass the `--model` value of a model in the detail's "Flow offered" list (`gflow models list`); an empty list means the menu did not open, so run the command again; if the picker itself was missing or the model is listed, Flow's model-picker UI changed (report referencing #125) |
| `19` | `SceneConcatError`    | Server-side scene render/concat failed (`gflow scene --out-file`) | Retry; the recorded compose survives, so re-render is safe |
| `20` | `FrameExtractionError` | Could not extract the last frame for a video chain link, or a `video chain --resume-from` whose last completed clip is no longer at its recorded path (refused before anything is billed, [#1300](https://github.com/ffroliva/gflow-cli/issues/1300)) | Check the source video downloaded intact; retry the link. For a resume, put the clip back at the path named, or start a new chain |
| `21` | `ChainPartialError`   | A video chain stopped mid-way; earlier links completed | Resume from the last completed link shown in the error     |
| `22` | `UpscaleUnavailableError`, `ServerCancelUnavailableError` | 4K image upscale is gated to Flow **Ultra** accounts, or an image scale is not listed in its download menu (#1338); or requested video export quality is disabled, or not listed in the clip's download menu (#1338); or `gflow cancel` hit a job a gflow worker already submitted (#1198) | For images, use `--scale 2k` or upgrade the Flow plan; for videos, check available options in Flow |
| `23` | `UiSelectorDriftError` | A Flow editor control could not be located — Google changed the frontend (issues #183, #493) — **or** a blocking announcement overlay survived dismissal, so no control below it can be clicked (probe `overlay_close_button`, #593). On the migrated host a missing submit control is checked against the wallet first and reported as **37** when Flow swapped in its insufficient-credits warning, so a short balance no longer arrives here | If the detail says the model picker is **hidden**, nothing was submitted: close the agent panel and switch **Agent** off in a browser, then re-run ([#788](https://github.com/ffroliva/gflow-cli/issues/788)). Otherwise update gflow-cli; file a bug with the probe name + the diagnostics JSON / debug screenshot referenced in the error message, plus the incident bundle's `report.md` when one was written. For `overlay_close_button`: open the project once in Chrome and dismiss the announcement — the dismissal persists on your account |
| `24` | `BrowserEngineUnavailableError` | `GFLOW_CLI_BROWSER_ENGINE=patchright` but the engine is not installed | `pip install 'gflow-cli[patchright]'`, or unset `GFLOW_CLI_BROWSER_ENGINE` |
| `25` | `FlowAgentUiError`    | The profile is on Flow's Agentic UI cohort and the classic media panel is unrecoverable for this operation — **or**, on `flow.google.com`'s agent-only composer ([#799](https://github.com/ffroliva/gflow-cli/issues/799)), the agent did something other than what was asked: a second credit confirmation, more results than requested, or an image turn that made nothing (a video turn that makes nothing ends in exit 9, `TransportTimeoutError`, instead) | On labs this is rare since v0.38.0 (#332): the mode controller reliably recovers agentic→classic, so first retry with `--ui-mode classic`. On the agent-only composer it is `retryable: false` — read `detail` (it may include the agent's last reply), rephrase the prompt, and check the project before re-running a video. See KNOWN_ISSUES |
| `26` | `MediaAttributionError` | Generated media could not be reliably attributed to this request (issue #281), or `gflow reconcile` could not settle the job (#1199) | Re-run; a dedicated project with fewer pre-existing assets avoids the ambiguity. For `gflow reconcile`, follow `next_action`: do not generate again before checking the project |
| `27` | `MediaUploadRejectedError` | An upload of a local file failed: Flow refused the file (`uploadImage` 4xx, issue #287), or on flow.google.com the reply was lost, carried no id gflow can bind, or nothing left the page (#1914) | Follow `next_action`: `fix_input` — re-encode the image (`ffmpeg -q:v 2 -map_metadata -1`) or reference the asset by its media UUID; `reconcile` — look in the project for the `upload="<name>"` the message gives (a copy there is not in the local catalog, so re-running is the simple path); `fix_input` with a dialog named as already open — close it by hand; `retry` — re-run; `retry_after` — wait out Flow's upload quota or rate limit; `none` — a dialog other than Flow's consent element held the upload: read it in Flow and act on it |
| `46` | `UploadConsentRequiredError` | The upload met Flow's one-time upload-rights confirmation (#1496) | Ask the account owner: for video, `gflow auth accept-upload-terms --profile NAME` in a terminal; for an image, accept it once in Flow |
| `47` | `ModelQuotaReachedError` | Flow refused a generation because its model quota pool is used up (#1999) | Follow the error's `charged` and `next_action`: after a later chain link or an accepted submit, check the completed work first. Otherwise wait for the relevant reset. Nano Banana 2.1 and 2 Lite share one pool; Nano Banana 3 has separate 1K and 2K pools. This can also affect video submits, `image layers`, `image svg`, and character creation |
| `28` | `UiModeUnavailableError` | The required UI was unavailable before submission. The labs video UI needs the classic editor. Image instructions need the agentic editor on labs.google. | Check the [mode setting](CONFIGURATION.md#gflow_cli_ui_mode) and the reported reason before retrying. |
| `29` | `MentionIndexUnavailableError` | An `@mention` was present but the catalog source needed to resolve it (character entities or media assets) failed to load — distinct from an empty index, which is not an error. Also raised on a page served labs for an image character known only by name (#723), since that picker attaches by entity id | Check network connectivity (character source) or `GFLOW_CLI_DB_PATH` / filesystem permissions (media source), then retry. For the by-name character on labs, pass `--reference-entity <id>` |
| `30` | `QueueSchemaError`    | A `gflow serve`/MCP worker-queue task payload has an unrecognized `schema_version` or fails validation against the typed request DTOs | Usually means gflow-cli was downgraded after a newer version enqueued the task, or the payload was hand-edited; re-enqueue with a compatible version |
| `31` | `FlowAppError`        | Flow did not serve the page gflow asked for. Two shapes: its error-boundary page rendered instead of the editor (a transient client-side crash), or it redirected to `flow.google.com/about` instead of the project ([#756](https://github.com/ffroliva/gflow-cli/issues/756)) | Crash: retry shortly; if it persists, Flow itself is degraded. `/about`: run `gflow auth login --profile <name>` and finish Google's "Confirm it's you" if it asks; then open the project in a browser on that host and confirm this account can reach it. A retry is **measured** not to help — 5/5 consecutive attempts during a live occurrence landed on `/about` again ([2026-09-11](https://github.com/ffroliva/gflow-cli/blob/develop/docs/superpowers/spikes/2026-09-11-about-redirect-is-stable-for-an-account.md); the [2026-09-10 run](https://github.com/ffroliva/gflow-cli/blob/develop/docs/superpowers/spikes/2026-09-10-about-redirect-stability.md) got 0/5 only because the redirect had stopped reproducing) — so gflow does not flag it retryable. One cause is measured since: Google wanted the account to "Confirm it's you" while its cookies were healthy ([2026-09-23](https://github.com/ffroliva/gflow-cli/blob/develop/docs/superpowers/spikes/2026-09-23-about-cta-leads-to-google-reauth.md)); `gflow auth login` waits on that check ([#902](https://github.com/ffroliva/gflow-cli/issues/902)) |
| `32` | `ReferenceNotFoundError` | A referenced media NAME is not in this project's picker. Flow indexes a short auto-caption, not the generation prompt, so a prompt used as a reference name never matches. On flow.google.com this includes an unmatched `@Name` when the catalog is available. For an image character (#723) it is also raised when no picker option is titled exactly the name, several are, or the match is media; after up to ~90 s of reloads, for a catalogued same-`--project` UUID ref (`image i2i --ref`, #995, or `video i2v` Start/End frame, #1542) whose image is no longer in the project grid (deleted in Flow); and when an `@` reference attaches out of order, landing before a chip already in the prompt (#997); and when a local `--ref` upload does not become the `@` picker's active row within 8 s, or the new chip is not that upload (`video extend`, `video r2v`, and the `image i2i` fallback, [#1581](https://github.com/ffroliva/gflow-cli/issues/1581)), before anything is submitted | Reference the asset by its media UUID (if Flow deleted it, regenerate it or pass its local file), pass a local file with `--ref`, or check what exists with `gflow data list images`. For a character the picker never offers (#1333), check the name with `gflow character list --project <id>`; when several options or a media asset share the name, rename the colliding asset in Flow, or give the character a unique one-word name. Out of order: re-run; if it repeats, report it with the reference count and window size |
| `33` | — (`gflow doctor` verdict) | Doctor found warn/fail findings — a successful diagnosis, not an error class | Review the report; see [`gflow doctor`](#gflow-doctor) |
| `34` | `SyncPartialError`    | `gflow data sync` failed on some projects but succeeded on others — completed writes stay committed | Retryable: re-run the same command; it resumes with what is still nameless (see [`gflow data sync`](#gflow-data-sync)) |
| `35` | `ExtendUnavailableError` | No Veo extend model is orderable for this account and aspect — the extend family is tier-gated and there is no square variant — or, on flow.google.com, Flow shows the Extend menu item disabled for the account (beside a plan-upgrade link; a plan upgrade or a top-up may clear it, #1334). **Never auto-retry**: neither clears on its own. |
| `36` | `FlowHostMigratedError` | Flow served the project from `flow.google.com` and the request could not be represented by the migrated composer, or `GFLOW_CLI_FLOW_HOST=labs.google` disabled it. Supported today: `video t2v`; `video i2v` from local start/end frames or catalogued image UUIDs in the same `--project` (#1542); local-file `video r2v`; `image t2i`; local-file `image i2i`; `gflow run --config` rows referencing an earlier row (`batch:N`) or a local file; `image i2i --ref <uuid>` of an image the catalog records in the same `--project` (#995); `image upscale`; `image layers`; `image svg`; `video upscale` (served here only); and single-segment `video extend`. Images and `video r2v` may tag a character by name (`@Name` on images, or `--reference-entity` with `--reference-entity-name`, #723); a character on `video t2v`/`i2v` (#716), cross-project UUID frames, cross-project/un-captioned image references outside the [direct HTTP shapes](https://github.com/ffroliva/gflow-cli/blob/develop/docs/DIRECT_TRANSPORT.md), r2v UUID references, an entity id without a name, instructions and `image batch` remain unsupported. On an agent-only composer ([#799](https://github.com/ffroliva/gflow-cli/issues/799)), generation is limited to `image t2i` and `video t2v` (one 9:16 or 16:9 clip), and a request it cannot take first gets up to three free page reloads (`migrated.agent_only_reload`, #1142). Not selector drift (23) | **Not retryable** after gflow's own reloads. Use one of the supported forms, or the REST surface (`gflow project list`, `gflow data …`); follow #639 for the remaining matrix |
| `37` | `InsufficientCreditsError` | The account's balance is short **for the model it asked for**, so Flow **replaced** the submit control with its `Insufficient credits warning` instead of disabling it. Short, not necessarily empty: measured 2026-09-07, an account holding **50** credits requesting `--model veo-quality` (**100**) rendered the warning. Recognised by the warning's class, so it does not depend on the UI language ([#745](https://github.com/ffroliva/gflow-cli/issues/745)). Explicitly **not** selector drift (23): reporting it as drift told users to file a frontend bug over a credit shortfall. For a video planned for the direct route, when the direct balance read is on (`GFLOW_CLI_WIRE_READS`), a zero balance is refused with this code **before anything is sent**, with a hint that names the empty balance ([#1632](https://github.com/ffroliva/gflow-cli/issues/1632)) | Check the balance with `gflow credits user`, then pick a cheaper `--model` (`veo-lite` costs 10), top up, or wait for the allowance to reset. Nothing was submitted, so no credit was spent. `gflow image` draws on a separate daily quota and may still work |
| `38` | `FlowAccountChooserError` | The post-migration hop landed on Google's account chooser and the profile's recorded account (`.gflow_account`) could not be selected automatically (row absent, click-through did not return to the editor, or `--account` mismatch, which also marks the profile so later runs refuse it until a login signs in as the required account) | **Not retryable**: run `gflow auth login --profile <name> --account <email>`, naming the account the profile is meant to hold, and complete the chooser manually while signed in as that account (re-run it if the chooser offers a different session) |
| `39` | `FlowAccessUnavailableError` | Flow loaded and routed to its own "you don't have access" screen (`<flow-pinhole-unavailable-screen>`): this Google account cannot open Flow (age, country, or a plan some features need). Detected by component, not by URL — the hop is client-side (`flow.google.com/` answers 200) and the path varies (`/unavailable`, `/u/8/unavailable`). Explicitly **not** auth expiry (3/8) and **not** selector drift (23): nothing expired and nothing drifted | **Not retryable, and signing in again cannot change it.** Flow needs an age-verified account (18 or older) in a supported country; a Google AI or qualifying Workspace plan is needed only for some features — check which applies at [Google's eligibility page](https://support.google.com/flow/answer/16353333) and open https://flow.google.com in a browser on this account to confirm |
| `45` | `CreditCapExceededError` | Flow's quote is missing or exceeds `--max-credits`; includes `quoted` and `max_credits` | Choose a cheaper setting or raise the cap; when no quote is exposed, run without a cap. If submission may have occurred, reconcile before retrying. |
| `80` | — (partial result)    | `image t2i`/`i2i` saved some of the requested images (#1477), `video edit --count` saved some of the clips (#1948), or `movie run` delivered some scenes' clips and not others (#1717) | Download `missing_media_ids`, or re-run the movie to fetch its billed scenes; see [ERRORS.md](ERRORS.md#partial-image-results) |
| `130`| SIGINT                | User-interrupted (Ctrl-C)                        | —                                                          |

**Exit code 16 — data store / migration error.** Fires when:

- The database file cannot be opened (filesystem permission or path issues).
- A write could not take the database lock within 5 s (`database is locked` — another
  gflow process was writing). After a **successful** `gflow image` or `gflow video`
  generation this is only a warning (`data.persistence_failed_after_success`, naming the
  media id): the file is saved and the run succeeds, it is just not recorded in the
  catalog (#900). `gflow movie` logs its own `movie.persistence_failed_*` warning; a task
  on the MCP worker queue records it as the task's error.
- A migration fails or the migration checksum drifts from what the installed version expects.
- The database has a **newer schema** than the installed gflow-cli (i.e. you downgraded after a migration already ran).

Recovery for the "newer schema" case: upgrade gflow-cli to a version that understands the schema (`gflow update`), OR point `GFLOW_CLI_DB_PATH` to a different database location (a fresh path creates a new empty database automatically).

All errors emit a structured `error_raised` event (or `error_unhandled` for
exit code 1) with stable fields — `error_class`, `problem` (RFC 9457 Problem
Details), `cli_command`, `correlation_id`. Pipe stderr to a file and grep
for telemetry forensics:

```bash
GFLOW_CLI_LOG_FORMAT=json gflow video t2v "..." 2> events.jsonl
jq 'select(.event == "error_raised") | .error_class' events.jsonl
```

Branch in shell scripts — capture the exit code **before** the `if`/`case` consumes it:

```bash
gflow video i2v ./initial.png "test" --out-dir out
rc=$?
if [ "$rc" -ne 0 ]; then

  case "$rc" in
    2)   echo "Bad CLI usage (missing arg, bad flag)"; exit 1 ;;
    3)   echo "Auth rejected — read the error's remediation; it is NOT always a re-login"; exit 1 ;;
    4|6) echo "Transient infra issue (rate limit / network) — try again later"; exit 1 ;;
    5)   echo "Content policy rejected the prompt — rewrite and retry"; exit 1 ;;
    7)   echo "Flow API shape changed — upgrade gflow-cli or file a bug"; exit 1 ;;
    8)   echo "Auth profile is missing a required credential — run: gflow auth login"; exit 1 ;;
    9|12) echo "Operation timed out — if it was after submit, check the project in Flow before re-running"; exit 1 ;;
    10)  echo "Flow refused the request — follow next_action in the error (wait, or reconcile a possible charge)"; exit 1 ;;
    11)  echo "Configuration error — fix the option or env var shown above"; exit 1 ;;
    13)  echo "Security guard blocked unsafe local state — follow the error guidance"; exit 1 ;;
    14)  echo "Sign-in rejected the browser (navigator.webdriver) — install Chrome, then: gflow auth login --browser chrome --profile <same>"; exit 1 ;;
    16)  echo "Database error — check permissions or upgrade gflow-cli"; exit 1 ;;
    130) echo "Cancelled with Ctrl-C"; exit 130 ;;
    *)   echo "Unknown failure (exit $rc)"; exit 1 ;;
  esac
fi
```

> **Why `rc=$?` first?** Inside `if ! cmd; then ...`, `$?` reflects the negation pipeline (always `0` when the `then` branch fires), not the failing command. Capturing into `rc` immediately after the call is the portable pattern across bash/zsh/dash. PowerShell uses `$LASTEXITCODE` for the same purpose.

## Programmatic use

The CLI is a thin shell over `gflow_cli.api.client.FlowApiClient`. All public methods used by the commands above are also available directly.

### Importing errors

Two module paths resolve to the same error classes. Use whichever feels natural for your codebase:

```python
from gflow_cli.errors import GFlowError, AuthExpiredError   # canonical
from gflow_cli.exceptions import GFlowError, AuthExpiredError  # standard alias
```

Both are identical objects — `gflow_cli.exceptions` is a re-export of `gflow_cli.errors`. The alias exists because many developers and tools expect the conventional `exceptions` name.

### Single-shot generation

```python
import asyncio
from pathlib import Path
from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.image import GenerateImageRequest, Model, Aspect
from gflow_cli.api.submit_policy import BrowserVisibility
from gflow_cli.config import get_settings

async def main() -> None:
    settings = get_settings()
    profile_dir = settings.profile_subdir("default")
    # A measured shape (here nano2 text-to-image) needs only a headless browser to mint
    # the reCAPTCHA token; omit `visibility` for a shape that drives Flow's UI (headed).
    async with FlowApiClient(
        profile_dir=profile_dir, visibility=BrowserVisibility.HEADLESS
    ) as client:
        req = GenerateImageRequest(prompt="a peaceful lake at dawn", model=Model.NARWHAL)
        # project_id is optional — omit it and a new project is created automatically.
        image = await client.generate_image(req=req)
        saved = await client.download_image(image, Path("lake.png"))
        print(saved)

asyncio.run(main())
```

Omitted, `visibility` follows `GFLOW_CLI_BROWSER_VISIBILITY` for a Flow UI shape (headed under `auto`). The per-command list is [BROWSER_MODES](BROWSER_MODES.md).

`project_id` defaults to `None`. When omitted, `generate_image()` (and `generate_images_batch()`) call `create_project()` internally. Pass an explicit `project_id` when you want multiple generations to land in the same Flow project.

`download_image()` returns the final write location. That is a local
`pathlib.Path` by default, or a cloud-backed path when
`GFLOW_CLI_STORAGE_URI` is set; see [EXTERNAL_STORAGE.md](EXTERNAL_STORAGE.md).

### Archive / cleanup

```python
async with FlowApiClient(profile_dir=profile_dir) as client:
    project = await client.create_project(title="archive demo")
    asset = await client.upload_image(project.project_id, Path("hero.png"))
    # Each uploaded asset and each generated media item has its own workflow_id.
    await client.archive_workflow(
        workflow_id=asset.workflow_id,
        project_id=project.project_id,
    )
```

`FlowApiClient.archive_workflow(workflow_id, project_id)` issues `PATCH /v1/flowWorkflows/{id}` to soft-delete a workflow. Useful in batch scripts that spin up a project per call and want to clean up afterwards. `workflow_id` comes from any `AssetInfo` (`upload_image` return) or `VideoOperation` / `VideoStatus` / `ImageResult` (generation returns) — `ProjectInfo` itself only carries `project_id` and `title`.

### Health check (long-lived workers)

For worker processes that hold a `FlowApiClient` open across many requests, call `health_check()` before dispatching to detect a dead browser context without catching exceptions yourself:

```python
async with FlowApiClient(profile_dir=profile_dir) as client:
    while True:
        job = await queue.get()
        if not await client.health_check():
            # browser context is dead — re-enter or restart the worker
            break
        image = await client.generate_image(req=job.req)
        await handle_result(image)
```

`health_check()` returns `True` if the underlying Playwright page is alive and the current URL is on a Google domain. It returns `False` (never raises) on `TargetClosedError` or any other exception.

### `gflow request-key`

Print the canonical form of a generation command, and a SHA-256 key over it, without running
it. Two command lines that ask for the same generation in different spellings get the same
key, so a script that retries on another profile can tell whether it is about to ask for the
same thing twice. It opens no browser, uses no profile and does not contact Flow; it reads the
local media files the command names. (gflow's own update check and usage report still run, as they do
for most commands.)

```bash
gflow request-key -- video i2v hero.png "slow pan left"          # table, then the key
gflow request-key --json -- image generate "a lake" --ref hero.png
gflow request-key -o id -- video t2v "a lake at dawn"            # only the key
```

Put the command after `--`, without the leading `gflow`. `--env-file` goes before `request-key`, so that
its settings are the ones read; inside the command it exits 2. These three print one key:

```bash
gflow request-key -o id -- video i2v a.png "pan" --end-image b.png
gflow request-key -o id -- video i2v --initial-frame a.png --end-frame b.png --model veo-lite "pan"
gflow request-key -o id -- video generate --initial-frame a.png --end-frame b.png "pan"
```

```json
{
  "schema": 1,
  "path": "video i2v",
  "params": {
    "aspect": "9:16",
    "count": 1,
    "end_frame": {"sha256": "..."},
    "initial_frame": {"sha256": "..."},
    "model": "veo_3_1_lite",
    "prompt": "pan"
  },
  "sha256": "..."
}
```

- **Covered:** `image t2i` (one prompt), `image i2i`, `video t2v`, `i2v`, `r2v`, `edit`, `extend`, and
  the `generate` verbs. Any other command, a missing file or a bad option exits 2. A key does not say
  that the command would run: `request-key` does not repeat every check the command makes, so
  `video r2v` without a reference has a key and exits 2 when run.
- **`--tool` exits 2.** The prompt Flow gets then depends on the tool's definition and on an LLM's
  answer, which the command line does not show. Rewrite the prompt first with `gflow tools run`, and
  use the result, without `--tool`, for both the key and the generation.
- **Not in the key:** the profile, the project, output and format options, `--transport`,
  `--browser-visibility`, the credit cap, pacing, `--yes` and `--dry-run`. A media id, an entity id,
  a `--reference-entity-name` or an `@Name` mention belongs to one project: if you retry those
  elsewhere, add the project to your own key.
- **Equal keys mean equal commands. The key does not cover the state of Flow or the project** when the
  command runs, and that state can change what is generated:
  - an option not given, where Flow uses its own choice: the model of a `video t2v` or `r2v` without
    `--model`, the resolution of `--model nano3` without `--resolution`. Give the option to compare;
  - a project asset with the same file name as a local `--ref`, which gflow can attach instead of uploading;
  - the project's enabled instruction cards, for agentic image generation;
  - a clip that was changed in place under the same media id, and the last clip of the scene for
    `video extend`.
- **Image request keys** distinguish requests for the agentic UI because that driver can
  reword a prompt and omit the model. For Flow images, `-i` and `GFLOW_CLI_UI_MODE=agentic`
  both set the key's agentic flag. The instruction text also counts. Compute the key with
  the same settings you use for generation.
- **Files count by content**, so a renamed copy keeps the key and a retouched file changes it. A
  prompt always counts as text; one that is only the name of an existing image is refused, as the
  generation command refuses it.
- **Different keys do not prove different requests.** A local image and the media id it got when uploaded
  differ, and so do a bare `video t2v`, where Flow picks the model, and one that names that model.
- **A key may change between gflow versions.** Compare keys made by the same version.
- **It is not an idempotency token.** Flow never sees the key, and submitting twice generates
  and charges twice, every segment of a `video extend` included. To make a repeated CLI call submit
  nothing, pass `--idempotency-key` to the generation command (below). After an unclear outcome
  (`charged: maybe`, `next_action: reconcile`), check Flow before you retry.

From Python: `gflow_cli.canonical.canonicalize_argv(argv)` returns the same `path`, `params` and
`sha256`.

### Idempotency keys for generation commands (`--idempotency-key`)

The single-request generation commands (`image t2i`, `image i2i`, `video t2v`, `i2v`, `r2v`,
`edit`, `extend` and the `image generate` / `video generate` bridges) take a global
`--idempotency-key KEY`, before or after the subcommand. The first call with a key runs the
generation and records its outcome in the local catalog under `GFLOW_CLI_HOME`. A later call
with the same key, the same arguments and the same profile replays that outcome and submits
nothing ([#2238](https://github.com/ffroliva/gflow-cli/issues/2238), matching the MCP tools'
`idempotency_key`, [MCP.md](MCP.md#repeating-a-call-safely-idempotency_key)).

```bash
gflow image t2i "a lighthouse" --out ./out --json --idempotency-key "$ATTEMPT_ID"
# repeat the same command after a lost reply: the same JSON with "idempotent_replay": true
```

| The earlier call with this key | What a repeat does |
|---|---|
| finished | prints the recorded output (JSON payloads gain `"idempotent_replay": true`) and exits with its code; nothing is submitted or downloaded again |
| failed | prints the recorded error and exits with its code (no retry); use a new key to try again |
| still running, or its process stopped before recording | exits 2 `Idempotency Key In Use`; nothing is submitted again; check your Flow project, then use a new key if that attempt did not reach Flow |
| another argument, profile or local file content | exits 2 `Idempotency Key Reused` |
| refused before any submit (a bad argument, no profile, a locked profile, not enough credits, exit 2 or an error marked `charged: no`) | records nothing, so the key stays usable |

- **Same arguments means the same command.** Every option that reaches the command counts,
  including `--out` / `--out-file`, `--project`, `--json` and output format, plus the profile
  the call resolves to and the content of local input files. Repeat the command line verbatim.
- **Same limits as `request-key`:** one prompt (not `--prompts-file` or `--stdin`), no `--tool`.
  `image batch`, `image layers`, `image svg`, `image upscale`, `video chain`, `video upscale`,
  `movie run` and every other command exit 2 with `--idempotency-key`.
- **The key is not stored:** the catalog keeps its SHA-256, so anyone who can read the catalog
  can test a guessable key. Use a random value such as a UUID for each intended generation.
- **`--dry-run`** (`video extend`) submits nothing and records nothing under the key.
- **Covers one `GFLOW_CLI_HOME` only.** Flow has no idempotency of its own. `gflow_movie_run`
  resumes by `run_id` instead.

## See also

- [CONFIGURATION](CONFIGURATION.md) — env vars, output paths, defaults
- [AUTHENTICATION](AUTHENTICATION.md) — auth flow + multi-account
- [ARCHITECTURE](ARCHITECTURE.md) — internal structure (for contributors)
- [TELEMETRY](TELEMETRY.md) — local weekly usage metrics, telemetry.db, and kill switches
- [PLAN](https://github.com/ffroliva/gflow-cli/blob/develop/PLAN.md) — what ships in which phase

