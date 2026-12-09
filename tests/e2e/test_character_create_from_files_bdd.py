"""E2E: create a character from local images on flow.google.com, CLI and MCP (#639).

Binds ``tests/features/character_create_from_files.feature``. Selected by
``-m e2e_character``; see ``docs/E2E_TESTING.md`` § BDD-bound e2e::

    GFLOW_CLI_E2E_RUN_CHARACTER=1 GFLOW_CLI_E2E_PROFILE=<profile> \\
        uv run pytest -m e2e_character tests/e2e/test_character_create_from_files_bdd.py -v

**Why an e2e.** Offline tests model the editor's ``C4BZMd`` / ``maseQ`` / ``rzMKMb``
replies as measured. Only the real editor shows that its Upload still binds a file to the
character, that each write commits, and that the character reads back with every field.
The MCP twin is a separate surface, so it gets its own scenario.

**Cost.** $0: a project create, uploads, edits and reads; nothing is generated. Every run
leaves throwaway projects (named ``e2e character from files``) and their characters.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from gflow_cli.mcp import character_tools

scenarios("../features/character_create_from_files.feature")

_RUN_ENV = "GFLOW_CLI_E2E_RUN_CHARACTER"


@pytest.fixture
def world(tmp_path: Path) -> dict[str, Any]:
    if os.environ.get(_RUN_ENV, "").strip() != "1":
        pytest.skip(f"set {_RUN_ENV}=1 to run the character e2e tests")
    return {"tmp": tmp_path}


def _gflow(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed argv, our own CLI
        [sys.executable, "-m", "gflow_cli", *args, "--profile", env["GFLOW_CLI_PROFILE"], "--json"],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=900,
        check=False,
    )


def _ok(proc: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-2000:]
    return json.loads(proc.stdout)


def _images(tmp: Path) -> tuple[Path, Path]:
    """Two distinct portrait-shaped JPEGs; the editor binds whatever is uploaded."""
    from PIL import Image

    portrait, body = tmp / "portrait.jpg", tmp / "body.jpg"
    Image.new("RGB", (720, 1280), (180, 120, 90)).save(portrait, quality=90)
    Image.new("RGB", (720, 1280), (60, 90, 150)).save(body, quality=90)
    return portrait, body


@given("a throwaway project")
def _project(world: dict[str, Any], e2e_env: dict[str, str]) -> None:
    payload = _ok(_gflow(e2e_env, "project", "create", "--name", "e2e character from files"))
    world["project"] = str(payload["project_id"])


@when(
    parsers.parse(
        'the CLI creates "{name}" from a portrait and a body image with voice "{voice}" '
        'and personality "{pers}"'
    )
)
def _cli_create(
    world: dict[str, Any], e2e_env: dict[str, str], name: str, voice: str, pers: str
) -> None:
    portrait, body = _images(world["tmp"])
    world["proc"] = _gflow(
        e2e_env,
        "character",
        "create",
        "--project",
        world["project"],
        "--name",
        name,
        "--image",
        str(portrait),
        "--body-image",
        str(body),
        "--voice",
        voice,
        "--personality",
        pers,
    )


@when(
    parsers.parse(
        'the MCP create tool builds "{name}" from a portrait and a body image with voice '
        '"{voice}" and personality "{pers}"'
    )
)
def _mcp_create(
    world: dict[str, Any],
    e2e_env: dict[str, str],
    e2e_profile_dir: Path,
    name: str,
    voice: str,
    pers: str,
) -> None:
    del e2e_profile_dir  # selects the real authenticated gflow home
    portrait, body = _images(world["tmp"])
    world["mcp"] = asyncio.run(
        character_tools.gflow_character_create(
            project=world["project"],
            name=name,
            image=str(portrait),
            body_image=str(body),
            voice=voice,
            personality=pers,
            profile=e2e_env["GFLOW_CLI_PROFILE"],
        )
    )


@then("the command succeeds")
def _succeeds(world: dict[str, Any]) -> None:
    payload = _ok(world["proc"])
    assert len(payload["character"]["workflow_ids"]) == 2, payload


@then("the tool succeeds")
def _tool_succeeds(world: dict[str, Any]) -> None:
    result = world["mcp"]
    assert result["status"] == "ok", result
    assert len(result["character"]["workflow_ids"]) == 2, result


@then(
    parsers.parse(
        'listing the project shows "{name}" with voice "{voice}", {n:d} images '
        'and personality "{pers}"'
    )
)
def _listed(
    world: dict[str, Any], e2e_env: dict[str, str], name: str, voice: str, n: int, pers: str
) -> None:
    # Reads lag writes, so the listing is polled (never the create) for a bounded window.
    want = (voice, n, pers)
    deadline = time.monotonic() + 90
    while True:
        payload = _ok(_gflow(e2e_env, "character", "list", "--project", world["project"]))
        matches = [c for c in payload["characters"] if c["display_name"] == name]
        got = [(c["voice"], len(c["workflow_ids"]), c["personality"]) for c in matches]
        if got == [want] or time.monotonic() >= deadline:
            break
        time.sleep(10)
    assert len(matches) == 1, payload["characters"]
    assert got == [want], payload["characters"]


@when("the CLI creates a character from a local image and moves it to Trash")
def _cli_create_and_trash(world: dict[str, Any], e2e_env: dict[str, str]) -> None:
    portrait, _ = _images(world["tmp"])
    created = _ok(
        _gflow(
            e2e_env,
            "character",
            "create",
            "--project",
            world["project"],
            "--name",
            "ArchiveProbe",
            "--image",
            str(portrait),
        )
    )
    world["archived_entity"] = str(created["character"]["entity_id"])
    world["rm_proc"] = _gflow(
        {**e2e_env, "GFLOW_CLI_FLOW_HOST": "auto"},
        "character",
        "rm",
        "--project",
        world["project"],
        "--id",
        world["archived_entity"],
    )


@then("it cannot be listed, shown or resolved by name, and restoring it brings it back")
def _assert_trashed_then_restore(world: dict[str, Any], e2e_profile_dir: Path) -> None:
    asyncio.run(_verify_archive_and_restore(world, e2e_profile_dir))


async def _verify_archive_and_restore(world: dict[str, Any], e2e_profile_dir: Path) -> None:
    from gflow_cli.api.character import CharacterNotFoundError
    from gflow_cli.api.client import FlowApiClient
    from gflow_cli.api.image import GenerateImageRequest
    from gflow_cli.api.transports import migrated_character, migrated_composer
    from gflow_cli.api.transports._mc_common import guard_promo
    from gflow_cli.errors import ReferenceNotFoundError
    from gflow_cli.services.mentions import resolve_and_apply

    project, entity = world["project"], world["archived_entity"]
    async with FlowApiClient(profile_dir=e2e_profile_dir) as client:

        async def wait_for_visibility(present: bool) -> None:
            async with asyncio.timeout(migrated_character.READ_SETTLE_S):
                while True:
                    active = await client.list_characters(project)
                    if any(char.entity_id == entity for char in active) == present:
                        return
                    await asyncio.sleep(3)

        restore_needed = False
        try:
            assert _ok(world["rm_proc"])["trashed"]["entity_id"] == entity
            restore_needed = True
            await wait_for_visibility(False)
            with pytest.raises(CharacterNotFoundError):
                await client.get_character(project, entity_id=entity)
            with pytest.raises(ReferenceNotFoundError, match="@ArchiveProbe"):
                await resolve_and_apply(
                    client,
                    GenerateImageRequest(prompt="@ArchiveProbe stands in a studio"),
                    path="image",
                    project_id=project,
                    tool_specs=(),
                )
        finally:
            if restore_needed:
                # Restore only this character's Trash tile. Its hover bar is found by
                # the `undo` icon, so the step does not depend on the UI language.
                page = await client._checkout_page()  # noqa: SLF001
                try:
                    # #1898: the bonus-credit promo's backdrop otherwise takes the hover.
                    await guard_promo(page)
                    url = migrated_composer.MIGRATED_PROJECT_URL.format(project_id=project)
                    await page.goto(url + "/trash", wait_until="domcontentloaded", timeout=45_000)
                    name = page.get_by_text("ArchiveProbe", exact=True)
                    await name.wait_for(timeout=30_000)
                    tile = page.locator("flow-character-tile").filter(has=name)
                    await tile.hover()
                    button = tile.locator("flow-trash-hotbar button:has(mat-icon:text-is('undo'))")
                    await migrated_composer.rpc_reply(
                        page, migrated_character.PATCH_RPC, button.click, timeout_s=45.0, write=True
                    )
                finally:
                    client._checkin_page(page)  # noqa: SLF001
        await wait_for_visibility(True)
