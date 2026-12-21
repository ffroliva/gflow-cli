"""`gflow mcp setup` — write the gflow server entry into an MCP client config.

Non-destructive by construction (issue #475): existing config content is
merged (Codex: appended), never replaced; a pre-existing gflow/gflow-cli entry — however the
user wrote it (e.g. docs/MCP.md's local-clone `uv --directory` variant) — is
left entirely untouched; a pre-existing file is backed up once (the first
backup stays pristine); writes are atomic (tmp + os.replace); a corrupt
config fails loud (ConfigurationError, exit 11) and is never touched.
Claude Code is the exception to the file write: ~/.claude.json is live state that
running sessions rewrite, so it is read here and changed only by `claude mcp add`.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any, cast

from gflow_cli.errors import ConfigurationError

#: Every ``--target`` value, in the order detection reports them.
TARGETS = ("claude-desktop", "cursor", "vscode", "codex", "claude-code")

_ARGS = ["mcp", "run"]

#: Codex ends a tool call after 60 s by default; video generation takes longer.
_CODEX_TOOL_TIMEOUT_SEC = 900

#: Keys treated as "already ours" — docs/MCP.md's manual blocks use
#: ``gflow-cli``; an existing entry under either key is preserved as-is.
_OUR_KEYS = ("gflow", "gflow-cli")

_CLAUDE_DESKTOP_CONFIG = "claude_desktop_config.json"

#: target -> (root key, needs stdio type marker)
_TARGET_SHAPE: dict[str, tuple[str, bool]] = {
    "claude-desktop": ("mcpServers", False),
    "cursor": ("mcpServers", False),
    "vscode": ("servers", True),
}


def _which(name: str) -> str | None:
    """``shutil.which`` without the current folder, where a planted program could sit."""
    found = shutil.which(name)
    # Windows searches the current folder first and reports that hit as a relative path.
    if not found or os.path.isabs(found):
        return found
    here = Path.cwd()
    hits = (
        shutil.which(os.path.join(folder, name))
        for folder in os.get_exec_path()
        if os.path.isabs(folder) and Path(folder) != here
    )
    return next((hit for hit in hits if hit and os.path.isabs(hit)), None)


def gflow_command() -> str:
    """The command to write: the full path, as desktop apps often lack the shell's PATH."""
    found = _which("gflow")
    if not found:
        return "gflow"
    if "archive-v0" in Path(found).parts:  # uv's cache: `uv cache clean` deletes it
        msg = "gflow is running from a temporary uvx environment; run `uv tool install gflow-cli`."
        raise ConfigurationError(msg)
    try:
        found.encode("utf-8")
    except UnicodeEncodeError as exc:
        msg = "The path to gflow is not valid UTF-8, so no client config can hold it."
        raise ConfigurationError(msg) from exc
    # Not resolve()d: the uv/pipx shim must stay a shim so upgrades keep working.
    return found


def _app_config_root() -> Path:
    """Per-OS root for application config files."""
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if not appdata:
            msg = "APPDATA is not set — cannot locate the client config directory."
            raise ConfigurationError(msg)
        return Path(appdata)
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def _subdirs(parent: Path) -> list[Path]:
    """Direct child directories of ``parent``, sorted case-insensitively."""
    try:
        children = [child for child in parent.iterdir() if child.is_dir()]
    except OSError:
        return []
    return sorted(children, key=lambda p: p.name.casefold())


def _windows_store_claude_dirs(local_root: Path) -> tuple[list[Path], list[Path]]:
    """Candidate Microsoft Store / MSIX Claude Desktop config folders.

    Current Store builds store the config under ``%LOCALAPPDATA%\\Claude-Data\\<pkg>\\``;
    older MSIX builds virtualize it under
    ``%LOCALAPPDATA%\\Packages\\Claude_*\\LocalCache\\Roaming\\Claude\\``.
    """
    data_dirs = _subdirs(local_root / "Claude-Data")
    msix_dirs = [
        roaming
        for pkg in _subdirs(local_root / "Packages")
        if pkg.name.lower().startswith("claude_")
        and (roaming := pkg / "LocalCache" / "Roaming" / "Claude").is_dir()
    ]
    return data_dirs, msix_dirs


