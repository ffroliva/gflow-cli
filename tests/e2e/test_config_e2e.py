"""``gflow config`` against an installed wheel (#1726): no browser, no Flow account, no credits."""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from tests.e2e.conftest import InstalledGFlow

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_config]

PLAIN = "GFLOW_CLI_MAX_CREDITS"
SECRET_KEY = "GFLOW_CLI_LLM_API_KEY"
SECRET = "sk-test-1234567890abcd"


@dataclass(frozen=True)
class Sandbox:
    gflow: Path
    home: Path
    work: Path
    env: dict[str, str]

    def config(
        self, *args: str, stdin: str | None = None, expect: int = 0
    ) -> subprocess.CompletedProcess[str]:
        """Run ``gflow config``, require exit *expect* and no trace of the secret anywhere."""
        return self.run("config", *args, stdin=stdin, expect=expect)

    def run(
        self, *args: str, stdin: str | None = None, expect: int = 0
    ) -> subprocess.CompletedProcess[str]:
        """Run ``gflow ARGS``, require exit *expect* and no trace of the secret in either stream."""
        result = subprocess.run(
            [str(self.gflow), *args],
            cwd=self.work,
            env=self.env,
            input=stdin,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
            check=False,
        )
        assert result.returncode == expect, f"{args} exited {result.returncode}:\n{result.stderr}"
        assert SECRET not in result.stdout + result.stderr
        return result


@pytest.fixture
def sandbox(installed_gflow: InstalledGFlow, tmp_path: Path) -> Sandbox:
    """An empty gflow home, an empty working directory and an environment without settings."""
    home, work = tmp_path / "home", tmp_path / "work"
    home.mkdir()
    work.mkdir()
    env = {
        k: v
        for k, v in os.environ.items()
        # FLOW_CLI_* too: gflow promotes a legacy name to its GFLOW_CLI_* key at start-up.
        if not k.upper().startswith(("GFLOW", "FLOW_CLI_"))
        and k.upper() not in ("DO_NOT_TRACK", "PYTHONPATH")
    }
    env.update(GFLOW_CLI_HOME=str(home), GFLOW_CLI_UPDATE_CHECK="0", PYTHONUTF8="1")
    return Sandbox(installed_gflow.gflow, home, work, env)


def test_set_get_list_unset_round_trip(sandbox: Sandbox) -> None:
    """S50."""
    home_env = sandbox.home / ".env"

    sandbox.config("set", PLAIN, "5")
    sandbox.config("set", SECRET_KEY, "--stdin", stdin=f"{SECRET}\n")

    assert f"{SECRET_KEY}={SECRET}" in home_env.read_text(encoding="utf-8").splitlines()
    assert sandbox.config("get", PLAIN).stdout == "5\n"
    assert sandbox.config("get", SECRET_KEY).stdout == "••••abcd\n"
    doc = json.loads(sandbox.config("list", "--show-origin", "--json").stdout)
    rows = {row["key"]: row for row in doc["settings"]}
    assert rows[SECRET_KEY]["value"] == "••••abcd"
    for key in (PLAIN, SECRET_KEY):
        assert rows[key]["origin"] == "<home>/.env"
        assert Path(rows[key]["path"]).samefile(home_env)

    for key in (PLAIN, SECRET_KEY):
        sandbox.config("unset", key)
        assert sandbox.config("get", key, expect=1).stdout == ""  # #1735: nothing applies
    assert home_env.read_text(encoding="utf-8") == ""
    assert not list(sandbox.work.iterdir())


def test_telemetry_is_switched_through_its_own_store(sandbox: Sandbox) -> None:
    key = "GFLOW_CLI_TELEMETRY"

    sandbox.config("set", key, "off")
    assert sandbox.config("get", key).stdout == "off\n"
    assert (sandbox.home / "telemetry.off").is_file()

    sandbox.config("set", key, "on")
    assert sandbox.config("get", key).stdout == "on\n"
    assert not (sandbox.home / "telemetry.off").exists()
    assert not (sandbox.home / ".env").exists()


def test_an_invalid_file_value_names_its_key_and_keeps_the_profile(sandbox: Sandbox) -> None:
    """#1735: other commands name the key once; ``config`` still reads the profile."""
    (sandbox.home / "profile_work").mkdir()
    (sandbox.home / "config.toml").write_text('default_profile = "work"\n', encoding="utf-8")
    (sandbox.work / ".env").write_text("GFLOW_DAEMON_PORT=x\n", encoding="utf-8")

    other = subprocess.run(
        [str(sandbox.gflow), "docs"],
        cwd=sandbox.work,
        env=sandbox.env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )
    assert other.returncode == 11, other.stdout + other.stderr
    assert "GFLOW_CLI_DAEMON_PORT" in other.stdout + other.stderr
    assert "GFLOW_CLI_GFLOW" not in other.stdout + other.stderr

    doc = json.loads(sandbox.config("list", "--show-origin", "--json").stdout)
    row = {r["key"]: r for r in doc["settings"]}["GFLOW_CLI_PROFILE"]
    assert (row["value"], row["origin"]) == ("work", "config.toml")
    assert Path(row["path"]).samefile(sandbox.home / "config.toml")


