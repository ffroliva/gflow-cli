"""Live E2E for ``gflow character create`` / ``gflow character show`` (issue #145, Phase-2 Task 12).

These tests CODIFY the formal Definition-of-Done for the Character-creation
feature. The live happy path was first verified MANUALLY on 2026-06-02 against
the ``denon82`` profile — entity ``951d2ce4`` ("Marina Côrtes") was created
end-to-end (face image-gen bound to the entity, entity patched, read-back
confirmed in the existing project). The tests below make that manual proof
*repeatable* so the feature stays covered.

# Cost & opt-in gates

``character create`` drives real image generation, zero credits (it runs a real face image
generation, optionally a body one). The tests are therefore **default-OFF** so
CI and ``/gflow:check`` never burn credits. Two gates must BOTH be satisfied:

  - ``GFLOW_CLI_E2E_PROFILE``        master gate; Chrome-strategy profile name
                                     (provided by the ``e2e_env`` fixture).
  - ``GFLOW_CLI_E2E_RUN_CHARACTER``  set to ``1`` to actually run these tests.

Env-parameterized (sensible defaults so a bare opt-in works on ``denon82``):

  - ``GFLOW_CLI_E2E_CHARACTER_PROJECT``  Flow project id the character is created
                                          IN (must be an EXISTING project — the
                                          read-back asserts no new project is
                                          spun up). REQUIRED when opted-in.
  - ``GFLOW_CLI_E2E_CHARACTER_LOCALE``   BCP-47 locale; default ``pt``.
  - ``GFLOW_CLI_E2E_CHARACTER_FACE``     face prompt; sensible default below.
  - ``GFLOW_CLI_E2E_CHARACTER_PERSONALITY`` personality notes; default below.

# Spending

  - each ``character create`` = 1 image generation, zero credits (face only; no ``--body-prompt``).
  - the partial-saga test runs ``create`` TWICE with the SAME name; the second
    run must RESUME (idempotent) and NOT create a second entity — so it should
    not double-spend. A true mid-saga kill is a MANUAL exercise; this test
    asserts the resume path observably (one ``character``-mode op row, not two).

Per the project's verification-ledger discipline ([[verification-ledger-5-layer]]):
assert the *observable* binding proof (entity has workflow ids + a thumbnail
media id, read-back lands in the SAME project) rather than re-deriving the
in-code ``parentEntityId == entityId`` invariant.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from typing import cast

import pytest

from tests.e2e._redacted_env import RedactedEnv

# File-level e2e + cost sub-marker (registered in pyproject.toml).
pytestmark = [pytest.mark.e2e, pytest.mark.e2e_character]

_RUN_CHARACTER_ENV = "GFLOW_CLI_E2E_RUN_CHARACTER"
_PROJECT_ENV = "GFLOW_CLI_E2E_CHARACTER_PROJECT"
_LOCALE_ENV = "GFLOW_CLI_E2E_CHARACTER_LOCALE"
_FACE_ENV = "GFLOW_CLI_E2E_CHARACTER_FACE"
_PERSONALITY_ENV = "GFLOW_CLI_E2E_CHARACTER_PERSONALITY"

_DEFAULT_LOCALE = "pt"
_DEFAULT_FACE_PROMPT = (
    "portrait of a calm woman with dark wavy hair, soft studio lighting, "
    "neutral background, photorealistic"
)
# Accented on purpose (é, à, ç, em-dash) so the UTF-8 round-trip test has real
# multi-byte content to verify byte-for-byte.
_DEFAULT_PERSONALITY = "calma, atenciosa — fala pausado; née à Paris, criança do Açores"

# Character create runs a real image generation then patches the entity over
# REST. Generous because of real Flow latency (image-gen + entity PATCH).
# A create drives TWO prompts (face, then body), and `--format-prompt` now waits for
# Flow's server-side rewrite on each — up to `_FORMAT_REWRITE_TIMEOUT_S` (30s) apiece
# when the rewrite never lands. That is +60s worst case on a run that already took
# ~220s, which overran the old 300s budget and produced a hang rather than a failure:
# `subprocess.run` times out, kills the child, then blocks draining pipes that
# surviving Chrome grandchildren still hold open. Observed 2026-09-07, 32 minutes
# before it was stopped by hand.
_CREATE_TIMEOUT_S = 480
_SHOW_TIMEOUT_S = 60


# ---------------------------------------------------------------------------
# Opt-in guard + env parameterization
# ---------------------------------------------------------------------------


def _require_character_optin() -> None:
    """Skip unless ``GFLOW_CLI_E2E_RUN_CHARACTER=1`` (these tests spend credits)."""
    if os.environ.get(_RUN_CHARACTER_ENV, "0").strip() != "1":
        pytest.skip(
            f"{_RUN_CHARACTER_ENV} != 1 — character-create e2e is opt-in because "
            "it drives a real browser image generation (zero credits; daily-capped). "
            "Set GFLOW_CLI_E2E_RUN_CHARACTER=1 (and "
            f"{_PROJECT_ENV}) to run it."
        )


def _require_project() -> str:
    """Resolve the EXISTING Flow project id the character is created in."""
    project = os.environ.get(_PROJECT_ENV, "").strip()
    if not project:
        pytest.skip(
            f"{_PROJECT_ENV} is unset — set it to an EXISTING Flow project id "
            "so the read-back can assert no new project was created."
        )
    return project


def _character_env(e2e_env: RedactedEnv) -> RedactedEnv:
    """Overlay character-locale + UTF-8 onto the isolated ``e2e_env``.

    ``e2e_env`` already pins PYTHONUTF8=1, an isolated GFLOW_CLI_DB_PATH, an
    isolated output dir, and the active profile. The DB is isolated so the
    idempotency assertion counts only THIS test's rows.
    """
    env = e2e_env.copy()
    env["PYTHONUTF8"] = "1"  # explicit: accented names must round-trip byte-for-byte
    # `e2e_env` restores the developer's real GFLOW_CLI_HOME (or drops the
    # autouse isolation if none was configured) so the subprocess resolves
    # the profile session while keeping DB and output dir isolated (#745).
    return env


def _run_gflow(
    args: list[str], env: RedactedEnv, timeout: float
) -> subprocess.CompletedProcess[str]:
    """Run ``gflow`` in a subprocess and capture stdout/stderr/exit-code.

    A timeout must FAIL, and it must fail WITH the output. Pipes give neither here.
    ``subprocess.run(timeout=...)`` kills the child and re-enters ``communicate()``
    to drain — but a browser-driving child leaves Chrome grandchildren holding the
    inherited write handles, so the drain never returns. Observed 2026-09-07: a
    create that overran its budget sat for 32 minutes at near-zero CPU, looking
    exactly like slow progress. Bounding that drain fixed the hang and then threw
    the output away, which made the next failure diagnose nothing — the timeout
    reported a command and a duration, and not one transport event.

    Redirecting to files removes the class rather than the symptom: nothing blocks
    on a reader, and whatever the run logged before it died is on disk and readable
    afterwards. Five sibling e2e modules carry their own pipe-based ``_run_gflow``;
    only this one drives a browser long enough today for the difference to show.
    """
    cmd = [sys.executable, "-m", "gflow_cli", *args]
    with tempfile.TemporaryDirectory(prefix="gflow-e2e-") as td:
        out_path = Path(td) / "stdout.txt"
        err_path = Path(td) / "stderr.txt"
        with (
            out_path.open("w", encoding="utf-8") as out_f,
            err_path.open("w", encoding="utf-8") as err_f,
        ):
            proc = subprocess.Popen(cmd, env=env, stdout=out_f, stderr=err_f)  # noqa: S603
            timed_out = False
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                proc.kill()
                proc.wait(timeout=30)
        # Files are flushed and closed here, so the read sees everything the run
        # emitted — including, on a timeout, the last event before it stalled.
        stdout = out_path.read_text(encoding="utf-8", errors="replace")
        stderr = err_path.read_text(encoding="utf-8", errors="replace")
    if timed_out:
        raise subprocess.TimeoutExpired(cmd, timeout, output=stdout, stderr=stderr)
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


def _parse_json_stdout(result: subprocess.CompletedProcess[str], what: str) -> dict[str, object]:
    """Parse the LAST JSON object on stdout (CLI may print log noise first)."""
    text = result.stdout.strip()
    assert text, f"{what}: empty stdout\nSTDERR:\n{result.stderr}"
    # The --json contract emits exactly one JSON document on stdout.
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        # Fall back to the last non-empty line in case of a trailing newline-split.
        last = text.splitlines()[-1]
        return json.loads(last)


def _open_db(env: dict[str, str]) -> sqlite3.Connection:
    db_path = Path(env["GFLOW_CLI_DB_PATH"])
    assert db_path.exists(), f"data layer never wrote to {db_path}"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


# ---------------------------------------------------------------------------
# Scenario #1 / #5 — the generation BINDS to the parent entity
# ---------------------------------------------------------------------------


def test_character_create_binds_parent_entity(e2e_env: RedactedEnv) -> None:
    """Live ``character create`` (1 image generation, zero credits): the face generation must
    bind to the created entity, and the read-back must land in the SAME
    existing project.

    Observable proof of ``parentEntityId == entityId`` (enforced in-code):
      - create --json returns a non-empty ``entity_id`` + non-empty
        ``workflow_ids`` (the gen produced workflow(s) bound to the entity).
      - ``character show --json`` read-back returns the SAME entity in the SAME
        project (``project_id`` matches the requested project — NOT a fresh one)
        AND carries a ``thumbnail_media_id`` (the gen's image bound to the entity).
    """
    _require_character_optin()
    project_id = _require_project()
    env = _character_env(e2e_env)
    profile = env["GFLOW_CLI_PROFILE"]
    locale = os.environ.get(_LOCALE_ENV, _DEFAULT_LOCALE)
    face = os.environ.get(_FACE_ENV, _DEFAULT_FACE_PROMPT)
    # Unique name so the entity is unambiguous on read-back.
    name = f"e2e-bind-{uuid.uuid4().hex[:8]}"

    result = _run_gflow(
        [
            "character",
            "create",
            "--project",
            project_id,
            "--name",
            name,
            "--face-prompt",
            face,
            "--locale",
            locale,
            "--profile",
            profile,
            "--json",
        ],
        env=env,
        timeout=_CREATE_TIMEOUT_S,
    )
    assert result.returncode == 0, (
        f"character create exited {result.returncode}\n"
        f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
    )

    payload = _parse_json_stdout(result, "character create")
    assert payload.get("status") == "ok", f"unexpected create payload: {payload}"
    created = payload["character"]
    assert isinstance(created, dict)
    entity_id = created["entity_id"]
    assert entity_id, f"create returned empty entity_id: {created}"
    assert created["project_id"] == project_id, (
        f"create bound to a DIFFERENT project: requested {project_id!r}, "
        f"got {created['project_id']!r}"
    )
    workflow_ids = created["workflow_ids"]
    assert isinstance(workflow_ids, list) and workflow_ids, (
        f"create returned no workflow_ids — generation did not bind to the entity: {created}"
    )

    # ---- read-back: same entity, same project, thumbnail bound ----
    show = _run_gflow(
        [
            "character",
            "show",
            "--project",
            project_id,
            "--id",
            str(entity_id),
            "--profile",
            profile,
            "--json",
        ],
        env=env,
        timeout=_SHOW_TIMEOUT_S,
    )
    assert show.returncode == 0, (
        f"character show exited {show.returncode}\nSTDOUT:\n{show.stdout}\nSTDERR:\n{show.stderr}"
    )
    show_payload = _parse_json_stdout(show, "character show")
    shown = show_payload["character"]
    assert isinstance(shown, dict)
    assert shown["entity_id"] == entity_id, (
        f"read-back returned a different entity: {shown['entity_id']!r} != {entity_id!r}"
    )
    assert shown["project_id"] == project_id, (
        f"read-back project drift: {shown['project_id']!r} != requested {project_id!r} "
        "(a new project would mean the entity was NOT created in-place)"
    )
    assert shown.get("workflow_ids"), f"read-back entity has no workflow_ids: {shown}"
    assert shown.get("thumbnail_media_id"), (
        "read-back entity has no thumbnail_media_id — the generated image did "
        f"not bind to the entity: {shown}"
    )


# ---------------------------------------------------------------------------
# Scenario #3 / #4 — partial-saga is RESUMABLE / idempotent re-run
# ---------------------------------------------------------------------------


def test_character_create_partial_saga_recoverable(e2e_env: RedactedEnv) -> None:
    """A create interrupted mid-saga RESUMES on the next run instead of double-spending.

    The crash IS injected here, by flipping the recorded operation row back to
    ``status='started'`` between the two runs — exactly the state a SIGKILL between
    image-gen and the entity PATCH leaves behind, and exactly what the resume path keys
    on (``repository.find_incomplete_character`` filters ``status = 'started'``,
    `repository.py:1139`).

    **This test previously asserted something else and could never pass.** Written
    2026-07-06 (v0.25.0), it ran two ordinary, fully-completing creates and asserted the
    second reused the first's entity. A completed run is recorded ``SUCCEEDED``
    (``recorder.record_character_completed``), so ``find_incomplete_character`` never
    matched it, the saga took its ``else`` branch and minted a second entity — every
    time, on every host. The assertion was red by construction for two months and nobody
    saw it, because ``e2e_character`` is opt-in (``GFLOW_CLI_E2E_RUN_CHARACTER=1``) and
    the nightly canary runs only ``e2e_auth``. First observed in the 2026-09-07 sweep.

    Note what is NOT claimed: ``character create`` is **not** idempotent on name. Two
    ordinary creates with the same name legitimately produce two entities — nothing in
    the CLI, the docs or the saga promises otherwise. Resume-after-crash is the
    guarantee; same-name reuse never was.

    Verification ledger:
      - both runs exit 0.
      - the isolated data layer ends with EXACTLY ONE ``character``-mode
        operation row (the recorder did not insert a second STARTED entity).
      - both runs report the SAME entity_id and the workflow_ids count did not
        double on the second run.
    """
    _require_character_optin()
    project_id = _require_project()
    env = _character_env(e2e_env)
    profile = env["GFLOW_CLI_PROFILE"]
    locale = os.environ.get(_LOCALE_ENV, _DEFAULT_LOCALE)
    face = os.environ.get(_FACE_ENV, _DEFAULT_FACE_PROMPT)
    # FIXED name shared by both runs so the second run resumes the first.
    name = f"e2e-saga-{uuid.uuid4().hex[:8]}"

    create_args = [
        "character",
        "create",
        "--project",
        project_id,
        "--name",
        name,
        "--face-prompt",
        face,
        "--locale",
        locale,
        "--profile",
        profile,
        "--json",
    ]

    first = _run_gflow(create_args, env=env, timeout=_CREATE_TIMEOUT_S)
    assert first.returncode == 0, (
        f"first character create exited {first.returncode}\n"
        f"STDOUT:\n{first.stdout}\nSTDERR:\n{first.stderr}"
    )
    first_payload = _parse_json_stdout(first, "first character create")
    first_char = first_payload["character"]
    assert isinstance(first_char, dict)
    first_entity = first_char["entity_id"]
    first_wf = first_char["workflow_ids"]
    assert isinstance(first_wf, list)

    # ---- inject the crash -------------------------------------------------
    # The saga completed, so its row reads SUCCEEDED. Flip it back to 'started' to
    # stand in for a process killed after the entity was minted but before the PATCH
    # landed. Nothing else is touched: the entity really exists on Flow, the recorded
    # workflow ids are real, so the resume path is exercised against true state rather
    # than a fabricated row that would PATCH a non-existent entity.
    # Status ALONE is not the crash state, and getting that wrong makes this test lie.
    # `record_character_completed` REPLACES metadata_json with {workflow_ids,
    # primary_media_ids, ...} (recorder.py, `meta` is built fresh), dropping the
    # {entity_id, name} that `record_character_started` wrote. So a completed row flipped
    # to 'started' has no `$.name` -- and `find_incomplete_character` matches on
    # `json_extract(metadata_json, '$.name')` (repository.py), so it cannot see it. A real
    # crash never leaves that shape: it dies BEFORE completion, with name and entity_id
    # still present. Restore them, or this asserts against a state no crash produces.
    #
    # Measured, not assumed: the status-only flip failed live on 2026-09-07 with a fresh
    # entity minted, and that failure is what exposed the metadata overwrite.
    crashed_meta = json.dumps({"entity_id": first_entity, "name": name, "workflow_ids": first_wf})
    conn = _open_db(env)
    try:
        flipped = conn.execute(
            "UPDATE operations SET status='started', metadata_json=? WHERE mode='character'",
            (crashed_meta,),
        ).rowcount
        conn.commit()
    finally:
        conn.close()
    assert flipped == 1, f"expected exactly one character row to interrupt, flipped {flipped}"

    second = _run_gflow(create_args, env=env, timeout=_CREATE_TIMEOUT_S)
    assert second.returncode == 0, (
        f"second (resume) character create exited {second.returncode}\n"
        f"STDOUT:\n{second.stdout}\nSTDERR:\n{second.stderr}"
    )
    second_payload = _parse_json_stdout(second, "second character create")
    second_char = second_payload["character"]
    assert isinstance(second_char, dict)

    # Same entity — the resume did NOT mint a new one.
    assert second_char["entity_id"] == first_entity, (
        "the interrupted saga was not resumed: the re-run minted a NEW entity and "
        f"re-spent the face quota. {second_char['entity_id']!r} != {first_entity!r}"
    )
    # Workflow set did not double.
    second_wf = second_char["workflow_ids"]
    assert isinstance(second_wf, list)
    assert len(second_wf) <= len(first_wf), (
        "re-run grew the workflow set (re-generated faces — double-spend): "
        f"first={first_wf}, second={second_wf}"
    )

    # ---- data-layer ledger: exactly one character-mode entity persisted ----
    conn = _open_db(env)
    try:
        op_rows = conn.execute(
            "SELECT flow_operation_id, status FROM operations WHERE mode='character'"
        ).fetchall()
        entity_ids = {r["flow_operation_id"] for r in op_rows}
        assert len(entity_ids) == 1, (
            "expected exactly ONE character entity persisted across two same-name "
            f"runs, got {sorted(entity_ids)} (rows: {[dict(r) for r in op_rows]})"
        )
        assert first_entity in entity_ids, (
            f"persisted entity {sorted(entity_ids)} != reported {first_entity!r}"
        )
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Scenario #18 — accented name + personality round-trip byte-for-byte (UTF-8)
# ---------------------------------------------------------------------------


def test_character_personality_utf8(e2e_env: RedactedEnv) -> None:
    """Accented ``--name`` and ``--personality`` survive the full create →
    read-back round-trip byte-for-byte.

    PYTHONUTF8=1 is pinned by ``e2e_env`` / ``_character_env`` so the subprocess
    encodes argv + stdout as UTF-8 on every platform (Windows defaults to a
    legacy code page otherwise — this is the exact regression #18 guards).
    """
    _require_character_optin()
    project_id = _require_project()
    env = _character_env(e2e_env)
    profile = env["GFLOW_CLI_PROFILE"]
    locale = os.environ.get(_LOCALE_ENV, _DEFAULT_LOCALE)
    face = os.environ.get(_FACE_ENV, _DEFAULT_FACE_PROMPT)
    personality = os.environ.get(_PERSONALITY_ENV, _DEFAULT_PERSONALITY)

    # Accented display name with a unique suffix for an unambiguous read-back.
    accented_name = f"Renée Désirée Côrtes {uuid.uuid4().hex[:6]}"

    result = _run_gflow(
        [
            "character",
            "create",
            "--project",
            project_id,
            "--name",
            accented_name,
            "--face-prompt",
            face,
            "--personality",
            personality,
            "--locale",
            locale,
            "--profile",
            profile,
            "--json",
        ],
        env=env,
        timeout=_CREATE_TIMEOUT_S,
    )
    assert result.returncode == 0, (
        f"character create (utf-8) exited {result.returncode}\n"
        f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
    )
    created = _parse_json_stdout(result, "character create (utf-8)")["character"]
    assert isinstance(created, dict)
    # The name round-trips byte-for-byte on the create payload.
    assert created["name"] == accented_name, (
        f"accented name corrupted on create: {created['name']!r} != {accented_name!r}"
    )
    entity_id = created["entity_id"]
    assert entity_id

    # ---- read-back: accented chars survive byte-for-byte ----
    show = _run_gflow(
        [
            "character",
            "show",
            "--project",
            project_id,
            "--id",
            str(entity_id),
            "--profile",
            profile,
            "--json",
        ],
        env=env,
        timeout=_SHOW_TIMEOUT_S,
    )
    assert show.returncode == 0, (
        f"character show (utf-8) exited {show.returncode}\n"
        f"STDOUT:\n{show.stdout}\nSTDERR:\n{show.stderr}"
    )
    shown = _parse_json_stdout(show, "character show (utf-8)")["character"]
    assert isinstance(shown, dict)
    assert shown["display_name"] == accented_name, (
        f"accented name corrupted on read-back: {shown['display_name']!r} != {accented_name!r}"
    )
    # Personality (when surfaced by the read-back) must also be byte-for-byte.
    shown_personality = shown.get("personality")
    if shown_personality:
        assert shown_personality == personality, (
            f"accented personality corrupted on read-back: {shown_personality!r} != {personality!r}"
        )


# ---------------------------------------------------------------------------
# Scenario #6 — `--format-prompt` clicks Flow's in-editor Format button (#383)
# ---------------------------------------------------------------------------


def test_character_create_format_prompt_clicks_format_button(e2e_env: RedactedEnv) -> None:
    """Live ``character create --format-prompt`` (1 image generation, zero credits): Flow's
    in-editor **Format** button must actually be found, enabled, and clicked.

    `format_character_prompt` is best-effort by design — a missing button logs
    a warning and submits the prompt as typed. That safety net also means a
    selector that silently stops matching would degrade to a no-op flag with a
    green exit code, so the exit code alone proves nothing. The observable
    proof is the ``ui_automation.prompt_formatted`` event, which is emitted
    only after a visible AND enabled button was clicked; the two failure
    telemetry events are asserted absent so a disabled-button skip
    (Flow ships it disabled on an empty box) can't pass as success.

    What this does NOT assert: the *content* of Flow's rewrite. The reshaped
    text lives in Flow's editor, is authored server-side, and is not returned
    to the CLI — the recorded prompt is the one gflow typed. Verifying the
    rewrite itself stays a human read of the generated character.
    """
    _require_character_optin()
    project_id = _require_project()
    env = _character_env(e2e_env)
    env["GFLOW_CLI_LOG_FORMAT"] = "json"  # make the transport events assertable
    env["GFLOW_CLI_LOG_LEVEL"] = "INFO"  # they are INFO; the CLI defaults to WARNING (#1332)
    profile = env["GFLOW_CLI_PROFILE"]
    locale = os.environ.get(_LOCALE_ENV, _DEFAULT_LOCALE)
    face = os.environ.get(_FACE_ENV, _DEFAULT_FACE_PROMPT)
    name = f"e2e-fmt-{uuid.uuid4().hex[:8]}"

    result = _run_gflow(
        [
            "character",
            "create",
            "--project",
            project_id,
            "--name",
            name,
            "--face-prompt",
            face,
            "--locale",
            locale,
            "--profile",
            profile,
            "--format-prompt",
            "--json",
        ],
        env=env,
        timeout=_CREATE_TIMEOUT_S,
    )
    assert result.returncode == 0, (
        f"character create --format-prompt exited {result.returncode}\n"
        f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
    )

    payload = _parse_json_stdout(result, "character create --format-prompt")
    assert payload.get("status") == "ok", f"unexpected create payload: {payload}"
    created = payload["character"]
    assert isinstance(created, dict)
    assert created["entity_id"], f"create returned empty entity_id: {created}"

    events = [
        str(json.loads(line).get("event", ""))
        for line in result.stderr.splitlines()
        if line.strip().startswith("{")
    ]
    # `prompt_formatted` is emitted only after the composer's text was OBSERVED to
    # change (#727 part 2). Before that it fired on the click, so this same
    # assertion passed for a year while the rewrite was discarded by the submit —
    # a green test asserting the only thing that was observable at the time.
    assert "ui_automation.prompt_formatted" in events, (
        "--format-prompt did not produce a rewritten prompt. Two distinct causes, "
        "and the events say which: `format_button_not_found` means the selector "
        "cascade drifted (probe it with scripts/dev/spike_character_prompt_format.py "
        "before assuming the button is gone); `format_not_observed` means the button "
        "was clicked and Flow's rewrite never landed inside the budget — probe that "
        f"with scripts/dev/spike_format_prompt_effect.py. Observed: {sorted(set(events))}"
    )
    # The button was clicked, so the click event must be there too — if
    # `prompt_formatted` ever appears without it, the gate has been short-circuited.
    assert "ui_automation.format_button_clicked" in events, (
        f"prompt_formatted without format_button_clicked: {sorted(set(events))}"
    )
    for miss in (
        "ui_automation.format_button_not_found",
        "ui_automation.format_click_failed",
        "ui_automation.format_not_observed",
    ):
        assert miss not in events, f"--format-prompt degraded ({miss}), see the events above"


# ---------------------------------------------------------------------------
# A create leaves a NAMED character or nothing — never an "Untitled" orphan
# ---------------------------------------------------------------------------


def test_create_never_leaves_an_untitled_orphan(e2e_env: RedactedEnv) -> None:
    """Whatever happens, the project must not gain an unnamed, ref-less entity.

    The saga creates its entity up front (free) and only names it in the final
    PATCH, so a failure anywhere in between used to leave an "Untitled Character
    refs=0" behind — every time, because the resume row is keyed on
    ``(project_id, name)`` and a retry under a different name never finds it.

    This asserts the invariant from the outside, so it holds for BOTH outcomes
    and needs no injected failure:

      * exit 0  -> exactly one new entity, carrying the name we asked for
      * non-zero -> no new entity at all (the free one was rolled back)

    Live A/B on 2026-09-06 (``ci-probe``, migrated host) showed the old code
    going 1 -> 2 entities on a failed create and the fixed code holding at 2.

    Cost: one portrait generation on the success path — image quota, zero
    credits.
    """
    _require_character_optin()
    project_id = _require_project()
    env = _character_env(e2e_env)
    name = f"e2e-orphan-{uuid.uuid4().hex[:8]}"

    def _entities() -> dict[str, str]:
        listed = _run_gflow(
            ["character", "list", "--project", project_id, "--json"], env, _SHOW_TIMEOUT_S
        )
        assert listed.returncode == 0, (
            f"character list failed (exit {listed.returncode}): {listed.stderr[-500:]}"
        )
        payload = _parse_json_stdout(listed, "character list")
        rows = cast("list[dict[str, object]]", payload["characters"])
        return {str(r["entity_id"]): str(r.get("display_name") or "") for r in rows}

    before = _entities()

    created = _run_gflow(
        [
            "character",
            "create",
            "--project",
            project_id,
            "--name",
            name,
            "--face-prompt",
            os.environ.get(_FACE_ENV, _DEFAULT_FACE_PROMPT),
            "--json",
        ],
        env,
        _CREATE_TIMEOUT_S,
    )

    after = _entities()
    new_ids = set(after) - set(before)

    if created.returncode != 0:
        assert not new_ids, (
            f"a FAILED create (exit {created.returncode}) stranded {len(new_ids)} entity/entities "
            f"in project {project_id}: {sorted(new_ids)} — the rollback did not run. "
            f"STDERR: {created.stderr[-1200:]}"
        )
        return

    assert len(new_ids) == 1, (
        f"a successful create should add exactly one entity, "
        f"added {len(new_ids)}: {sorted(new_ids)}"
    )
    created_name = after[next(iter(new_ids))]
    assert created_name == name, (
        f"the new entity is named {created_name!r}, not {name!r} — the final PATCH did not land, "
        "which is exactly what an orphan looks like"
    )


# ---------------------------------------------------------------------------
# Scenario #8 — `--voice` and `--personality` actually ATTACH (create -> read-back)
# ---------------------------------------------------------------------------


def test_character_create_attaches_voice_and_personality(e2e_env: RedactedEnv) -> None:
    """Live ``create --voice --personality`` then ``show``: BOTH must survive the round trip.

    **Until this test, ``--voice`` had never been exercised end-to-end.** A repo-wide
    grep for ``--voice`` across ``tests/e2e/`` matched nothing. Every voice test in the
    suite is a unit test of the hardcoded ``VOICES`` constant — list length,
    capitalisation, the sample-URL string pattern, dataclass frozen-ness — and not one
    reaches Flow. The single test that *looks* live (``chars[0].voice == "gacrux"``)
    parses a fixture. So a voice that silently failed to attach was invisible to the
    entire suite while ``character create`` exited 0, and the sibling test that covers
    the parent-entity binding stops one field short of the voice.

    Personality is asserted **hard** here on purpose. ``test_character_personality_utf8``
    guards it as ``if shown_personality:`` — a soft check that passes vacuously when the
    read-back omits the field entirely, which is precisely the failure worth catching.

    **Voice case is compared case-INSENSITIVELY, deliberately.** The wire case of
    ``presetVoiceId`` is unverified and the repo's own two documents disagree:
    ``docs/CHARACTER.md`` calls the Capitalized UI name canonical (and flags the
    question UNVERIFIED in the same section), while ``docs/CHARACTER_RECON.md`` records
    ``presetVoiceId: "gacrux"`` from a live capture and states the preset id is the
    lowercased name. gflow normalises to Capitalized and sends that. Pinning either
    spelling would make this red for a reason that is not the defect it exists to catch
    — the defect is a voice that does not attach AT ALL. The spelling Flow actually
    returned is reported in the assertion message so a single run settles the
    contradiction with evidence instead of another opinion.

    Cost: one image generation, zero credits (no ``--body-prompt``); daily-capped.
    """
    _require_character_optin()
    project_id = _require_project()
    env = _character_env(e2e_env)
    profile = env["GFLOW_CLI_PROFILE"]
    locale = os.environ.get(_LOCALE_ENV, _DEFAULT_LOCALE)
    face = os.environ.get(_FACE_ENV, _DEFAULT_FACE_PROMPT)

    # A voice whose canonical spelling differs from its lowercase form, so the
    # read-back tells us which one Flow stored.
    voice = "Charon"
    marker = uuid.uuid4().hex[:8]
    name = f"voice-attach-{marker}"
    # Unique marker so the read-back cannot match a leftover character.
    personality = f"{_DEFAULT_PERSONALITY} — marcador {marker}"

    result = _run_gflow(
        [
            "character",
            "create",
            "--project",
            project_id,
            "--name",
            name,
            "--face-prompt",
            face,
            "--voice",
            voice,
            "--personality",
            personality,
            "--locale",
            locale,
            "--profile",
            profile,
            "--json",
        ],
        env=env,
        timeout=_CREATE_TIMEOUT_S,
    )
    assert result.returncode == 0, (
        f"character create (voice) exited {result.returncode}\n"
        f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
    )
    payload = _parse_json_stdout(result, "character create (voice)")
    created = cast(dict[str, object], payload["character"])
    entity_id = created.get("entity_id")
    assert entity_id, f"create returned empty entity_id: {created}"

    # ---- the create payload reports what gflow believes it sent ----
    created_voice = created.get("voice")
    assert created_voice, (
        f"create payload carries no voice at all: {created} — gflow was asked for "
        f"{voice!r} and reported nothing, so the PATCH never carried audioReferences"
    )

    # ---- read-back from Flow: the authoritative check ----
    show = _run_gflow(
        [
            "character",
            "show",
            "--project",
            project_id,
            "--id",
            str(entity_id),
            "--profile",
            profile,
            "--json",
        ],
        env=env,
        timeout=_SHOW_TIMEOUT_S,
    )
    assert show.returncode == 0, (
        f"character show (voice) exited {show.returncode}\n"
        f"STDOUT:\n{show.stdout}\nSTDERR:\n{show.stderr}"
    )
    shown_payload = _parse_json_stdout(show, "character show (voice)")
    shown = cast(dict[str, object], shown_payload["character"])

    # THE assertion this test exists for: Flow itself must report a voice on the
    # entity. A None here means `--voice` was accepted by the CLI, exited 0, and
    # attached nothing — the silent failure the suite could not see.
    shown_voice = shown.get("voice")
    assert shown_voice, (
        f"read-back reports NO voice on entity {entity_id}: {shown} — "
        f"`--voice {voice}` exited 0 but nothing was attached server-side"
    )
    assert str(shown_voice).casefold() == voice.casefold(), (
        f"read-back voice {shown_voice!r} is not {voice!r} (compared case-insensitively)"
    )
    # Evidence for the CHARACTER.md / CHARACTER_RECON.md contradiction: record the
    # spelling Flow returned against the spelling gflow sent. Never fails on case.
    print(  # noqa: T201 -- e2e evidence line, read from the run's captured output
        f"[voice-case-evidence] sent={voice!r} stored={shown_voice!r} "
        f"identical={shown_voice == voice}"
    )

    # ---- personality must survive too, asserted hard (no `if` guard) ----
    shown_personality = shown.get("personality")
    assert shown_personality, (
        f"read-back reports NO personality on entity {entity_id}: {shown} — "
        "`--personality` exited 0 but personalityNotes never landed"
    )
    assert shown_personality == personality, (
        f"personality corrupted on read-back: sent {personality!r}, got {shown_personality!r}"
    )


# ---------------------------------------------------------------------------
# #1811 — a slot without a media id is reported, never silently empty
# ---------------------------------------------------------------------------


async def test_saga_slot_lookup_reads_each_body_and_face_media_id(
    e2e_env: RedactedEnv, e2e_profile_dir: Path, tmp_path: Path
) -> None:
    """The saga's slot read-back on a live character (2 image generations, zero credits).

    ``_character_slot_from_entity`` is how the ``character create`` saga (``movie run``
    with entity characters on any host; ``character create`` on labs) recovers a slot's
    ids after the labs capture times out. It used to read each workflow's media id only
    from the labs listing, which answers 404 on an account served flow.google.com, so
    the body slot came back with an empty id and no file (#1811). Without the ``Zzl0ze``
    read, slot 1 here returns ``""`` and this test fails.

    The character is built with ``gflow character create`` (its ids are the input) and
    moved to Flow's Trash afterwards, and any slot image it downloaded is deleted.
    """
    from gflow_cli.api.client import FlowApiClient
    from gflow_cli.config import Settings
    from gflow_cli.paths import extension_from_magic

    _require_character_optin()
    project_id = _require_project()
    env = _character_env(e2e_env)

    created = _run_gflow(
        [
            "character",
            "create",
            "--project",
            project_id,
            "--name",
            f"e2e-media-{uuid.uuid4().hex[:8]}",
            "--face-prompt",
            os.environ.get(_FACE_ENV, _DEFAULT_FACE_PROMPT),
            "--body-prompt",
            "full body of the same woman, standing, plain studio background",
            # No --locale: flow.google.com's character editor refuses it with exit 36 (#1587).
            "--json",
        ],
        env,
        _CREATE_TIMEOUT_S,
    )
    assert created.returncode == 0, (
        f"character create exited {created.returncode}\n"
        f"STDOUT:\n{created.stdout}\nSTDERR:\n{created.stderr}"
    )
    character = cast(
        "dict[str, object]", _parse_json_stdout(created, "character create")["character"]
    )
    entity_id = str(character["entity_id"])
    workflow_ids = cast("list[str]", character["workflow_ids"])
    try:
        assert len(workflow_ids) == 2, character
        # Slot images download under tmp_path, not the user's output directory.
        settings = Settings().model_copy(update={"output_dir": tmp_path})
        async with FlowApiClient(profile_dir=e2e_profile_dir, settings=settings) as client:
            slots = [
                await client._character_slot_from_entity(  # noqa: SLF001
                    project_id=project_id, entity_id=entity_id, image_reference_index=index
                )
                for index in (0, 1)
            ]
        shown = _run_gflow(
            ["character", "show", "--project", project_id, "--id", entity_id, "--json"],
            env,
            _SHOW_TIMEOUT_S,
        )
        assert shown.returncode == 0, f"character show failed: {shown.stderr[-500:]}"
    except BaseException:
        _run_gflow(  # best effort: the assertion above is the failure to report
            ["character", "rm", "--project", project_id, "--id", entity_id, "--yes"],
            env,
            _CREATE_TIMEOUT_S,
        )
        raise
    removed = _run_gflow(
        ["character", "rm", "--project", project_id, "--id", entity_id, "--yes"],
        env,
        _CREATE_TIMEOUT_S,
    )
    assert all(slot is not None for slot in slots), slots
    found = cast("list[tuple[str, str, object]]", slots)
    assert [wf for wf, _m, _p in found] == workflow_ids, found
    media = [m for _wf, m, _p in found]
    paths = [p for _wf, _m, p in found]
    assert all(media) and media[0] != media[1], f"a slot has no media id of its own: {found}"
    # Each id must be its own slot's: the face is the entity's thumbnail, and any id the
    # editor reported at creation must come back in the same slot.
    shown_char = cast("dict[str, object]", _parse_json_stdout(shown, "character show")["character"])
    assert media[0] == shown_char["thumbnail_media_id"], (found, shown_char)
    reported = cast("list[str]", character["primary_media_ids"])
    assert all(not want or got == want for got, want in zip(media, reported, strict=True)), (
        f"a slot holds another slot's media id: read {media}, created {reported}"
    )
    # Each slot's image is downloaded: through the project's Zzl0ze media URL when the labs
    # media route answers 401 for an account with no labs session (#1940).
    assert len(paths) == 2 and all(p is not None for p in paths), found
    for path in paths:
        head = Path(str(path)).read_bytes()[:12]
        assert extension_from_magic(head) is not None, f"slot file is not an image: {head!r}"
    for path in paths:
        if path is not None:
            Path(str(path)).unlink()
    assert removed.returncode == 0, f"cleanup failed: {removed.stderr[-500:]}"