def _claude_desktop_windows_config() -> Path:
    """Locate Claude Desktop's config on Windows, preferring a Microsoft Store install."""
    local = os.environ.get("LOCALAPPDATA")
    if local:
        data_dirs, msix_dirs = _windows_store_claude_dirs(Path(local))
        # An existing Store config wins over %APPDATA%\Claude, which an earlier setup
        # run may have written while the Store build ignores it.
        for folder in (*data_dirs, *msix_dirs):
            candidate = folder / _CLAUDE_DESKTOP_CONFIG
            if candidate.is_file():
                return candidate
        appdata = os.environ.get("APPDATA")
        classic = Path(appdata) / "Claude" / _CLAUDE_DESKTOP_CONFIG if appdata else None
        if classic and classic.is_file():
            return classic
        for folder in (*data_dirs, *msix_dirs):
            if folder in msix_dirs or folder.name.lower().startswith("claude_"):
                return folder / _CLAUDE_DESKTOP_CONFIG
    return _app_config_root() / "Claude" / _CLAUDE_DESKTOP_CONFIG


def config_path_for(target: str) -> Path:
    """The target client's MCP config file location on this OS."""
    if target == "claude-desktop":
        if sys.platform == "win32":
            return _claude_desktop_windows_config()
        return _app_config_root() / "Claude" / _CLAUDE_DESKTOP_CONFIG
    if target == "cursor":
        # Cursor uses a home dotfile on every OS.
        return Path.home() / ".cursor" / "mcp.json"
    if target == "vscode":
        return _app_config_root() / "Code" / "User" / "mcp.json"
    if target == "codex":
        return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "config.toml"
    if target == "claude-code":
        return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home()) / ".claude.json"
    msg = f"Unknown MCP setup target: {target!r}"
    raise ConfigurationError(msg)


def detect() -> list[str]:
    """Targets whose client is present: its config folder, or the ``claude`` command."""
    found: list[str] = []
    for target in TARGETS:
        if target == "claude-code":
            if _which("claude"):
                found.append(target)
            continue
        try:
            folder = config_path_for(target).parent
        except ConfigurationError:  # no APPDATA: the other clients can still be configured
            continue
        if folder.is_dir():
            found.append(target)
    return found


def _json_object(text: str | None, *, hint: str = "") -> dict[str, Any]:
    """Parse ``text`` as a JSON object; None or blank is an empty one."""
    if text is None or not text.strip():
        return {}
    try:
        parsed: Any = json.loads(text)
    except (ValueError, RecursionError) as exc:  # the latter: absurdly deep nesting
        msg = f"Existing config is not valid JSON: {exc}.{hint}"
        raise ConfigurationError(msg) from exc
    if not isinstance(parsed, dict):
        msg = "Existing config root is not a JSON object."
        raise ConfigurationError(msg)
    return cast("dict[str, Any]", parsed)


def _servers(config: dict[str, Any], key: str) -> dict[str, Any]:
    servers = config.setdefault(key, {})
    if not isinstance(servers, dict):
        msg = f"Existing config {key!r} is not an object."
        raise ConfigurationError(msg)
    return cast("dict[str, Any]", servers)


def _merge_codex(existing_text: str) -> str | None:
    """Append the server table to a Codex config, leaving every existing byte of text."""
    try:
        config = tomllib.loads(existing_text)
    except (tomllib.TOMLDecodeError, RecursionError) as exc:
        msg = f"Existing config is not valid TOML: {exc}."
        raise ConfigurationError(msg) from exc
    if any(k in _servers(config, "mcp_servers") for k in _OUR_KEYS):
        return None
    # A JSON string is a valid TOML basic string.
    block = (
        "[mcp_servers.gflow]\n"
        f"command = {json.dumps(gflow_command(), ensure_ascii=False)}\n"
        f"args = {json.dumps(_ARGS)}\n"
        f"tool_timeout_sec = {_CODEX_TOOL_TIMEOUT_SEC}\n"
    )
    eol = "\r\n" if "\r\n" in existing_text else "\n"
    head = existing_text.rstrip()
    block = block.replace("\n", eol)
    merged = f"{head}{eol}{eol}{block}" if head else block
    try:
        tomllib.loads(merged)
    except tomllib.TOMLDecodeError as exc:  # e.g. an inline `mcp_servers = {...}` table
        msg = f"Cannot add a table to the existing config: {exc}. Add the server manually."
        raise ConfigurationError(msg) from exc
    return merged


