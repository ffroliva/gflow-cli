---
description: "gflow-cli tools: TOML-defined prompt transforms, the CLI analogue of Google Flow's Tools menu, run with gflow tools or --tool on a generation command."
---

# Tools Framework

`gflow-cli` ships a lightweight, **TOML-defined "tool"** concept — the CLI analogue of Google
Flow's **Tools** menu. A **tool** is a named, single-purpose transform layered on top of base
generation (think: a reusable prompt/workflow preset). The first built-in tool is
[`creative-director`](PROMPT_EXPANSION.md), which rewrites a terse prompt into a vivid one using
Google's five-component formula.

This document covers the framework: the `gflow tools` command group, the `--tool` option on
generation commands, the TOML schema, how a tool is defined, and the MCP exposure. For the
Creative Director tool itself (formula, domain styles, banned keywords, LLM wiring), see
[PROMPT_EXPANSION.md](PROMPT_EXPANSION.md).

---

## 1. Concept

A tool is invoked uniformly in two ways:

- **Standalone** — `gflow tools run <name> "<input>"` runs the transform and prints the result
  (pipeable). No generation, no credits.
- **Inline on a generation command** — `--tool/-t <name>[:k=v]` (repeatable) on `image t2i` /
  `i2i` / `generate` / `batch`, `video t2v` / `i2v` / `r2v` / `generate` / `chain` / `edit`. The
  tool is applied as **pre-processing**, before the prompt reaches the transport.

Tools are **pure prompt transforms** today: they read a prompt and return a (possibly rewritten)
prompt. The richer `Tool.apply(ctx) → outcome` dispatch framework (workflow tools beyond prompt
rewriting) is a deferred design — see
[the tool-abstraction evaluation](https://github.com/ffroliva/gflow-cli/blob/develop/docs/superpowers/research/2026-06-27-tool-abstraction-evaluation.md).

### Lineage

The design mirrors Google Flow's **Tools** menu (Discover / Simple Sketch / Mockup / Scene
Explorer / …). gflow-cli does **not** port Flow's catalogue; it provides the *seam* and ships one
tool. The CLI verbs map onto Flow's affordances: `tools list` ≈ Discover, `tools show` ≈ the tool
card, `tools run` / `--tool` ≈ invoking the tool.

---

## 2. The `gflow tools` command group

### `gflow tools list [--json]`

Discover the registered tools.

```console
$ gflow tools list
Name               Title              Category   Description
creative-director  Creative Director  both       Rewrite a terse prompt into a vivid one using Google's 5-component formula.
```

`--json` emits one object per tool with `{name, title, description, category, requires_env}`.

### `gflow tools show <name> [--json]`

Inspect a single tool — title, description, category, required env vars, and the available
**styles** (domain modes). A style that is image-only or video-only is rendered with its category
in parentheses so you can tell same-named image/video styles apart:

```console
$ gflow tools show creative-director
Creative Director (creative-director) — both
Rewrite a terse prompt into a vivid one using Google's 5-component formula.
Requires env: GFLOW_CLI_LLM_API_KEY
Styles: cinema (image), product (image), portrait (image), editorial (image), ui (image),
        logo (image), landscape (image), infographic (image), abstract (image),
        poster (image), diorama (image), character-sheet (image), mockup (image),
        cinematic (video), documentary (video), animation (video), social (video),
        product (video), abstract (video)
```

`--json` emits the full spec.

### `gflow tools run <name> "<input>" [--style <mode>] [--panels N] [--json]`

Run a tool standalone. Useful for previewing an expansion, scripting, or piping into another
command:

```console
$ gflow tools run creative-director "a cat on a couch" --style cinema
A sleek black domestic shorthair cat reclining on a worn leather couch, ...

$ gflow tools run creative-director "a cat" --json
{"name": "creative-director", "original": "a cat", "expanded": "...", "was_expanded": true}
```

`tools run` is **category-agnostic** — it does not gate styles by image/video, so you can preview
any style. (Gating happens only on the real generation commands, where the command knows whether
it is producing an image or a video — see §4.)

