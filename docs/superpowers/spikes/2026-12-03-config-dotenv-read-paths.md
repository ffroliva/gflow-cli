# Spike record: which settings take effect from a `.env` file (#1726)

**Date:** 2026-12-03 · **Cost:** 0 credits, no browser, no Flow account ·
**Script:** [`scripts/dev/spike_config_read_paths.py`](../../../scripts/dev/spike_config_read_paths.py)

## Question

`gflow config set` (#1726) writes `<GFLOW_CLI_HOME>/.env` or `./.env`. A key is safe to write
to a file only if a value in that file reaches every place that reads the key. gflow reads
settings in four ways:

1. the `Settings` model, which reads both dotenv files;
2. Click `envvar=` options;
3. direct `os.environ` / `os.getenv` reads;
4. telemetry's own dotenv lookup (`telemetry.py::_lookup`).

Nothing in `src/` calls `load_dotenv()`, so ways 2 and 3 see only the process environment.
For every key gflow reads, does a value in `.env` reach the code that reads it?

## Method

For each key, the script writes `KEY=<valid sample>` to a `.env` in a fresh working directory,
with the key absent from the process environment and `GFLOW_CLI_HOME` pointing at an empty
directory. It then runs `gflow capabilities --json` in-process through this checkout's `gflow`
console entry point, and records what each read path sees: the `get_settings()` field, the
process environment (`os.environ[KEY]`) and, for `GFLOW_CLI_TELEMETRY`, telemetry's own lookup.
The read sites of each key come from a static sweep of `os.getenv`, `os.environ` and Click
`envvar=` in `src/`, cited below by line.

Further arms measure `resolve_profile` directly, an invalid value at start-up, precedence for one `Settings` field (`GFLOW_CLI_MAX_CREDITS`) and the
`GFLOW_CLI_HOME` special case. Each arm runs in a separate process. The pre-registered reading
is in the script's docstring.

## Observation

**`os.environ[KEY]` was empty for every key** after the entry point ran. A value in `.env`
never reaches a Click `envvar=` read or an `os.getenv` read.

**Every `Settings` field (40 fields, 42 environment names including the aliases) read its `.env` value through
`get_settings()`.**

| Key | `.env` value takes effect | Read path | Evidence |
|---|---|---|---|
| The 40 `Settings` fields, read only through `Settings` | works | `Settings` | `get_settings()` returned the sample for each |
| `GFLOW_CLI_TRANSPORT` | works | `os.getenv`, then `Settings` | `api/transports/__init__.py:85` falls back to `get_settings().transport` |
| `GFLOW_CLI_DB_PATH` | works | `os.environ`, then `Settings` | `cli_data.py:86`, `telemetry.py:919` fall back to `resolved_db_path()` |
| `GFLOW_CLI_EXIT_CODES` | works | `Settings` first | `errors.py:304` |
| `GFLOW_MCP_NO_SPEND` | works | `os.environ`, then `Settings` | `mcp/server.py:245` |
| `GFLOW_CLI_TELEMETRY` | works | telemetry's own lookup over the environment and both files | `telemetry.py:254`; the lookup returned the sample |
| `GFLOW_CLI_PROFILE` | **ignored** by profile resolution | `os.environ` only | `profile_store.py:231` (`resolve_profile`) has no `Settings` fallback; the field is read only by `ui/app.py:26` |
| `GFLOW_CLI_LOCALE` | **ignored** | `os.getenv` | `api/transports/ui_automation.py:241`; not a `Settings` field |
| `GFLOW_CLI_PROJECT_NAME` | **ignored** | Click `envvar=` | `cli_video.py:125`, `cli_video_edit.py:212`; not a `Settings` field |
| `GFLOW_CLI_AUTH_BROWSER` | **ignored** | Click `envvar=` | `cli.py:306`; not a `Settings` field |
| `GFLOW_CLI_LOG_REQUEST_HEADERS` | **ignored** | `os.getenv` | `api/_flow_session.py:941,995`; not a `Settings` field |
| `GFLOW_CLI_EXPERIMENTAL_TRANSPORTS` | **ignored** | `os.getenv` | `api/transports/__init__.py:70`, `cli_run.py:299`; not a `Settings` field |
| `GFLOW_CLI_HEADLESS`, `GFLOW_CLI_PREFER_CLASSIC`, `GFLOW_CLI_FORCE_AGENT_UI` | effect works; `gflow doctor` does not warn | `Settings`; doctor reads `os.environ` | `services/doctor.py:433-468` |

`GFLOW_CLI_LOCALE` and `GFLOW_CLI_PROJECT_NAME` are listed in `.env.template`, which presents
them as file settings although a file value has no effect.

**Precedence** (`GFLOW_CLI_MAX_CREDITS` set to 1 in the environment, 2 in `./.env`, 3 in
`<home>/.env`, then one source removed at a time): `1, 2, 3, None`. The order is environment >
`./.env` > `<home>/.env` > default, as `docs/CONFIGURATION.md` states.

**`GFLOW_CLI_HOME`:** set in `./.env`, it moves `<home>` and with it the `<home>/.env` that is
read (the relocated file's `GFLOW_CLI_MAX_CREDITS=9` took effect). Set in `<home>/.env`, it does
not move `<home>`, as `config.py::_resolve_home` documents.

**`GFLOW_CLI_PROFILE`, measured directly:** `profile_store.resolve_profile(None)` with
`GFLOW_CLI_PROFILE=spikeprofile` in `./.env` only raised `NoProfilesError`; with the same value
in the process environment it returned `spikeprofile`. The second run is the positive control
for the method: the reader works, and the file value does not reach it.

**An invalid value in `./.env` stops every command:** with `GFLOW_CLI_MAX_CREDITS=-1` in
`./.env`, `gflow --version` and `gflow --help` exit 0, while `gflow docs` and
`gflow capabilities --json` exit 11. The root group validates `Settings` before it dispatches
any subcommand (`cli.py`, the `get_settings()` call in `main`).

## Reading

- A key read through `Settings`, or through a direct read that falls back to `Settings`, is safe
  for `gflow config set` to write to a file.
- The five keys that are not `Settings` fields (`GFLOW_CLI_LOCALE`, `GFLOW_CLI_PROJECT_NAME`,
  `GFLOW_CLI_AUTH_BROWSER`, `GFLOW_CLI_LOG_REQUEST_HEADERS`,
  `GFLOW_CLI_EXPERIMENTAL_TRANSPORTS`) work only from the process environment today. Either their
  readers move to `Settings` or `gflow config set` must refuse to write them.
- `GFLOW_CLI_PROFILE` in a `.env` file is silently ignored by profile resolution, although the
  `Settings` field accepts it. #1726 delegates writes of this key to `gflow auth use`, so
  `gflow config` never writes it to a file, but a hand-written `.env` line still has no effect.
- `gflow doctor`'s deprecated-variable check misses a deprecated key set only in a `.env` file.
- A command that repairs configuration must not depend on the configuration being valid: with
  the current start-up order, `gflow config unset` could not remove the very value that breaks
  every other command.

## Writing a dotenv file: python-dotenv's `set_key` / `unset_key`

Measured with python-dotenv 1.2.4 on Windows:

- `set_key` and `unset_key` rewrite through `dotenv.main.rewrite`: a temporary file in the same
  directory, then `os.replace`. The write is atomic.
- The rewrite reads and writes in text mode, so it normalizes line endings to the platform's.
  On Windows an LF file `# c\nA=1\nB=2\n` came back as `# c\r\nA='9'\r\nB=2\r\n`: every line
  changed, not only the edited one. On POSIX a CRLF file would lose its `\r`.
- The edited line loses an `export ` prefix and an inline comment, and the value is single-quoted
  by default (`quote_mode="always"`).
- The temporary file is created with the directory's default permissions; on POSIX the original
  file's mode is copied onto it before the replace.

`dotenv.parser.parse_stream` over the text read with `newline=""` returns, for each line, its
key, value and original text including its own line ending (`'export B="x" # note\r\n'`). An
editor built on it can replace or drop exactly the lines of one key and leave every other byte
of the file untouched.

Not measured: a `<home>/.env` that sets `GFLOW_CLI_HOME` while the process environment does not
(the `home` field could then disagree with `_resolve_home()`); every arm here set
`GFLOW_CLI_HOME` in the environment or in `./.env`.