def merge_server_entry(existing_text: str | None, *, target: str) -> str | None:
    """Merge the gflow server entry into ``existing_text`` (None = new file).

    Returns the new document (TOML for codex, else JSON), or ``None`` when the
    config already has a gflow/gflow-cli entry — the user's own entry (command,
    args, env) is never rewritten. Raises ConfigurationError on a config it
    cannot parse so the caller never clobbers it.
    """
    if target == "codex":
        return _merge_codex(existing_text or "")
    root_key, stdio_type = _TARGET_SHAPE[target]
    hint = (
        " VS Code configs may contain comments/trailing commas (JSONC), "
        "which gflow cannot safely edit — add the server entry manually "
        "(see docs/MCP.md § Setup Instructions)."
        if target == "vscode"
        else ""
    )
    config = _json_object(existing_text, hint=hint)
    servers = _servers(config, root_key)
    if any(k in servers for k in _OUR_KEYS):
        return None
    entry: dict[str, Any] = {"command": gflow_command(), "args": list(_ARGS)}
    servers["gflow"] = {"type": "stdio", **entry} if stdio_type else entry
    return json.dumps(config, indent=2) + "\n"


def _read(path: Path) -> str | None:
    if not path.exists():
        return None
    try:
        # utf-8-sig: tolerate the BOM PowerShell's UTF8 encoding writes.
        return path.read_bytes().decode("utf-8-sig")  # line endings as stored
    except UnicodeDecodeError as exc:
        msg = f"Existing config is not UTF-8 encoded: {exc}"
        raise ConfigurationError(msg) from exc


def _load(path: Path) -> dict[str, Any]:
    """The JSON object in ``path``; an error names the file, as two are read here."""
    try:
        return _json_object(_read(path))
    except ConfigurationError as exc:
        msg = f"{path}: {exc.detail}"
        raise ConfigurationError(msg) from exc


def _apply_claude_code() -> tuple[Path, bool]:
    """Register at user scope through the ``claude`` command, unless already there."""
    path = config_path_for("claude-code")
    if any(k in _servers(_load(path), "mcpServers") for k in _OUR_KEYS):
        return path, False
    # The plugin brings its own gflow server; a second one would duplicate every tool.
    config_dir = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    settings = config_dir / "settings.json"
    plugins = _load(settings).get("enabledPlugins")
    if isinstance(plugins, dict) and cast("dict[str, Any]", plugins).get("gflow@gflow-cli"):
        return settings, False
    claude = _which("claude")
    if not claude:
        msg = "The `claude` command is not on PATH; install Claude Code first."
        raise ConfigurationError(msg)
    gflow = gflow_command()
    # An npm `claude.cmd` runs through cmd.exe, which re-reads these characters.
    if claude.lower().endswith((".cmd", ".bat")) and set(gflow) & set("&^%<>|"):
        msg = f"claude.cmd cannot take this path safely; add the server by hand: {gflow}"
        raise ConfigurationError(msg)
    command = [claude, "mcp", "add", "--scope", "user", "gflow", "--", gflow, *_ARGS]
    try:
        done = subprocess.run(  # noqa: S603 — fixed argv, no shell
            command,
            capture_output=True,
            stdin=subprocess.DEVNULL,  # a prompt must fail, not hang
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        msg = "`claude mcp add` did not finish within 60 seconds."
        raise ConfigurationError(msg) from exc
    if done.returncode:
        msg = f"`claude mcp add` failed: {(done.stderr or done.stdout).strip()}"
        raise ConfigurationError(msg)
    return path, True


def apply(target: str) -> tuple[Path, bool]:
    """Ensure the server entry exists in the target's config.

    Returns ``(path, changed)`` — ``changed`` is False when an entry already
    existed and nothing was written. On the first write over a pre-existing
    file, a one-time pristine copy is kept as ``<name>.gflow-backup`` (never
    overwritten by later runs). The write itself is atomic (tmp +
    ``os.replace``) so a crash can never truncate the client's config.
    """
    if target == "claude-code":
        return _apply_claude_code()
    path = config_path_for(target)
    try:
        existing = _read(path)
        merged = merge_server_entry(existing, target=target)
    except ConfigurationError as exc:
        msg = f"{path}: {exc.detail}"
        raise ConfigurationError(msg) from exc
    if merged is None:
        return path, False
    if existing is not None:
        backup = path.with_name(path.name + ".gflow-backup")
        if not backup.exists():  # the FIRST backup is the pristine one — keep it
            shutil.copy2(path, backup)
    real = path.resolve()  # replace a symlink's target, not the link
    real.parent.mkdir(parents=True, exist_ok=True)
    tmp = real.with_name(real.name + ".gflow-tmp")
    tmp.touch(mode=0o600)
    # Codex text is appended to, so its line endings pass through untranslated.
    tmp.write_text(merged, encoding="utf-8", newline="" if target == "codex" else None)
    if existing is not None:
        shutil.copymode(real, tmp)  # client configs can hold tokens; never widen access
    os.replace(tmp, real)
    return path, True