@pytest.mark.asyncio
async def test_mcp_resource_matches_config_list(sandbox: Sandbox) -> None:
    """The ``gflow://config`` resource of the installed server is the CLI's JSON document."""
    sandbox.env.update(GFLOW_CLI_TELEMETRY="0")
    sandbox.config("set", PLAIN, "5")
    sandbox.config("set", SECRET_KEY, "--stdin", stdin=SECRET)
    listed = json.loads(sandbox.config("list", "--json", "--show-origin").stdout)

    params = StdioServerParameters(
        command=str(sandbox.gflow), args=["mcp", "run"], cwd=sandbox.work, env=sandbox.env
    )
    async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as session:
        await session.initialize()
        result = await session.read_resource("gflow://config")

    text = getattr(result.contents[0], "text", "")
    assert SECRET not in text
    served = json.loads(text)
    # `mcp run` defaults the lease wait in its own environment, which the CLI does not.
    lease = "GFLOW_CLI_LEASE_WAIT_SECONDS"
    added = [(r["value"], r["origin"]) for r in served["settings"] if r["key"] == lease]
    assert added == [("180", "env")]
    served["settings"] = [r for r in served["settings"] if r["key"] != lease]
    assert served == listed
    assert {r["key"]: r["value"] for r in served["settings"]}[SECRET_KEY] == "••••abcd"


def test_get_reports_state_and_list_counts(sandbox: Sandbox) -> None:
    """#1735 items 1 and 4: what applies, from a deprecated key too, and how many keys are set."""
    (sandbox.work / ".env").write_text("GFLOW_CLI_HEADLESS=true\n", encoding="utf-8")
    key = "GFLOW_CLI_BROWSER_VISIBILITY"

    got = json.loads(sandbox.config("get", key, "--json").stdout)
    assert (got["state"], got["value"], got["effective"], got["origin"]) == (
        "set",
        None,
        "headless",
        "./.env",
    )
    text = sandbox.config("get", "GFLOW_CLI_HEADLESS")
    assert text.stdout == "true\n"
    assert text.stderr == f"note: deprecated; applies as {key}=headless\n"
    assert sandbox.config("get", "GFLOW_CLI_BROWSER_PROXY", expect=1).stdout == ""

    lines = sandbox.config("list").stdout.splitlines()
    assert f"{key}=headless   (from GFLOW_CLI_HEADLESS)" in lines
    # GFLOW_CLI_HOME and GFLOW_CLI_UPDATE_CHECK come from the sandbox's environment.
    assert lines[-1].startswith("4 keys set, 0 unknown; ")
    assert lines[-1].endswith(" keys use their defaults (gflow config list --all)")


def test_i2v_warns_when_initial_frame_overrides_positional_image(sandbox: Sandbox) -> None:
    """The installed command warns before the missing profile stops generation."""
    (sandbox.work / "positional.png").touch()
    (sandbox.work / "initial.png").touch()
    warning = "Warning: ignoring positional.png; using --initial-frame initial.png.\n"
    common = ["video", "i2v", "positional.png", "a slow pan", "--profile", "missing"]

    overridden = sandbox.run(*common, "--initial-frame", "initial.png", expect=2)
    assert overridden.stderr == warning

    same_file = sandbox.run(*common, "--initial-frame", "./positional.png", expect=2)
    assert "Warning:" not in same_file.stderr


def test_i2v_refuses_an_image_where_the_prompt_should_be(sandbox: Sandbox) -> None:
    """The installed command stops before anything is billed when PROMPT was forgotten."""
    (sandbox.work / "positional.png").touch()
    (sandbox.work / "initial.png").touch()
    flags = ["--initial-frame", "initial.png", "--profile", "missing"]

    refused = sandbox.run("video", "i2v", "positional.png", *flags, expect=2)
    assert "PROMPT is missing: positional.png" in refused.stderr

    prompted = sandbox.run("video", "i2v", "a slow pan", *flags, expect=2)
    assert "PROMPT is missing" not in prompted.stderr

    for command in (("video", "t2v"), ("image", "t2i")):
        other = sandbox.run(*command, "positional.png", "--profile", "missing", expect=2)
        assert "PROMPT is missing: positional.png" in other.stderr, command


def test_unset_removes_an_unknown_key(sandbox: Sandbox) -> None:
    """#1735 item 4: the key `list` reports under unknown can be removed by `unset`."""
    local_env = sandbox.work / ".env"
    local_env.write_text("GFLOW_CLI_OLD_THING=1\nOTHER=2\n", encoding="utf-8")

    typo = sandbox.config("unset", "GFLOW_CLI_OLD_THINGG", "--local", expect=2)
    assert "did you mean GFLOW_CLI_OLD_THING?" in typo.stderr
    removed = sandbox.config("unset", "GFLOW_CLI_OLD_THING", "--local")

    assert removed.stdout == f"removed GFLOW_CLI_OLD_THING from {local_env}\n"
    assert local_env.read_text(encoding="utf-8") == "OTHER=2\n"
    assert "unknown:" not in sandbox.config("list").stdout


