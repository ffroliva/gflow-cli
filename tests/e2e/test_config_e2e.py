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

    def config(self, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
        """Run ``gflow config``, require exit 0 and no trace of the secret in either stream."""
        result = subprocess.run(
            [str(self.gflow), "config", *args],
            cwd=self.work,
            env=self.env,
            input=stdin,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
            check=False,
        )
        assert result.returncode == 0, f"config {args} exited {result.returncode}:\n{result.stderr}"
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
        if not k.upper().startswith("GFLOW") and k.upper() not in ("DO_NOT_TRACK", "PYTHONPATH")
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
        assert sandbox.config("get", key).stdout == ""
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
