"""`gflow mcp setup` — MCP client-config generator (issue #475).

docs/MCP.md has promised this command since the stub shipped; it now writes
(or non-destructively merges) the gflow server entry into the target client's
config file, with a backup of any pre-existing file.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from gflow_cli.cli import main
from gflow_cli.errors import ConfigurationError
from gflow_cli.mcp import setup as setup_mod

_ANSI_SGR = re.compile(r"\x1b\[[0-9;]*m")
_DESKTOP = ["mcp", "setup", "--target", "claude-desktop"]
_REAL_GFLOW_COMMAND = setup_mod.gflow_command


@pytest.fixture(autouse=True)
def _bare_gflow_command(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the written command independent of the machine running the tests."""
    monkeypatch.setattr(setup_mod, "gflow_command", lambda: "gflow")


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """An empty user home, so no test reads or writes a real client config."""
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(setup_mod, "sys", SimpleNamespace(platform="linux"))
    for name in ("XDG_CONFIG_HOME", "CODEX_HOME", "CLAUDE_CONFIG_DIR", "LOCALAPPDATA"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(setup_mod.shutil, "which", lambda _name: None)
    return tmp_path


def _plain(output: str) -> str:
    """Strip ANSI and collapse Rich's line wrapping so substring asserts hold.

    Same helper as ``tests/cli/test_cli_video_chain.py`` — a ``FORCE_COLOR``
    environment leaks SGR codes into otherwise plain text (memory
    ``force-color-breaks-cli-tests``), and Rich soft-wraps at the console width.
    """
    return " ".join(_ANSI_SGR.sub("", output).split())


class TestConfigPathFor:
    def test_claude_desktop_windows(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(setup_mod, "sys", SimpleNamespace(platform="win32"))
        monkeypatch.delenv("LOCALAPPDATA", raising=False)
        monkeypatch.setenv("APPDATA", str(Path("C:/u/AppData/Roaming")))
        expected = Path("C:/u/AppData/Roaming") / "Claude" / "claude_desktop_config.json"
        assert setup_mod.config_path_for("claude-desktop") == expected

    def test_claude_desktop_windows_prefers_store_claude_data_config(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """The Microsoft Store build reads Claude-Data even if %APPDATA%\\Claude exists."""
        monkeypatch.setattr(setup_mod, "sys", SimpleNamespace(platform="win32"))
        roaming = tmp_path / "Roaming"
        local = tmp_path / "Local"
        classic = roaming / "Claude" / "claude_desktop_config.json"
        classic.parent.mkdir(parents=True)
        classic.write_text("{}", encoding="utf-8")
        store = local / "Claude-Data" / "claude_pzs8sxrjxfjjc" / "claude_desktop_config.json"
        store.parent.mkdir(parents=True)
        store.write_text("{}", encoding="utf-8")
        monkeypatch.setenv("APPDATA", str(roaming))
        monkeypatch.setenv("LOCALAPPDATA", str(local))
        assert setup_mod.config_path_for("claude-desktop") == store

    def test_claude_desktop_windows_finds_store_config_without_appdata(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(setup_mod, "sys", SimpleNamespace(platform="win32"))
        local = tmp_path / "Local"
        store = local / "Claude-Data" / "claude_pzs8sxrjxfjjc" / "claude_desktop_config.json"
        store.parent.mkdir(parents=True)
        store.write_text("{}", encoding="utf-8")
        monkeypatch.delenv("APPDATA", raising=False)
        monkeypatch.setenv("LOCALAPPDATA", str(local))
        assert setup_mod.config_path_for("claude-desktop") == store

    def test_claude_desktop_windows_picks_first_claude_data_config_case_insensitively(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(setup_mod, "sys", SimpleNamespace(platform="win32"))
        local = tmp_path / "Local"
        (local / "Claude-Data" / "Cache").mkdir(parents=True)  # not a package folder
        for name in ("Claude_bbbbbbbbbbbbb", "claude_aaaaaaaaaaaaa"):
            cfg = local / "Claude-Data" / name / "claude_desktop_config.json"
            cfg.parent.mkdir(parents=True)
            cfg.write_text("{}", encoding="utf-8")
        monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
        monkeypatch.setenv("LOCALAPPDATA", str(local))
        expected = local / "Claude-Data" / "claude_aaaaaaaaaaaaa" / "claude_desktop_config.json"
        assert setup_mod.config_path_for("claude-desktop") == expected

    def test_claude_desktop_windows_ignores_empty_claude_data(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(setup_mod, "sys", SimpleNamespace(platform="win32"))
        roaming = tmp_path / "Roaming"
        local = tmp_path / "Local"
        (local / "Claude-Data").mkdir(parents=True)
        monkeypatch.setenv("APPDATA", str(roaming))
        monkeypatch.setenv("LOCALAPPDATA", str(local))
        expected = roaming / "Claude" / "claude_desktop_config.json"
        assert setup_mod.config_path_for("claude-desktop") == expected

    def test_claude_desktop_windows_uses_the_lone_store_folder_when_no_config_exists_yet(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(setup_mod, "sys", SimpleNamespace(platform="win32"))
        local = tmp_path / "Local"
        only = local / "Claude-Data" / "claude_pzs8sxrjxfjjc"
        only.mkdir(parents=True)
        monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
        monkeypatch.setenv("LOCALAPPDATA", str(local))
        assert setup_mod.config_path_for("claude-desktop") == only / "claude_desktop_config.json"

    def test_claude_desktop_windows_does_not_guess_among_several_store_folders(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(setup_mod, "sys", SimpleNamespace(platform="win32"))
        local = tmp_path / "Local"
        (local / "Claude-Data" / "claude_aaaaaaaaaaaaa").mkdir(parents=True)
        (local / "Claude-Data" / "claude_bbbbbbbbbbbbb").mkdir(parents=True)
        monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
        monkeypatch.setenv("LOCALAPPDATA", str(local))
        expected = tmp_path / "Roaming" / "Claude" / "claude_desktop_config.json"
        assert setup_mod.config_path_for("claude-desktop") == expected

    def test_claude_desktop_windows_ignores_folders_that_are_not_a_package(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(setup_mod, "sys", SimpleNamespace(platform="win32"))
        local = tmp_path / "Local"
        (local / "Claude-Data" / "Cache").mkdir(parents=True)
        package = local / "Claude-Data" / "claude_pzs8sxrjxfjjc"
        package.mkdir(parents=True)
        monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
        monkeypatch.setenv("LOCALAPPDATA", str(local))
        assert setup_mod.config_path_for("claude-desktop") == package / "claude_desktop_config.json"

    def test_claude_desktop_windows_only_non_package_folders_use_the_classic_path(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(setup_mod, "sys", SimpleNamespace(platform="win32"))
        local = tmp_path / "Local"
        (local / "Claude-Data" / "Cache").mkdir(parents=True)
        monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
        monkeypatch.setenv("LOCALAPPDATA", str(local))
        expected = tmp_path / "Roaming" / "Claude" / "claude_desktop_config.json"
        assert setup_mod.config_path_for("claude-desktop") == expected

    def test_claude_desktop_windows_store_folder_wins_over_an_older_classic_config(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """An earlier setup wrote the classic file; the Store build never reads it."""
        monkeypatch.setattr(setup_mod, "sys", SimpleNamespace(platform="win32"))
        roaming = tmp_path / "Roaming"
        local = tmp_path / "Local"
        (local / "Claude-Data" / "claude_pzs8sxrjxfjjc").mkdir(parents=True)
        classic = roaming / "Claude" / "claude_desktop_config.json"
        classic.parent.mkdir(parents=True)
        classic.write_text("{}", encoding="utf-8")
        monkeypatch.setenv("APPDATA", str(roaming))
        monkeypatch.setenv("LOCALAPPDATA", str(local))
        store = local / "Claude-Data" / "claude_pzs8sxrjxfjjc" / "claude_desktop_config.json"
        assert setup_mod.config_path_for("claude-desktop") == store

    def test_claude_desktop_windows_without_claude_data_uses_the_classic_path(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(setup_mod, "sys", SimpleNamespace(platform="win32"))
        monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))  # no Claude-Data inside
        expected = tmp_path / "Roaming" / "Claude" / "claude_desktop_config.json"
        assert setup_mod.config_path_for("claude-desktop") == expected

    def test_claude_desktop_windows_unreadable_store_folder_falls_back_to_classic(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(setup_mod, "sys", SimpleNamespace(platform="win32"))
        local = tmp_path / "Local"
        (local / "Claude-Data" / "claude_pzs8sxrjxfjjc").mkdir(parents=True)
        monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
        monkeypatch.setenv("LOCALAPPDATA", str(local))

        def _denied(self: Path) -> bool:
            raise PermissionError(13, "denied")

        monkeypatch.setattr(Path, "is_file", _denied)
        expected = tmp_path / "Roaming" / "Claude" / "claude_desktop_config.json"
        assert setup_mod.config_path_for("claude-desktop") == expected

    def test_claude_desktop_macos(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setattr(setup_mod, "sys", SimpleNamespace(platform="darwin"))
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
        expected = (
            tmp_path / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
        )
        assert setup_mod.config_path_for("claude-desktop") == expected

    def test_claude_desktop_linux(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setattr(setup_mod, "sys", SimpleNamespace(platform="linux"))
        monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)  # set on GitHub runners
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
        expected = tmp_path / ".config" / "Claude" / "claude_desktop_config.json"
        assert setup_mod.config_path_for("claude-desktop") == expected

    def test_cursor_is_home_dotfile_everywhere(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
        assert setup_mod.config_path_for("cursor") == tmp_path / ".cursor" / "mcp.json"

    def test_vscode_linux(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setattr(setup_mod, "sys", SimpleNamespace(platform="linux"))
        monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
        expected = tmp_path / ".config" / "Code" / "User" / "mcp.json"
        assert setup_mod.config_path_for("vscode") == expected

    def test_linux_honours_xdg_config_home(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """VS Code (Electron) reads $XDG_CONFIG_HOME — writing ~/.config while
        it is set would be a silent no-op (council review)."""
        monkeypatch.setattr(setup_mod, "sys", SimpleNamespace(platform="linux"))
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
        expected = tmp_path / "xdg" / "Code" / "User" / "mcp.json"
        assert setup_mod.config_path_for("vscode") == expected

    def test_windows_without_appdata_raises_configuration_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(setup_mod, "sys", SimpleNamespace(platform="win32"))
        monkeypatch.delenv("APPDATA", raising=False)
        monkeypatch.delenv("LOCALAPPDATA", raising=False)
        with pytest.raises(ConfigurationError):
            setup_mod.config_path_for("claude-desktop")


class TestMergeServerEntry:
    def test_creates_config_from_nothing(self) -> None:
        cfg = json.loads(setup_mod.merge_server_entry(None, target="claude-desktop"))
        assert cfg["mcpServers"]["gflow"] == {"command": "gflow", "args": ["mcp", "run"]}

    def test_preserves_unrelated_keys_and_servers(self) -> None:
        existing = json.dumps({"theme": "dark", "mcpServers": {"other": {"command": "x"}}})
        cfg = json.loads(setup_mod.merge_server_entry(existing, target="claude-desktop"))
        assert cfg["theme"] == "dark"
        assert cfg["mcpServers"]["other"] == {"command": "x"}
        assert cfg["mcpServers"]["gflow"]["command"] == "gflow"

    def test_existing_user_entry_is_never_rewritten(self) -> None:
        """docs/MCP.md's local-clone block uses key 'gflow-cli' with a custom
        `uv --directory` command (+ possibly env) — setup must not clobber it
        or add a duplicate (council review)."""
        custom = {"command": "uv", "args": ["--directory", "/x", "run", "gflow", "mcp", "run"]}
        existing = json.dumps({"mcpServers": {"gflow-cli": custom}})
        assert setup_mod.merge_server_entry(existing, target="claude-desktop") is None

    def test_existing_gflow_key_also_short_circuits(self) -> None:
        existing = json.dumps({"mcpServers": {"gflow": {"command": "custom", "env": {"A": "1"}}}})
        assert setup_mod.merge_server_entry(existing, target="claude-desktop") is None

    def test_vscode_uses_servers_key_and_stdio_type(self) -> None:
        cfg = json.loads(setup_mod.merge_server_entry(None, target="vscode"))
        assert cfg["servers"]["gflow"] == {
            "type": "stdio",
            "command": "gflow",
            "args": ["mcp", "run"],
        }

    def test_invalid_json_raises_configuration_error(self) -> None:
        with pytest.raises(ConfigurationError):
            setup_mod.merge_server_entry("{definitely not json", target="claude-desktop")

    def test_non_object_root_raises_configuration_error(self) -> None:
        with pytest.raises(ConfigurationError):
            setup_mod.merge_server_entry(json.dumps([1, 2]), target="claude-desktop")


class TestApplyAndCli:
    def test_merges_existing_file_and_backs_it_up(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        target_file = tmp_path / "claude_desktop_config.json"
        target_file.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}), "utf-8")
        monkeypatch.setattr(setup_mod, "config_path_for", lambda t: target_file)

        result = CliRunner().invoke(main, _DESKTOP)

        assert result.exit_code == 0, result.output
        cfg = json.loads(target_file.read_text(encoding="utf-8"))
        assert cfg["mcpServers"]["gflow"]["args"] == ["mcp", "run"]
        assert cfg["mcpServers"]["other"] == {"command": "x"}
        backup = target_file.with_name(target_file.name + ".gflow-backup")
        assert json.loads(backup.read_text(encoding="utf-8"))["mcpServers"] == {
            "other": {"command": "x"}
        }
        # Rich soft-wraps long paths in a narrow console — compare unwrapped.
        assert str(target_file) in result.output.replace("\n", "")

    def test_creates_file_and_parents_when_missing(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        target_file = tmp_path / "deep" / "nested" / "mcp.json"
        monkeypatch.setattr(setup_mod, "config_path_for", lambda t: target_file)

        result = CliRunner().invoke(main, ["mcp", "setup", "--target", "cursor"])

        assert result.exit_code == 0, result.output
        assert json.loads(target_file.read_text(encoding="utf-8"))["mcpServers"]["gflow"]
        assert not target_file.with_name(target_file.name + ".gflow-backup").exists()

    def test_second_run_is_a_noop_and_backup_stays_pristine(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """Re-running setup must not rewrite the config NOR overwrite the
        one pristine backup of the user's original file (council review)."""
        target_file = tmp_path / "claude_desktop_config.json"
        original = json.dumps({"mcpServers": {"other": {"command": "x"}}})
        target_file.write_text(original, encoding="utf-8")
        monkeypatch.setattr(setup_mod, "config_path_for", lambda t: target_file)

        first = CliRunner().invoke(main, _DESKTOP)
        assert first.exit_code == 0
        merged_once = target_file.read_text(encoding="utf-8")

        second = CliRunner().invoke(main, _DESKTOP)
        assert second.exit_code == 0
        assert "Already configured" in second.output
        assert target_file.read_text(encoding="utf-8") == merged_once
        backup = target_file.with_name(target_file.name + ".gflow-backup")
        assert backup.read_text(encoding="utf-8") == original  # pristine v1

    def test_bom_config_is_accepted(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        """PowerShell's UTF8 encoding writes a BOM — that is not corruption."""
        target_file = tmp_path / "claude_desktop_config.json"
        target_file.write_bytes(b'\xef\xbb\xbf{"mcpServers": {}}')
        monkeypatch.setattr(setup_mod, "config_path_for", lambda t: target_file)

        result = CliRunner().invoke(main, _DESKTOP)

        assert result.exit_code == 0, result.output
        cfg = json.loads(target_file.read_text(encoding="utf-8"))
        assert cfg["mcpServers"]["gflow"]["command"] == "gflow"

    def test_backup_is_byte_identical_including_bom_and_crlf(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        target_file = tmp_path / "claude_desktop_config.json"
        original_bytes = b'\xef\xbb\xbf{\r\n  "mcpServers": {}\r\n}\r\n'
        target_file.write_bytes(original_bytes)
        monkeypatch.setattr(setup_mod, "config_path_for", lambda t: target_file)

        path, changed = setup_mod.apply("claude-desktop")

        assert changed is True
        backup = target_file.with_name(target_file.name + ".gflow-backup")
        assert backup.read_bytes() == original_bytes

    def test_non_utf8_config_exits_11_without_traceback(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        target_file = tmp_path / "claude_desktop_config.json"
        target_file.write_bytes(b'{"caf\xe9": 1}')  # latin-1, invalid UTF-8
        monkeypatch.setattr(setup_mod, "config_path_for", lambda t: target_file)

        result = CliRunner().invoke(main, _DESKTOP)

        assert result.exit_code == 11
        assert "Traceback" not in result.output

    def test_corrupt_config_exits_11_and_leaves_file_untouched(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        target_file = tmp_path / "claude_desktop_config.json"
        target_file.write_text("{broken", encoding="utf-8")
        monkeypatch.setattr(setup_mod, "config_path_for", lambda t: target_file)

        result = CliRunner().invoke(main, _DESKTOP)

        assert result.exit_code == 11
        assert target_file.read_text(encoding="utf-8") == "{broken"
        assert "Traceback" not in result.output

    def test_unreadable_config_exits_11_naming_the_os_error(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """An OSError (locked/read-only config, permissions, disk) exits 11.

        `ConfigurationError` covers "the file parsed wrong"; this arm covers
        "the OS would not let us touch it at all", and it is the only one that
        prints the exception class — that class name is the whole diagnosis for
        a user staring at a config they cannot write.

        A directory standing where the config file should be is a real OSError
        from the real code path (IsADirectoryError on POSIX, PermissionError on
        Windows) — no stubbing, and it works identically on both. The directory
        is named with a lowercase-bracketed run because Rich silently drops
        ``[...]`` it reads as an unparseable style tag: unescaped, the user is
        told to go fix ``claude_desktop_config.json`` when the file on disk is
        ``claude_desktop_config[locked].json``.
        """
        monkeypatch.setenv("COLUMNS", "300")  # no soft wrap inside the path
        target_file = tmp_path / "claude_desktop_config[locked].json"
        target_file.mkdir()  # a directory, not a file
        monkeypatch.setattr(setup_mod, "config_path_for", lambda t: target_file)

        result = CliRunner().invoke(main, _DESKTOP)

        assert result.exit_code == 11, result.output
        plain = _plain(result.output)
        assert "Could not write the client config" in plain
        assert "Error:" in plain  # the OSError class name, e.g. PermissionError
        assert "claude_desktop_config[locked].json" in plain
        assert "Traceback" not in plain


class TestGflowCommand:
    def test_is_the_full_path_of_the_gflow_on_path(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        exe = str(tmp_path / "bin" / "gflow")
        monkeypatch.setattr(setup_mod.shutil, "which", lambda _name: exe)
        assert _REAL_GFLOW_COMMAND() == os.path.abspath(exe)

    def test_falls_back_to_the_bare_name(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(setup_mod.shutil, "which", lambda _name: None)
        assert _REAL_GFLOW_COMMAND() == "gflow"

    @pytest.mark.parametrize("name", ["gflow", "claude"])
    def test_a_program_in_the_current_folder_is_ignored(
        self, monkeypatch: pytest.MonkeyPatch, name: str
    ) -> None:
        """Windows searches the current folder first and returns a relative path."""
        planted = os.path.join(".", f"{name}.cmd")
        monkeypatch.setattr(setup_mod.shutil, "which", lambda _name: planted)
        assert setup_mod._which(name) is None

    def test_a_temporary_uvx_environment_is_refused(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        exe = str(tmp_path / "uv" / "cache" / "archive-v0" / "abc" / "Scripts" / "gflow.exe")
        monkeypatch.setattr(setup_mod.shutil, "which", lambda _name: exe)
        with pytest.raises(ConfigurationError, match="uv tool install"):
            _REAL_GFLOW_COMMAND()

    def test_the_search_goes_on_past_a_current_folder_hit(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        safe = tmp_path / "safe"
        monkeypatch.setenv("PATH", os.pathsep.join([".", str(safe)]))
        monkeypatch.setattr(
            setup_mod.shutil,
            "which",
            lambda cmd: cmd if os.path.dirname(cmd) not in ("", ".") else f".{os.sep}{cmd}",
        )
        assert setup_mod._which("claude") == str(safe / "claude")

    def test_a_path_that_is_not_text_is_refused(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        exe = str(tmp_path / "\udcff" / "gflow")  # a POSIX folder name that is not UTF-8
        monkeypatch.setattr(setup_mod.shutil, "which", lambda _name: exe)
        with pytest.raises(ConfigurationError, match="UTF-8"):
            _REAL_GFLOW_COMMAND()

    def test_is_written_into_the_entry(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(setup_mod, "gflow_command", lambda: "/opt/bin/gflow")
        cfg = json.loads(setup_mod.merge_server_entry(None, target="cursor") or "")
        assert cfg["mcpServers"]["gflow"]["command"] == "/opt/bin/gflow"


class TestCodex:
    def test_path_honours_codex_home(self, monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
        assert setup_mod.config_path_for("codex") == home / ".codex" / "config.toml"
        monkeypatch.setenv("CODEX_HOME", str(home / "other"))
        assert setup_mod.config_path_for("codex") == home / "other" / "config.toml"

    def test_appends_the_table_and_keeps_the_rest(
        self, monkeypatch: pytest.MonkeyPatch, home: Path
    ) -> None:
        command = 'C:\\Users\\Jo "J" O\\gflow.exe'
        monkeypatch.setattr(setup_mod, "gflow_command", lambda: command)
        original = '# mine\nmodel = "x"\n\n[mcp_servers.other]\ncommand = "y"\n'
        path = home / ".codex" / "config.toml"
        path.parent.mkdir()
        path.write_text(original, encoding="utf-8")

        assert setup_mod.apply("codex") == (path, True)

        text = path.read_text(encoding="utf-8")
        assert text.startswith(original.rstrip())
        assert tomllib.loads(text)["mcp_servers"]["gflow"] == {
            "command": command,
            "args": ["mcp", "run"],
            "tool_timeout_sec": 900,
        }
        assert path.with_name("config.toml.gflow-backup").read_text(encoding="utf-8") == original

    @pytest.mark.parametrize("key", ["gflow", "gflow-cli"])
    def test_existing_entry_is_untouched(self, key: str) -> None:
        existing = f'[mcp_servers.{key}]\ncommand = "mine"\n'
        assert setup_mod.merge_server_entry(existing, target="codex") is None

    @pytest.mark.parametrize(
        "existing", ["[broken", "mcp_servers = 1\n", 'mcp_servers = { a = { command = "x" } }\n']
    )
    def test_config_that_cannot_be_appended_to_is_refused(self, existing: str) -> None:
        with pytest.raises(ConfigurationError):
            setup_mod.merge_server_entry(existing, target="codex")

    def test_line_endings_are_kept(self, home: Path) -> None:
        path = home / ".codex" / "config.toml"
        path.parent.mkdir()
        original = b'model = "x"\r\n'
        path.write_bytes(original)

        setup_mod.apply("codex")

        written = path.read_bytes()
        assert written.startswith(original)
        assert written.count(b"\n") == written.count(b"\r\n")

    def test_a_parse_error_names_the_file(self, home: Path) -> None:
        path = home / ".codex" / "config.toml"
        path.parent.mkdir()
        path.write_text("[broken", "utf-8")
        with pytest.raises(ConfigurationError, match="config.toml"):
            setup_mod.apply("codex")

    def test_creates_the_folder_a_dangling_link_points_into(
        self, monkeypatch: pytest.MonkeyPatch, home: Path
    ) -> None:
        link = home / ".codex" / "config.toml"
        target = home / "dotfiles" / "gone" / "config.toml"
        resolve = Path.resolve  # stands in for a symlink, which Windows may not allow
        monkeypatch.setattr(
            Path, "resolve", lambda self, **kw: target if self == link else resolve(self, **kw)
        )

        assert setup_mod.apply("codex") == (link, True)
        assert "mcp_servers.gflow" in target.read_text(encoding="utf-8")

    @pytest.mark.parametrize(
        ("target", "text"),
        [("cursor", '{"x":' + "[" * 100_000), ("codex", "x = " + "[" * 100_000)],
    )
    def test_a_deeply_nested_config_is_refused_like_any_broken_one(
        self, target: str, text: str
    ) -> None:
        with pytest.raises(ConfigurationError):
            setup_mod.merge_server_entry(text, target=target)


class TestClaudeCode:
    @staticmethod
    def _fake_cli(
        monkeypatch: pytest.MonkeyPatch, *, returncode: int = 0, stderr: str = ""
    ) -> list[list[str]]:
        calls: list[list[str]] = []

        def run(args: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
            calls.append(args)
            return subprocess.CompletedProcess(args, returncode, "", stderr)

        monkeypatch.setattr(setup_mod.shutil, "which", lambda name: os.path.abspath(f"/bin/{name}"))
        monkeypatch.setattr(setup_mod.subprocess, "run", run)
        return calls

    def test_path_honours_claude_config_dir(
        self, monkeypatch: pytest.MonkeyPatch, home: Path
    ) -> None:
        assert setup_mod.config_path_for("claude-code") == home / ".claude.json"
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / "work"))
        assert setup_mod.config_path_for("claude-code") == home / "work" / ".claude.json"

    def test_registers_through_the_claude_cli(
        self, monkeypatch: pytest.MonkeyPatch, home: Path
    ) -> None:
        calls = self._fake_cli(monkeypatch)
        assert setup_mod.apply("claude-code") == (home / ".claude.json", True)
        assert calls == [
            [
                os.path.abspath("/bin/claude"),
                "mcp",
                "add",
                "--scope",
                "user",
                "gflow",
                "--",
                "gflow",
                "mcp",
                "run",
            ]
        ]

    def test_existing_user_entry_is_untouched(
        self, monkeypatch: pytest.MonkeyPatch, home: Path
    ) -> None:
        calls = self._fake_cli(monkeypatch)
        (home / ".claude.json").write_text('{"mcpServers": {"gflow-cli": {}}}', "utf-8")
        assert setup_mod.apply("claude-code") == (home / ".claude.json", False)
        assert calls == []

    def test_enabled_plugin_counts_as_configured(
        self, monkeypatch: pytest.MonkeyPatch, home: Path
    ) -> None:
        """A second gflow server beside the plugin's would duplicate every tool."""
        calls = self._fake_cli(monkeypatch)
        settings = home / ".claude" / "settings.json"
        settings.parent.mkdir()
        settings.write_text('{"enabledPlugins": {"gflow@gflow-cli": true}}', "utf-8")
        assert setup_mod.apply("claude-code") == (settings, False)
        assert calls == []
        result = CliRunner().invoke(main, ["mcp", "setup", "--target", "claude-code"])
        assert "plugin already provides" in _plain(result.output)

    def test_a_batch_shim_is_not_given_a_path_cmd_would_split(
        self, monkeypatch: pytest.MonkeyPatch, home: Path
    ) -> None:
        calls = self._fake_cli(monkeypatch)
        monkeypatch.setattr(
            setup_mod.shutil, "which", lambda name: os.path.abspath(f"/bin/{name}.CMD")
        )
        monkeypatch.setattr(setup_mod, "gflow_command", lambda: "C:/R&D/gflow.exe")
        with pytest.raises(ConfigurationError, match="by hand"):
            setup_mod.apply("claude-code")
        assert calls == []

    def test_missing_cli_is_an_error(self, home: Path) -> None:
        with pytest.raises(ConfigurationError, match="claude"):
            setup_mod.apply("claude-code")

    def test_cli_failure_is_an_error(self, monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
        self._fake_cli(monkeypatch, returncode=1, stderr="boom")
        with pytest.raises(ConfigurationError, match="boom"):
            setup_mod.apply("claude-code")


class TestDetect:
    def test_nothing_installed(self, home: Path) -> None:
        assert setup_mod.detect() == []
        result = CliRunner().invoke(main, ["mcp", "setup"])
        assert result.exit_code == 11, result.output
        assert "No supported MCP client" in _plain(result.output)

    def test_an_unlocatable_config_is_skipped(
        self, monkeypatch: pytest.MonkeyPatch, home: Path
    ) -> None:
        monkeypatch.setattr(setup_mod, "sys", SimpleNamespace(platform="win32"))
        monkeypatch.delenv("APPDATA", raising=False)
        (home / ".cursor").mkdir()
        assert setup_mod.detect() == ["cursor"]

    def test_finds_each_client(self, monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
        for folder in (".config/Claude", ".cursor", ".config/Code/User", ".codex"):
            (home / folder).mkdir(parents=True)
        monkeypatch.setattr(setup_mod.shutil, "which", lambda name: os.path.abspath(f"/bin/{name}"))
        assert setup_mod.detect() == list(setup_mod.TARGETS)

    def test_no_target_configures_every_detected_client(self, home: Path) -> None:
        for folder in (".cursor", ".codex"):
            (home / folder).mkdir()

        result = CliRunner().invoke(main, ["mcp", "setup"])

        assert result.exit_code == 0, result.output
        assert (home / ".cursor" / "mcp.json").is_file()
        assert (home / ".codex" / "config.toml").is_file()
        assert not (home / ".config").exists()

    def test_one_broken_config_does_not_stop_the_others(self, home: Path) -> None:
        for folder in (".cursor", ".codex"):
            (home / folder).mkdir()
        (home / ".cursor" / "mcp.json").write_text("{broken", "utf-8")

        result = CliRunner().invoke(main, ["mcp", "setup"])

        assert result.exit_code == 11, result.output
        assert (home / ".codex" / "config.toml").is_file()

    def test_windows_store_claude_desktop_detected_and_written(
        self, monkeypatch: pytest.MonkeyPatch, home: Path
    ) -> None:
        monkeypatch.setattr(setup_mod, "sys", SimpleNamespace(platform="win32"))
        roaming = home / "Roaming"
        local = home / "Local"
        store = local / "Claude-Data" / "claude_pzs8sxrjxfjjc" / "claude_desktop_config.json"
        store.parent.mkdir(parents=True)
        store.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}), encoding="utf-8")
        monkeypatch.setenv("APPDATA", str(roaming))
        monkeypatch.setenv("LOCALAPPDATA", str(local))

        assert setup_mod.detect() == ["claude-desktop"]

        result = CliRunner().invoke(main, ["mcp", "setup"])

        assert result.exit_code == 0, result.output
        cfg = json.loads(store.read_text(encoding="utf-8"))
        assert cfg["mcpServers"]["gflow"] == {"command": "gflow", "args": ["mcp", "run"]}
        assert cfg["mcpServers"]["other"] == {"command": "x"}
        assert not (roaming / "Claude").exists()

    def test_windows_store_claude_desktop_detected_on_first_run(
        self, monkeypatch: pytest.MonkeyPatch, home: Path
    ) -> None:
        monkeypatch.setattr(setup_mod, "sys", SimpleNamespace(platform="win32"))
        roaming = home / "Roaming"
        local = home / "Local"
        store_dir = local / "Claude-Data" / "claude_pzs8sxrjxfjjc"
        store_dir.mkdir(parents=True)
        monkeypatch.setenv("APPDATA", str(roaming))
        monkeypatch.setenv("LOCALAPPDATA", str(local))

        assert setup_mod.detect() == ["claude-desktop"]

        result = CliRunner().invoke(main, ["mcp", "setup"])

        assert result.exit_code == 0, result.output
        cfg = json.loads((store_dir / "claude_desktop_config.json").read_text(encoding="utf-8"))
        assert cfg["mcpServers"]["gflow"] == {"command": "gflow", "args": ["mcp", "run"]}
        assert not (roaming / "Claude").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes and symlinks")
class TestApplyKeepsTheFile:
    def test_mode_and_symlink_survive(self, home: Path) -> None:
        real = home / "dotfiles" / "config.toml"
        real.parent.mkdir()
        real.write_text('model = "x"\n', "utf-8")
        real.chmod(0o600)
        link = home / ".codex" / "config.toml"
        link.parent.mkdir()
        link.symlink_to(real)

        setup_mod.apply("codex")

        assert link.is_symlink()
        assert "mcp_servers.gflow" in real.read_text(encoding="utf-8")
        assert real.stat().st_mode & 0o777 == 0o600

    def test_read_only_config_is_still_updated(self, home: Path) -> None:
        path = home / ".cursor" / "mcp.json"
        path.parent.mkdir()
        path.write_text("{}", "utf-8")
        path.chmod(0o400)

        assert setup_mod.apply("cursor") == (path, True)
        assert path.stat().st_mode & 0o777 == 0o400
