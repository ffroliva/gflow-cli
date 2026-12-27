"""The nightly canary's ``--pull`` path installs the synced Playwright's Chromium (#559).

When ``--pull`` fast-forwards the dedicated clone to ``origin/develop`` and runs
``uv sync``, a Playwright bump in ``uv.lock`` can require a newer Chromium build
revision. Without ``playwright install chromium``, the browser tests fail with a
missing executable and publish a false ``RED``.

The install runs once, after ``uv sync`` and after any self-reexec, with the
synced interpreter and a bounded timeout. Any install failure or timeout must
publish ``DEFERRED`` (never ``RED``) and leave the failure streak untouched.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

_RUNNER = Path(__file__).resolve().parents[2] / "scripts" / "canary" / "run_canary.py"


@pytest.fixture
def canary() -> Any:
    spec = importlib.util.spec_from_file_location("run_canary_browser_install_under_test", _RUNNER)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _stub_green_main(
    canary: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    published: list[tuple[int, str, str]],
    probe_calls: list[str],
    tier_calls: list[tuple[str, str]],
    saved_states: list[object],
    evidence_calls: list[str],
) -> None:
    junit = tmp_path / "canary-junit.xml"
    junit.write_text(
        '<testsuites><testsuite tests="1" failures="0" errors="0" skipped="0">'
        '<testcase classname="tests.e2e.test_a" name="test_ok"/>'
        "</testsuite></testsuites>",
        encoding="utf-8",
    )
    monkeypatch.setattr(canary, "JUNIT_PATH", junit)
    monkeypatch.setattr(canary, "probe_auth", lambda p: (probe_calls.append(p), True)[1])
    monkeypatch.setattr(
        canary, "run_tiers", lambda p, m: (tier_calls.append((p, m)), (0, "", 1.0))[1]
    )
    monkeypatch.setattr(canary, "rpc_drift_section", lambda write=False: "#### RPC-DRIFT OK")
    monkeypatch.setattr(canary, "model_drift_section", lambda p: "#### MODEL-DRIFT OK")
    monkeypatch.setattr(canary, "load_state", lambda: {"fingerprint": "abc", "runs": 3})
    monkeypatch.setattr(canary, "save_state", saved_states.append)
    monkeypatch.setattr(
        canary, "preserve_evidence", lambda stamp, output="": evidence_calls.append(stamp)
    )
    monkeypatch.setattr(
        canary,
        "publish",
        lambda issue, state, body, stamp, dry_run: published.append((issue, state, body)),
    )


def test_pull_installs_chromium_after_uv_sync_with_synced_interpreter_and_timeout(
    canary: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    published: list[tuple[int, str, str]] = []
    probe_calls: list[str] = []
    tier_calls: list[tuple[str, str]] = []
    saved_states: list[object] = []
    evidence_calls: list[str] = []
    _stub_green_main(
        canary,
        monkeypatch,
        tmp_path,
        published=published,
        probe_calls=probe_calls,
        tier_calls=tier_calls,
        saved_states=saved_states,
        evidence_calls=evidence_calls,
    )
    monkeypatch.delenv(canary._REEXEC_GUARD, raising=False)
    monkeypatch.setattr(canary, "_script_digest", lambda *_a, **_k: "same-digest")

    calls: list[tuple[list[str], float | None]] = []

    def fake_run(
        cmd: list[str],
        env: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> subprocess.CompletedProcess[str]:
        calls.append((cmd, timeout))
        if cmd[:2] == ["git", "rev-parse"]:
            return subprocess.CompletedProcess(cmd, 0, "abc1234\n", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(canary, "_run", fake_run)
    monkeypatch.setattr("sys.argv", ["run_canary.py", "--pull", "--profile", "p", "--issue", "559"])

    assert canary.main() == 0

    expected_install = [sys.executable, "-m", "playwright", "install", "chromium"]
    commands = [cmd for cmd, _ in calls]
    assert expected_install in commands
    sync_index = commands.index(["uv", "sync", "--quiet"])
    install_index = commands.index(expected_install)
    assert install_index > sync_index
    install_timeout = calls[install_index][1]
    assert install_timeout is not None and 60 <= install_timeout <= 15 * 60
    assert published[0][1] == canary.GREEN
    assert len(probe_calls) == 1
    assert len(tier_calls) == 1


def test_run_without_pull_does_not_install_chromium(
    canary: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    published: list[tuple[int, str, str]] = []
    _stub_green_main(
        canary,
        monkeypatch,
        tmp_path,
        published=published,
        probe_calls=[],
        tier_calls=[],
        saved_states=[],
        evidence_calls=[],
    )
    commands: list[list[str]] = []

    def fake_run(cmd: list[str], **_k: Any) -> subprocess.CompletedProcess[str]:
        commands.append(cmd)
        if cmd[:2] == ["git", "rev-parse"]:
            return subprocess.CompletedProcess(cmd, 0, "abc1234\n", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(canary, "_run", fake_run)
    monkeypatch.setattr("sys.argv", ["run_canary.py", "--profile", "p", "--dry-run"])

    assert canary.main() == 0
    assert not any("playwright" in cmd for cmd in commands)


def test_pull_chromium_install_failure_reports_deferred_never_red(
    canary: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    published: list[tuple[int, str, str]] = []
    probe_calls: list[str] = []
    tier_calls: list[tuple[str, str]] = []
    saved_states: list[object] = []
    evidence_calls: list[str] = []
    _stub_green_main(
        canary,
        monkeypatch,
        tmp_path,
        published=published,
        probe_calls=probe_calls,
        tier_calls=tier_calls,
        saved_states=saved_states,
        evidence_calls=evidence_calls,
    )
    monkeypatch.delenv(canary._REEXEC_GUARD, raising=False)
    monkeypatch.setattr(canary, "_script_digest", lambda *_a, **_k: "same-digest")

    def fake_run(cmd: list[str], **_k: Any) -> subprocess.CompletedProcess[str]:
        if cmd == [sys.executable, "-m", "playwright", "install", "chromium"]:
            return subprocess.CompletedProcess(
                cmd, 1, "", "download failed https://example.invalid/?token=DO_NOT_LEAK"
            )
        if cmd[:2] == ["git", "rev-parse"]:
            return subprocess.CompletedProcess(cmd, 0, "abc1234\n", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(canary, "_run", fake_run)
    monkeypatch.setattr("sys.argv", ["run_canary.py", "--pull", "--profile", "p", "--issue", "559"])

    assert canary.main() == 0
    assert len(published) == 1
    issue, state, body = published[0]
    assert issue == 559
    assert state == canary.DEFERRED
    assert "**Reason:**" in body and "playwright install chromium" in body
    assert "DO_NOT_LEAK" not in body
    assert probe_calls == []
    assert tier_calls == []
    assert saved_states == []
    assert evidence_calls == []


def test_pull_chromium_install_timeout_reports_deferred_never_red(
    canary: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    published: list[tuple[int, str, str]] = []
    probe_calls: list[str] = []
    tier_calls: list[tuple[str, str]] = []
    saved_states: list[object] = []
    evidence_calls: list[str] = []
    _stub_green_main(
        canary,
        monkeypatch,
        tmp_path,
        published=published,
        probe_calls=probe_calls,
        tier_calls=tier_calls,
        saved_states=saved_states,
        evidence_calls=evidence_calls,
    )
    monkeypatch.delenv(canary._REEXEC_GUARD, raising=False)
    monkeypatch.setattr(canary, "_script_digest", lambda *_a, **_k: "same-digest")

    def fake_run(
        cmd: list[str],
        env: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> subprocess.CompletedProcess[str]:
        if cmd == [sys.executable, "-m", "playwright", "install", "chromium"]:
            raise subprocess.TimeoutExpired(cmd, timeout or 1)
        if cmd[:2] == ["git", "rev-parse"]:
            return subprocess.CompletedProcess(cmd, 0, "abc1234\n", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(canary, "_run", fake_run)
    monkeypatch.setattr("sys.argv", ["run_canary.py", "--pull", "--profile", "p", "--issue", "559"])

    assert canary.main() == 0
    assert len(published) == 1
    _, state, body = published[0]
    assert state == canary.DEFERRED
    assert "**Reason:**" in body and "timed out" in body.lower()
    assert probe_calls == []
    assert tier_calls == []
    assert saved_states == []
    assert evidence_calls == []


def test_pull_chromium_install_oserror_reports_deferred_without_leaking_details(
    canary: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    published: list[tuple[int, str, str]] = []
    probe_calls: list[str] = []
    tier_calls: list[tuple[str, str]] = []
    _stub_green_main(
        canary,
        monkeypatch,
        tmp_path,
        published=published,
        probe_calls=probe_calls,
        tier_calls=tier_calls,
        saved_states=[],
        evidence_calls=[],
    )
    monkeypatch.delenv(canary._REEXEC_GUARD, raising=False)
    monkeypatch.setattr(canary, "_script_digest", lambda *_a, **_k: "same-digest")

    def fake_run(cmd: list[str], **_k: Any) -> subprocess.CompletedProcess[str]:
        if cmd == [sys.executable, "-m", "playwright", "install", "chromium"]:
            raise PermissionError("C:/private/secret-path")
        if cmd[:2] == ["git", "rev-parse"]:
            return subprocess.CompletedProcess(cmd, 0, "abc1234\n", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(canary, "_run", fake_run)
    monkeypatch.setattr("sys.argv", ["run_canary.py", "--pull", "--profile", "p", "--issue", "559"])

    assert canary.main() == 0
    _, state, body = published[0]
    assert state == canary.DEFERRED
    assert "PermissionError" in body
    assert "secret-path" not in body
    assert probe_calls == []
    assert tier_calls == []


def test_pull_that_reexecs_installs_chromium_exactly_once_in_the_new_process(
    canary: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """When ``--pull`` updates ``run_canary.py``, the parent re-execs before installing.

    Running the install inside ``sync_to_develop()`` would run it twice on every
    self-updating pull and run the pre-pull script's copy first. Placing it after
    ``_maybe_rerun_after_pull`` guarantees it runs once, in the re-execed process,
    after ``uv sync`` has installed the new Playwright.
    """
    published: list[tuple[int, str, str]] = []
    _stub_green_main(
        canary,
        monkeypatch,
        tmp_path,
        published=published,
        probe_calls=[],
        tier_calls=[],
        saved_states=[],
        evidence_calls=[],
    )
    monkeypatch.delenv(canary._REEXEC_GUARD, raising=False)

    pulled = {"done": False}
    events: list[tuple[str, str | None]] = []

    def fake_digest(*_a: Any, **_k: Any) -> str:
        return "digest-after" if pulled["done"] else "digest-before"

    def fake_run(
        cmd: list[str],
        env: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> subprocess.CompletedProcess[str]:
        guard = os.environ.get(canary._REEXEC_GUARD)
        if cmd[:2] == ["git", "checkout"]:
            pulled["done"] = True
        elif cmd == ["uv", "sync", "--quiet"]:
            events.append(("uv_sync", guard))
        elif cmd == [sys.executable, "-m", "playwright", "install", "chromium"]:
            events.append(("install_chromium", guard))
        elif cmd[:2] == ["git", "rev-parse"]:
            return subprocess.CompletedProcess(cmd, 0, "abc1234\n", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    def fake_reexec(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        child_env = kwargs["env"]
        assert child_env[canary._REEXEC_GUARD] == "1"
        events.append(("reexec", os.environ.get(canary._REEXEC_GUARD)))
        with monkeypatch.context() as child_mp:
            child_mp.setenv(canary._REEXEC_GUARD, "1")
            rc = canary.main()
        return subprocess.CompletedProcess(cmd, rc, "", "")

    monkeypatch.setattr(canary, "_script_digest", fake_digest)
    monkeypatch.setattr(canary, "_run", fake_run)
    monkeypatch.setattr(canary.subprocess, "run", fake_reexec)
    monkeypatch.setattr("sys.argv", ["run_canary.py", "--pull", "--profile", "p", "--issue", "559"])

    with pytest.raises(SystemExit) as exc:
        canary.main()

    assert exc.value.code == 0
    install_events = [e for e in events if e[0] == "install_chromium"]
    assert install_events == [("install_chromium", "1")]
    assert events.index(("reexec", None)) < events.index(("install_chromium", "1"))
    assert events.index(("uv_sync", "1")) < events.index(("install_chromium", "1"))
    assert len(published) == 1
    assert published[0][1] == canary.GREEN


@pytest.mark.parametrize(
    ("failing_cmd", "expected_note"),
    [
        (["git", "status"], "local modifications"),
        (["uv", "sync"], "uv sync failed"),
    ],
)
def test_refused_sync_skips_chromium_install(
    canary: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    failing_cmd: list[str],
    expected_note: str,
) -> None:
    published: list[tuple[int, str, str]] = []
    _stub_green_main(
        canary,
        monkeypatch,
        tmp_path,
        published=published,
        probe_calls=[],
        tier_calls=[],
        saved_states=[],
        evidence_calls=[],
    )
    monkeypatch.delenv(canary._REEXEC_GUARD, raising=False)
    commands: list[list[str]] = []

    def fake_run(cmd: list[str], **_k: Any) -> subprocess.CompletedProcess[str]:
        commands.append(cmd)
        if cmd[:2] == failing_cmd:
            if failing_cmd == ["git", "status"]:
                return subprocess.CompletedProcess(cmd, 0, " M dirty.py\n", "")
            return subprocess.CompletedProcess(cmd, 1, "", "sync failed")
        if cmd[:2] == ["git", "rev-parse"]:
            return subprocess.CompletedProcess(cmd, 0, "abc1234\n", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(canary, "_run", fake_run)
    monkeypatch.setattr("sys.argv", ["run_canary.py", "--pull", "--profile", "p", "--issue", "559"])

    assert canary.main() == 0
    assert not any("playwright" in cmd for cmd in commands)
    assert published[0][1] == canary.DEFERRED
    assert expected_note in published[0][2]


def test_install_timeout_does_not_wait_for_a_surviving_grandchild(
    canary: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``playwright`` runs node as its own child; a hung node must not hold up the canary."""
    package = tmp_path / "playwright"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "__main__.py").write_text(
        "import subprocess, sys\n"
        "subprocess.run([sys.executable, '-c', 'import time; time.sleep(12)'], cwd=sys.prefix)\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(canary, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(canary, "_BROWSER_INSTALL_TIMEOUT_S", 1)

    started = time.monotonic()
    reason = canary.install_chromium()

    assert reason is not None and "timed out" in reason
    assert time.monotonic() - started < 8


_LEAVES_A_CHILD = (
    "import subprocess, sys, time\n"
    "print('tier output', flush=True)\n"
    "print('tier error', file=sys.stderr, flush=True)\n"
    "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(12)'])\n"
    "time.sleep(float(sys.argv[1]))\n"
)


def test_the_tier_cap_holds_while_a_browser_it_started_survives(canary: Any) -> None:
    """A hung browser keeps pytest's output open; the cap must not wait for it (#559)."""
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        canary._run([sys.executable, "-c", _LEAVES_A_CHILD, "30"], timeout=2)
    assert time.monotonic() - started < 8


def test_a_finished_run_is_read_while_a_browser_it_started_survives(canary: Any) -> None:
    started = time.monotonic()
    proc = canary._run([sys.executable, "-c", _LEAVES_A_CHILD, "0"], timeout=30)
    assert time.monotonic() - started < 8
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, "tier output\n", "tier error\n")
