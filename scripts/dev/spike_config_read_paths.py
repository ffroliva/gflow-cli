r"""#1726: does a value placed in a CWD ``.env`` reach the code that reads it? ($0 — no browser)

``gflow config set`` (#1726) writes dotenv files. A key is only safe to write if a value
in ``.env`` reaches every place that reads it. gflow reads settings through four paths:
the ``Settings`` model (reads both dotenv files), Click ``envvar=`` options, direct
``os.environ`` / ``os.getenv`` reads, and telemetry's own dotenv lookup. Click and
``os.getenv`` see only the process environment.

Arms (each prints one JSON line):
  KEY   for every key in the registry: put ``KEY=<valid sample>`` in a CWD ``.env`` (and
        NOT in the environment), run ``gflow capabilities --json`` through this checkout's
        ``gflow`` console entry point in-process, then record what each read path sees:
        ``settings`` (``get_settings()`` field), ``environ`` (``os.environ[KEY]``) and,
        for ``GFLOW_CLI_TELEMETRY``, telemetry's own resolver.
  PREC  precedence for one ``Settings`` field (``GFLOW_CLI_MAX_CREDITS``): environment,
        ``./.env``, ``<home>/.env`` and default, peeling one source at a time.
  HOME  ``GFLOW_CLI_HOME`` placed in ``./.env`` relocates ``<home>/.env``; placed in
        ``<home>/.env`` it cannot (circular).

PRE-REGISTERED READING:
  * ``settings`` == sample -> the Settings read path works from ``.env``.
  * ``environ`` == sample -> something loaded the dotenv file into the process
    environment, so ``os.getenv`` / Click ``envvar=`` reads would work too.
  * ``environ`` is null -> every ``os.getenv`` / Click ``envvar=`` read of that key that
    does not fall back to ``Settings`` IGNORES the ``.env`` value. The verdict per key is
    then decided by the read sites listed in READ_SITES (a static sweep, cited by line).
  * PREC returns env, ./.env, <home>/.env, default in that order -> precedence is as
    documented. Any other order -> the documentation (or the code) is wrong.
  * HOME: ./.env relocates, <home>/.env does not -> as documented in ``config.py``.

Run:
    .venv/Scripts/python.exe scripts/dev/spike_config_read_paths.py   # Windows
    .venv/bin/python scripts/dev/spike_config_read_paths.py           # POSIX
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

# Keys read outside ``Settings`` (static sweep of os.getenv / os.environ / Click envvar=).
# Each maps to the read sites the sweep found; ``fallback`` marks a site that falls back to
# ``Settings`` when the environment lacks the key.
READ_SITES: dict[str, list[str]] = {
    "GFLOW_CLI_LOCALE": ["api/transports/ui_automation.py:241 os.getenv"],
    "GFLOW_CLI_PROJECT_NAME": [
        "cli_video.py:125 Click envvar",
        "cli_video_edit.py:212 Click envvar",
    ],
    "GFLOW_CLI_AUTH_BROWSER": ["cli.py:306 Click envvar"],
    "GFLOW_CLI_LOG_REQUEST_HEADERS": ["api/_flow_session.py:941,995 os.getenv"],
    "GFLOW_CLI_EXPERIMENTAL_TRANSPORTS": [
        "api/transports/__init__.py:70 os.getenv",
        "cli_run.py:299",
    ],
    "GFLOW_CLI_TELEMETRY": ["telemetry.py:254 _lookup over env + both .env files"],
    # Settings fields also read directly; ``fallback`` = falls back to Settings.
    "GFLOW_CLI_PROFILE": ["profile_store.py:231 resolve_profile os.environ.get (no fallback)"],
    "GFLOW_CLI_TRANSPORT": ["api/transports/__init__.py:85 os.getenv (fallback)"],
    "GFLOW_CLI_DB_PATH": ["cli_data.py:86, telemetry.py:919 os.environ.get (fallback)"],
    "GFLOW_CLI_EXIT_CODES": ["errors.py:304 Settings first"],
    "GFLOW_MCP_NO_SPEND": ["mcp/server.py:245 os.environ.get (fallback)"],
    "GFLOW_CLI_HEADLESS": ["services/doctor.py:435 os.environ.get (doctor finding only)"],
    "GFLOW_CLI_PREFER_CLASSIC": ["services/doctor.py:435 os.environ.get (doctor finding only)"],
    "GFLOW_CLI_FORCE_AGENT_UI": ["services/doctor.py:435 os.environ.get (doctor finding only)"],
}

# Keys whose validator rejects the generic sample.
SAMPLES: dict[str, str] = {
    "GFLOW_CLI_STORAGE_URI": "memory://spike1726",
    "GFLOW_CLI_LLM_BASE_URL": "https://llm.example.invalid/v1",
    "GFLOW_CLI_BROWSER_WINDOW_POSITION": "10,20",
    "GFLOW_CLI_BROWSER_PROXY": "http://127.0.0.1:9",
    "GFLOW_CLI_UI_MODE": "classic",
    "GFLOW_CLI_JITTER_RANGE": "1-2",
}

_PROBE = textwrap.dedent(
    """
    import json, os, sys
    from importlib.metadata import entry_points

    key, field = sys.argv[1], sys.argv[2]
    main = next(ep for ep in entry_points(group="console_scripts") if ep.name == "gflow").load()
    try:
        main(["capabilities", "--json"], standalone_mode=False)
    except SystemExit:
        pass
    from gflow_cli.config import get_settings
    out = {"environ": os.environ.get(key)}
    if field:
        value = getattr(get_settings(), field)
        if hasattr(value, "get_secret_value"):
            value = value.get_secret_value()
        out["settings"] = None if value is None else str(getattr(value, "value", value))
    if key == "GFLOW_CLI_TELEMETRY":
        from gflow_cli import telemetry
        out["telemetry_lookup"] = telemetry._lookup(key)
    print("PROBE " + json.dumps(out))
    """
)


def _sample(annotation: object, default: object) -> str:
    """A valid value for a field, different from its default where possible."""
    text = str(annotation)
    if "Literal" in text or "enum" in text:
        choices = getattr(annotation, "__args__", None)
        if choices is None and isinstance(annotation, type):
            choices = [m.value for m in annotation]  # type: ignore[attr-defined]
        for choice in choices or []:
            if str(getattr(default, "value", default)) != str(choice):
                return str(choice)
    if "bool" in text:
        return "false" if default is True else "true"
    if "int" in text:
        return "7"
    if "float" in text:
        return "7.5"
    if "Path" in text:
        return str(Path(tempfile.gettempdir()) / "gflow-spike-1726" / "sample")
    return "spike1726sample"


def _registry() -> list[tuple[str, str, str]]:
    """``(env key, Settings field or "", sample value)`` for every key."""
    from gflow_cli.config import Settings

    rows: list[tuple[str, str, str]] = []
    for name, field in Settings.model_fields.items():
        alias = field.validation_alias
        keys = getattr(alias, "choices", None) or (
            [alias] if alias else [f"GFLOW_CLI_{name.upper()}"]
        )
        for key in keys:
            sample = SAMPLES.get(str(key)) or _sample(field.annotation, field.default)
            rows.append((str(key), name, sample))
    known = {row[0] for row in rows}
    rows.extend((key, "", "spike1726sample") for key in READ_SITES if key not in known)
    return rows


def _clean_env(home: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GFLOW_", "FLOW_"))}
    env["GFLOW_CLI_HOME"] = str(home)
    env["GFLOW_CLI_UPDATE_CHECK"] = "false"
    env["PYTHONUTF8"] = "1"
    return env


def _probe(cwd: Path, env: dict[str, str], key: str, field: str) -> dict[str, object]:
    proc = subprocess.run(  # noqa: S603 — fixed interpreter and a literal probe
        [sys.executable, "-c", _PROBE, key, field],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    for line in proc.stdout.splitlines():
        if line.startswith("PROBE "):
            return json.loads(line[6:])
    return {"error": (proc.stderr or proc.stdout)[-400:]}


def arm_keys(root: Path) -> None:
    for key, field, sample in _registry():
        case = root / key
        home = case / "home"
        cwd = case / "cwd"
        home.mkdir(parents=True)
        cwd.mkdir()
        (cwd / ".env").write_text(f"{key}={sample}\n", encoding="utf-8")
        env = _clean_env(home)
        if key in ("GFLOW_CLI_HOME", "GFLOW_CLI_UPDATE_CHECK"):
            env.pop(key)
        seen = _probe(cwd, env, key, field)
        reached = str(seen.get("settings")).lower() == sample.lower()
        print(
            json.dumps(
                {
                    "arm": "KEY",
                    "key": key,
                    "field": field,
                    "sample": sample,
                    "settings_reached": reached,
                    **seen,
                }
            )
        )


def arm_precedence(root: Path) -> None:
    key, field = "GFLOW_CLI_MAX_CREDITS", "max_credits"
    home = root / "prec" / "home"
    cwd = root / "prec" / "cwd"
    home.mkdir(parents=True)
    cwd.mkdir()
    (home / ".env").write_text(f"{key}=3\n", encoding="utf-8")
    (cwd / ".env").write_text(f"{key}=2\n", encoding="utf-8")
    env = _clean_env(home)
    env[key] = "1"
    order = [_probe(cwd, env, key, field).get("settings")]
    env.pop(key)
    order.append(_probe(cwd, env, key, field).get("settings"))
    (cwd / ".env").unlink()
    order.append(_probe(cwd, env, key, field).get("settings"))
    (home / ".env").unlink()
    order.append(_probe(cwd, env, key, field).get("settings"))
    print(json.dumps({"arm": "PREC", "env,./.env,home,default": order}))


def arm_home(root: Path) -> None:
    probe = textwrap.dedent(
        """
        import json
        from gflow_cli.config import get_settings
        s = get_settings()
        print("PROBE " + json.dumps({"home": str(s.home), "max_credits": s.max_credits}))
        """
    )
    real_home = root / "home" / "real"
    other_home = root / "home" / "other"
    cwd = root / "home" / "cwd"
    for d in (real_home, other_home, cwd):
        d.mkdir(parents=True)
    (other_home / ".env").write_text("GFLOW_CLI_MAX_CREDITS=9\n", encoding="utf-8")
    env = {k: v for k, v in _clean_env(real_home).items() if k != "GFLOW_CLI_HOME"}
    results = {}
    (cwd / ".env").write_text(f"GFLOW_CLI_HOME={other_home}\n", encoding="utf-8")
    results["cwd_env_relocates"] = _run(probe, cwd, env)
    (cwd / ".env").unlink()
    env["GFLOW_CLI_HOME"] = str(real_home)
    (real_home / ".env").write_text(f"GFLOW_CLI_HOME={other_home}\n", encoding="utf-8")
    results["home_env_relocates"] = _run(probe, cwd, env)
    print(json.dumps({"arm": "HOME", **results}))


def _run(code: str, cwd: Path, env: dict[str, str]) -> object:
    proc = subprocess.run(  # noqa: S603 — fixed interpreter and a literal probe
        [sys.executable, "-c", code], cwd=cwd, env=env, capture_output=True, text=True, check=False
    )
    for line in proc.stdout.splitlines():
        if line.startswith("PROBE "):
            return json.loads(line[6:])
    return {"error": proc.stderr[-400:]}


def arm_profile(root: Path) -> None:
    """``resolve_profile(None)`` with the key in ``./.env`` only, then in the environment."""
    probe = textwrap.dedent(
        """
        import json
        from gflow_cli.profile_store import resolve_profile
        try:
            got = resolve_profile(None)
        except Exception as exc:
            got = type(exc).__name__
        print("PROBE " + json.dumps({"resolve_profile": got}))
        """
    )
    home = root / "profile" / "home"
    cwd = root / "profile" / "cwd"
    home.mkdir(parents=True)
    cwd.mkdir()
    (cwd / ".env").write_text("GFLOW_CLI_PROFILE=spikeprofile\n", encoding="utf-8")
    env = _clean_env(home)
    dotenv_only = _run(probe, cwd, env)
    env["GFLOW_CLI_PROFILE"] = "spikeprofile"
    environment = _run(probe, cwd, env)
    print(json.dumps({"arm": "PROFILE", "dotenv_only": dotenv_only, "environment": environment}))


def arm_boot(root: Path) -> None:
    """Does an invalid value in ``./.env`` stop every command before it runs?"""
    home = root / "boot" / "home"
    cwd = root / "boot" / "cwd"
    home.mkdir(parents=True)
    cwd.mkdir()
    (cwd / ".env").write_text("GFLOW_CLI_MAX_CREDITS=-1\n", encoding="utf-8")
    gflow = Path(sys.executable).with_name("gflow" + (".exe" if os.name == "nt" else ""))
    codes = {}
    for args in (["--version"], ["--help"], ["docs"], ["capabilities", "--json"]):
        proc = subprocess.run(  # noqa: S603 — this checkout's console script
            [str(gflow), *args],
            cwd=cwd,
            env=_clean_env(home),
            capture_output=True,
            text=True,
            check=False,
        )
        codes[" ".join(args)] = proc.returncode
    print(json.dumps({"arm": "BOOT", "invalid ./.env value -> exit code": codes}))


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="gflow-spike-1726-") as tmp:
        root = Path(tmp)
        arm_keys(root)
        arm_precedence(root)
        arm_home(root)
        arm_profile(root)
        arm_boot(root)


if __name__ == "__main__":
    main()