def test_startup_error_names_the_repair_in_text_and_json(sandbox: Sandbox) -> None:
    """#1735 item 3, through the installed entry point and real streams."""
    local_env = sandbox.work / ".env"
    local_env.write_text("GFLOW_CLI_MAX_CREDITS=-1\n", encoding="utf-8")

    text = sandbox.run("docs", expect=11)
    assert text.stdout == ""
    assert f"Configuration error: GFLOW_CLI_MAX_CREDITS=-1 in ./.env ({local_env}):" in text.stderr
    assert "-> Fix it: gflow config set GFLOW_CLI_MAX_CREDITS <value> --local" in text.stderr
    assert "or use the default: gflow config unset GFLOW_CLI_MAX_CREDITS --local" in text.stderr
    assert "Docs: gflow docs configuration" in text.stderr

    error = json.loads(sandbox.run("capabilities", "--json", expect=11).stdout)["error"]
    assert error["type"] == "https://gflow-cli.dev/errors/configuration"
    assert (error["key"], error["origin"]) == ("GFLOW_CLI_MAX_CREDITS", str(local_env))
    assert error["remediation_hint"] == "gflow config unset GFLOW_CLI_MAX_CREDITS --local"

    sandbox.config("unset", "GFLOW_CLI_MAX_CREDITS", "--local")
    sandbox.run("docs")


@pytest.mark.parametrize("args", [("docs",), ("capabilities", "--json"), ("mcp", "run")])
@pytest.mark.parametrize(
    "line",
    [
        "GFLOW_CLI_BROWSER_PROXY=http://user:hunter2secret@127.0.0.1:9",
        # Not marked sensitive: the URL's credentials are hidden all the same.
        "GFLOW_CLI_LLM_BASE_URL=https://bob:hunter2secret@api.example.com/v1",
    ],
)
def test_startup_error_never_prints_url_credentials(
    sandbox: Sandbox, args: tuple[str, ...], line: str
) -> None:
    """#1735: the adversarial case, including the structured ``error_raised`` log line."""
    (sandbox.work / ".env").write_text(f"{line}\n", encoding="utf-8")

    result = sandbox.run(*args, expect=11)

    assert "hunter2secret" not in result.stdout + result.stderr
    assert "error_raised" in result.stderr
    key = line.split("=", 1)[0]
    listed = sandbox.config("list", "--json")  # `config` still runs, masked too
    assert "hunter2secret" not in listed.stdout
    assert key in listed.stdout


def test_a_legacy_variable_is_repaired_under_the_name_the_shell_holds(sandbox: Sandbox) -> None:
    """The import-time shim promotes FLOW_CLI_*; the repair names the shell's variable."""
    sandbox.env["FLOW_CLI_MAX_CREDITS"] = "abc"

    result = sandbox.run("docs", expect=11)

    assert "FLOW_CLI_MAX_CREDITS=abc in the environment" in result.stderr
    assert "unset FLOW_CLI_MAX_CREDITS in your shell environment" in result.stderr
    assert "GFLOW_CLI_MAX_CREDITS=abc" not in result.stderr


def test_a_refused_deprecated_value_makes_nothing_apply_to_the_key_it_drives(
    sandbox: Sandbox,
) -> None:
    (sandbox.work / ".env").write_text("GFLOW_CLI_FORCE_AGENT_UI=sure\n", encoding="utf-8")

    driven = json.loads(sandbox.config("get", "GFLOW_CLI_UI_MODE", "--json").stdout)
    alias = json.loads(sandbox.config("get", "GFLOW_CLI_FORCE_AGENT_UI", "--json").stdout)

    assert driven["effective"] is None
    assert "GFLOW_CLI_FORCE_AGENT_UI='sure' is invalid" in driven["note"]
    assert alias["effective"] is None
    assert sandbox.config("get", "GFLOW_CLI_UI_MODE", expect=1).stdout == ""


def test_a_default_applied_outside_settings_is_reported(sandbox: Sandbox) -> None:
    assert sandbox.config("get", "GFLOW_CLI_TRANSPORT").stdout == "direct_http\n"


def test_a_url_password_holding_a_separator_never_prints(sandbox: Sandbox) -> None:
    url = "https://user:pa#ss@llm.example/v1"
    (sandbox.work / ".env").write_text(f"GFLOW_CLI_LLM_BASE_URL={url}\n", encoding="utf-8")

    outputs = [
        sandbox.config("get", "GFLOW_CLI_LLM_BASE_URL").stdout,
        sandbox.config("list", "--json", "--show-origin").stdout,
    ]

    for out in outputs:
        assert "pa#ss" not in out and "user:" not in out
        assert "@llm.example/v1" in out