The JSON shape is `{name, original, expanded, was_expanded}`. A successful `tools run` always
reports `was_expanded: true`: when the tool cannot expand the prompt, standalone `tools run` fails
instead of printing the original text. An inline `--tool` on a generation command is different —
there the prompt is sent unchanged with a warning, because tools are **never fatal** (see §6).

Standalone `tools run` reports an unconfigured LLM as `ConfigurationError` (exit 11) with the
settings to configure. Network, HTTP and timeout failures are `NetworkError` (exit 6). The call
never reaches Flow, so the error always carries `charged: no`. Its `next_action` is `fix_input`
when the LLM endpoint refuses the request (a bad key, an unserved model: HTTP 4xx other than 408
and 429) or cuts off the reply at its output token limit (`finish_reason: length` or
`max_tokens`), and `retry` for a timeout, a connection fault, HTTP 408, 429 or 5xx. A reply
cut off at the token limit never reports partial text as `was_expanded: true`.

### Camera position and movement per shot

Two built-in tools instruct the model to state the camera explicitly, so the result can be
blocked in a previs tool or handed to a video model as a shot contract:

- **`creative-director`** — for a video target the rewrite names the camera position, angle,
  framing, lens, movement with its speed and direction (or "locked off"), and focus. See
  [PROMPT_EXPANSION.md §3](PROMPT_EXPANSION.md#3-the-five-component-formula).
- **`storyboard`** — every panel names its framing, camera position and angle, lens, and what
  the take emphasizes; for a video target it also names the movement and speed (or "locked
  off") and the duration in seconds, and for an image target it leaves movement and duration
  out. Consecutive panels differ in shot scale or angle so the cut reads as a cut, and screen
  direction is kept across panels. The output is plain paragraphs separated by a blank line,
  with no labels. The template asks for 4 panels by default. To request an exact count from
  1 to 20, use `--tool storyboard:panels=N` during generation or
  `gflow tools run storyboard "chase" --panels N` for a standalone rewrite. In an MCP
  generation request, pass `{"name": "storyboard", "options": {"panels": "6"}}` in the
  `tools` array to ask the model for six panels.

The target comes from the command: `gflow video …` sends `Target medium: video` and
`gflow image …` sends `Target medium: image`. `gflow tools run` has no target, so the model
applies a video camera contract only when the prompt itself is for a video clip or shot.

The target line is a bare label added to every tool's instruction when the command has a target;
it asks for nothing by itself. The camera rules, and what each target changes, are the
`system_template` of each tool's TOML under `src/gflow_cli/tools/builtin/`;
`tests/tools/test_builtin_camera_contract.py` pins them.

---

## 3. The `--tool` option on generation commands

`--tool/-t` is **repeatable** and accepts an inline option string:

```
--tool <name>[:k=v[,k2=v2]]
```

Examples:

```console
# Single image, Creative Director with the "cinema" style
gflow image t2i "a fox in the snow" --tool creative-director:style=cinema

# Video, cinematic style
gflow video t2v "a city at night" -t creative-director:style=cinematic

# Repeatable — tools chain left-to-right, each consuming the previous output
gflow image t2i "a fox" --tool creative-director --tool some-other-tool
```

Where it is wired:

| Command | Category | Notes |
|---|---|---|
| `image t2i` | image | Single prompt **and** multi-prompt (`--prompts-file` / `--stdin`) batch; applied per item on batch. |
| `image i2i` | image | Applied to the resolved prompt. |
| `image generate` (`gen`) | image | Resolves to `image t2i` or `image i2i` and forwards `--tool`. |
| `image batch` | image | Manifest rows expanded per row; unknown tool/style fails fast pre-network. |
| `video t2v` | video | |
| `video i2v` | video | Applied to the resolved prompt. |
| `video r2v` | video | |
| `video generate` (`gen`) | video | Resolves to `video t2v`, `video i2v` or `video r2v` and forwards `--tool`. |
| `video edit` | video | Applied to the edit prompt before submitting. |
| `video chain` | video | `--tool` specs are validated while options are parsed (including `--dry-run`); LLM calls happen **per link** *after* the dry-run / cost-confirmation gate — a rejected or `--dry-run` chain spends nothing and makes no LLM calls. |

On every generation command above, `--tool` specs are validated **while Click parses options** — before any profile, project, or browser is opened (exit 2 for an unknown tool, option, style, or incompatible category; exit 11 for a malformed user tool file), including under `video chain --dry-run`.

On multi-item paths (batch, chain), the tool runs **once per prompt/link, sequentially** — so a
50-prompt batch with `--tool creative-director` is up to 50 sequential LLM calls. Each call is
bounded by an overall ~60s wall-clock budget (see
[PROMPT_EXPANSION.md §6](PROMPT_EXPANSION.md#6-never-fatal-contract)), and the whole thing is
non-fatal; concurrency is a later optimization. Plan for the added latency on large batches.

### Cost note

Generation credits are spent by Flow, not by tools. Tool *application* is free of Flow credits but
does call the configured LLM endpoint (which has its own quota/billing). For `video chain`, tool
application is deliberately deferred until **after** the cost gate so an aborted run is truly free.

---

## 4. Category gating

Each tool declares a `category` (`image`, `video`, or `both`), and each **style** (domain mode)
also carries a category. This lets a tool offer image styles and video styles under the same name
without collision — e.g. `creative-director` has both a `product` *image* style and a `product`
*video* style.

- A generation command knows its own category (`image t2i` → `image`, `video t2v` → `video`).
- `--tool` rejects a tool that does not `supports()` the command's category
  (`tool 'X' does not support video generation.`).
- A `style` value is validated against the domains available **for that category** — picking a
  video-only style on an image command is a usage error with the valid styles listed.
- `gflow tools run` passes **no** category, so its style resolution is "first name match wins"
  (preview mode).

---

## 5. The TOML schema

A tool is a single TOML file validated into a Pydantic `ToolSpec`
([`src/gflow_cli/tools/spec.py`](https://github.com/ffroliva/gflow-cli/blob/develop/src/gflow_cli/tools/spec.py)). All models are **frozen**
(immutable after load).

### Top-level (`ToolSpec`)

| Field | Type | Required | Meaning |
|---|---|---|---|
| `name` | `str` (`^[a-z0-9-]+$`) | ✅ | Slug; registry key, error token, future filename. |
| `title` | `str` | ✅ | Human-readable name (Flow card title). |
| `description` | `str` | ✅ | One-line description (Flow card text). |
| `category` | `"image"` \| `"video"` \| `"both"` | ✅ | Which generation commands the tool applies to. |
| `author` | `str` | — | Defaults to `"gflow"`. |
| `version` | `str` | ✅ | Hand-bumped on any behavior change (paired with `config_hash`, see [PROMPT_EXPANSION.md](PROMPT_EXPANSION.md)). |
| `requires_env` | `tuple[str, ...]` | — | Env vars the tool needs (e.g. `GFLOW_CLI_LLM_API_KEY`). Informational only — not enforced. |
| `options_schema` | `dict[str, str]` | — | Declared option keys → help text; validated, then frozen to a read-only mapping. |
| `config` | `ToolConfig` | ✅ | The behavior block. |

### `[config]` (`ToolConfig`)

| Field | Type | Default | Meaning |
|---|---|---|---|
| `model` | `str` | `gemini-2.5-flash` | Default model for the prompt rewrite. |
| `system_template` | `str` | ✅ required | The instruction (e.g. the 5-component formula). **Must not** carry a trailing `User prompt:` marker — the runtime appends it exactly once. |
| `banned_keywords` | `tuple[str, ...]` | `()` | Whole-word, case-insensitive terms stripped from the output (belt-and-braces with the instruction). |
| `domains` | `tuple[DomainMode, ...]` | `()` | Style vocabulary libraries (see below). |
| `max_input_chars` | `int` | `4000` | Input prompt is truncated to this before the call. |
| `max_output_chars` | `int` | `3500` | Output is truncated to this. |

### `[[config.domains]]` (`DomainMode`) — styles

| Field | Type | Default | Meaning |
|---|---|---|---|
| `name` | `str` | ✅ | Style name, used as `--style <name>` / `:style=<name>`. |
| `vocabulary` | `str` | ✅ | Guidance text injected into the instruction when this style is selected. |
| `category` | `"image"` \| `"video"` \| `"both"` | `both` | Restricts the style to image/video commands (enables same-named image/video styles). |

---

## 6. How a tool is applied (runtime contract)

[`src/gflow_cli/tools/runtime.py`](https://github.com/ffroliva/gflow-cli/blob/develop/src/gflow_cli/tools/runtime.py):

1. **`build_instruction(config, style, category, *, panels=None)`** — starts from `config.system_template`,
   appends the bare label `Target medium: image.` or `Target medium: video.` when a category is
   given, then appends the selected domain's `vocabulary` (if any, gated by `category`).
   An explicit panel count adds an exact-count instruction before the final
   `"\n\nUser prompt: "` marker. An unknown style is ignored with a
   `tool_unknown_style` warning (never fatal).
2. **`apply_tool(spec, prompt, options, *, category, expander)`** — builds the instruction, calls
   the prompt rewriter (the Gemini-backed `PromptExpander`), and returns a frozen
   `ExpansionResult(original, expanded, was_expanded)`.
3. If the prompt was rewritten, **`strip_banned_keywords`** removes any banned terms (using the
   tool's own `banned_keywords` list) and logs `tool_banned_keywords_stripped`.

**Generation fallback.** Missing API key, a rate limit, a network error, a reply cut off at the
output token limit, an empty or quote-only response degrades to the original prompt
(`was_expanded=False`) and emits a stderr warning; an MCP generation reply includes a `prompt_tool_fallback` warning. A tool failure does not abort a
generation. `gflow tools run` reports a typed error because expansion is its only job. See
[PROMPT_EXPANSION.md §6](PROMPT_EXPANSION.md#6-never-fatal-contract).

---

## 7. Adding a tool

### Built-in tools

1. Write `src/gflow_cli/tools/builtin/<name>.toml` following the schema in §5.
2. That's it — the loader auto-discovers every `*.toml` in the `builtin/` package via
   `importlib.resources` at startup
   ([`loader.py`](https://github.com/ffroliva/gflow-cli/blob/develop/src/gflow_cli/tools/loader.py)), validates it into a `ToolSpec`, and the
   registry ([`registry.py`](https://github.com/ffroliva/gflow-cli/blob/develop/src/gflow_cli/tools/registry.py)) exposes it under `spec.name`.
   Invalid TOML or a schema violation **fails loud** (`ConfigurationError`) the first time any
   `tools` / `--tool` path runs.
3. Bump the tool's `version` whenever you change behavior; the `config_hash` (a SHA-256 of the
   resolved `ToolConfig`) is recorded alongside it for tamper-evidence.

The registry is built once and memoized (`@lru_cache`), mirroring `config.get_settings`.

### "My Tools" — user-authored tools

You can add your own tools without touching the package: drop a TOML following the §5 schema into
**`<GFLOW_CLI_HOME>/tools/*.toml`** (`GFLOW_CLI_HOME` defaults per OS — see
[CONFIGURATION.md](CONFIGURATION.md)). At startup the registry loads the packaged built-ins first,
then layers your tools on top:

- A user tool with a **new** name is registered alongside the built-ins and appears in
  `gflow tools list`, `--tool`, and the MCP surface immediately.
- A user tool whose name **matches a built-in** overrides it (your customization wins) — the
  shadow is logged (`tool_user_override`) so it is never silent. This lets you, e.g., tweak
  `creative-director`'s `system_template` or styles by shipping your own `creative-director.toml`.
- A malformed user TOML **fails loud** (`ConfigurationError`), exactly like a malformed built-in —
  a typo in your tool won't be silently skipped.

There is no separate enable flag; presence of the file is the activation. (This is the "My Tools"
analogue of Flow's Tools menu.)

---

## 8. MCP exposure

Per AGENTS.md §61 (CLI ↔ MCP parity), the tools surface is mirrored on the MCP server
([`src/gflow_cli/mcp/`](https://github.com/ffroliva/gflow-cli/tree/develop/src/gflow_cli/mcp)):

- **`gflow_list_tools`** — mirrors `gflow tools list`, and carries the styles `gflow tools show`
  prints; returns
  `[{name, title, description, category, options, styles, requires_env}, …]`, where `options`
  lists the option keys, each style is `{name, category}`, and `requires_env` lists the
  settings the tool names, as `gflow tools list --json` does. An LLM endpoint is configured by
  `GFLOW_CLI_LLM_API_KEY` or by a non-default `GFLOW_CLI_LLM_BASE_URL` alone (a keyless local gateway); a tool
  that needs one hands back the original prompt unchanged when neither is set.
- **`tools` array parameter** on `gflow_generate_image`, `gflow_generate_video` and
  `gflow_edit_video` — a list of
  `{"name": str, "options": dict}` objects, e.g.
  `[{"name": "creative-director", "options": {"style": "cinema"}}]`. The §61 parity test asserts
  the **container** `tools` param exists on both surfaces, so symmetry stays fixed as tools accrue
  (no per-tool flag sprawl).

MCP validates each entry before queuing the job. For example, a `storyboard` entry with
`"options": {"panels": "6"}` becomes `storyboard:panels=6`. The worker applies it through
the same prompt-rewrite path as the CLI. An invalid panel count, or a tool, option or
style that does not exist for the generation category, returns
`{"status": "invalid_tools", ...}` (`bad-parameter`, `charged: no`, `next_action: fix_input`)
before the task is queued, as the CLI refuses it with exit 2. So does an option value that
contains `,`, an option name that is empty or contains `,` or `=`, or a name or value that
starts or ends with a space: the `name:key=value,...` spec could not carry it unchanged (#1841). The reply names the item's
index, never the agent's own text. See [MCP.md](MCP.md).

The worker checks a task's specs again when it claims it, before any browser or project, so a
task queued before these checks cannot run with a spec that does not resolve: it fails as
`bad-parameter` with `charged: no` and `next_action: fix_input`, and a malformed tool file fails
it as a configuration error, exit 11 (#1840). Once user tool files have loaded, a server
process keeps them, so a later change to `<home>/tools/` takes effect when `gflow mcp run` or
`gflow serve` restarts.

### Relationship to the `expand_prompt` MCP *prompt*

The MCP server also registers an older `expand_prompt` **prompt template** (`mcp/prompts.py`),
now **deprecated** in favor of this tool. That is a distinct surface from the `creative-director`
**tool**: a prompt template returns text for the *client's* model to expand (no API call, no
banned-keyword stripping, no styles, no provenance), whereas the tool runs server-side and records
provenance. `expand_prompt` carries a `[DEPRECATED]` marker in its client-visible description and
is slated for removal in a future major release; see
[PROMPT_EXPANSION.md §9](PROMPT_EXPANSION.md#9-relationship-to-the-expand_prompt-mcp-prompt)
for the full comparison and migration guidance.

---

## 9. See also

- [PROMPT_EXPANSION.md](PROMPT_EXPANSION.md) — the Creative Director tool in depth.
- [CONFIGURATION.md](CONFIGURATION.md) — `GFLOW_CLI_LLM_BASE_URL` / `_API_KEY` / `_MODEL`.
- [DATA_LAYER.md](DATA_LAYER.md) — how `expanded_prompt`, `metadata_json.tool` and `metadata_json.tools` are recorded.
- [MCP.md](MCP.md) — the MCP server.
- [tool-abstraction evaluation](https://github.com/ffroliva/gflow-cli/blob/develop/docs/superpowers/research/2026-06-27-tool-abstraction-evaluation.md) —
  the deferred S3 dispatch-framework design.
