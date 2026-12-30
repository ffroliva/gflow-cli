"""Live E2E: Flow project collections lifecycle (list, create, rename, delete — 0 credits).

Needs ``GFLOW_CLI_E2E_PROFILE`` and ``GFLOW_CLI_E2E_PROJECT`` (an existing project of
that profile). Creates a temporary nested collection, verifies idempotent re-create,
renames the child, verifies listing, and deletes the temporary root in a ``finally``
block so the project keeps no test folders.

**Costs ZERO credits.** The ``e2e_image`` test draws one image from the daily quota
(``-m e2e_image``); the ``e2e_auth`` tests draw none.

    GFLOW_CLI_E2E_PROFILE=<profile-name> GFLOW_CLI_E2E_PROJECT=<project-uuid> \\
        uv run pytest -m e2e_auth -v tests/e2e/test_collections_e2e.py
"""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from gflow_cli.cli import main
from gflow_cli.config import reset_settings

pytestmark = pytest.mark.e2e  # cost tiers are per test: one of them generates


def _pinned_project() -> str:
    pid = os.environ.get("GFLOW_CLI_E2E_PROJECT", "").strip()
    if not pid:
        pytest.skip("GFLOW_CLI_E2E_PROJECT must name an existing Flow project id")
    return pid


def _invoke_json(runner: CliRunner, args: list[str]) -> dict[str, Any]:
    res = runner.invoke(main, [*args, "--json"])
    assert res.exit_code == 0, (
        f"gflow {' '.join(args)} failed (exit {res.exit_code}):\n{res.output}"
    )
    return json.loads(res.stdout)  # warnings go to stderr


@pytest.mark.e2e_auth
def test_e2e_collections_roundtrip_zero_credits(
    e2e_profile_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """List, create nested path, idempotent re-create, rename, and delete with cleanup."""
    project_id = _pinned_project()
    profile = e2e_profile_dir.name.removeprefix("profile_")
    monkeypatch.setenv("GFLOW_CLI_HOME", str(e2e_profile_dir.parent))
    reset_settings()

    runner = CliRunner()
    suffix = uuid.uuid4().hex[:8]
    root_name = f"gflow-e2e-{suffix}"
    nested_path = f"{root_name}/child"
    renamed_child = f"child-renamed-{suffix}"
    created_root_id: str | None = None

    try:
        listed = _invoke_json(
            runner, ["collection", "list", "--project", project_id, "--profile", profile]
        )
        assert listed["status"] == "ok"
        assert listed["charged"] == "no"
        assert isinstance(listed["collections"], list)

        created = _invoke_json(
            runner,
            ["collection", "create", nested_path, "--project", project_id, "--profile", profile],
        )
        assert created["status"] == "ok"
        assert created["created"] is True
        assert created["collection"]["path"] == nested_path
        child_id = created["collection"]["collection_id"]
        created_root_id = created["collection"]["parent_collection_id"]
        assert created_root_id

        again = _invoke_json(
            runner,
            ["collection", "create", nested_path, "--project", project_id, "--profile", profile],
        )
        assert again["created"] is False
        assert again["collection"]["collection_id"] == child_id

        renamed = _invoke_json(
            runner,
            [
                "collection",
                "rename",
                child_id,
                renamed_child,
                "--project",
                project_id,
                "--profile",
                profile,
            ],
        )
        assert renamed["collection"]["title"] == renamed_child
        assert renamed["collection"]["path"] == f"{root_name}/{renamed_child}"

        subtree = _invoke_json(
            runner,
            [
                "collection",
                "list",
                "--project",
                project_id,
                "--profile",
                profile,
                "--collection",
                root_name,
            ],
        )
        paths = [c["path"] for c in subtree["collections"]]
        assert root_name in paths
        assert f"{root_name}/{renamed_child}" in paths
    finally:
        if not created_root_id:  # a create can fail after the root was saved
            found = runner.invoke(
                main,
                ["collection", "list", "--project", project_id, "--profile", profile, "--json"],
            )
            if found.exit_code == 0:
                created_root_id = next(
                    (
                        c["collection_id"]
                        for c in json.loads(found.output)["collections"]
                        if c["path"] == root_name
                    ),
                    None,
                )
        if created_root_id:
            cleanup = runner.invoke(
                main,
                [
                    "collection",
                    "delete",
                    created_root_id,
                    "--project",
                    project_id,
                    "--profile",
                    profile,
                    "--yes",
                    "--json",
                ],
            )
            assert cleanup.exit_code == 0, f"Cleanup failed: {cleanup.output}"


@pytest.mark.e2e_image
def test_e2e_local_folders_follow_the_collection(
    e2e_profile_dir: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Generate into a collection, rename it, delete it: the file follows, then is flagged.

    Costs no credits and draws one image of the daily quota.
    """
    project_id = _pinned_project()
    profile = e2e_profile_dir.name.removeprefix("profile_")
    monkeypatch.setenv("GFLOW_CLI_HOME", str(e2e_profile_dir.parent))
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path))
    reset_settings()
    runner = CliRunner()
    scope = ["--project", project_id, "--profile", profile]
    name = f"gflow-e2e-{uuid.uuid4().hex[:8]}"
    collection_id: str | None = None
    try:
        image = _invoke_json(
            runner, ["image", "t2i", "a plain red cube", *scope, "--collection", name]
        )
        collection_id = image["collection"]["collection_id"]
        saved = list((tmp_path / name).iterdir())
        assert len(saved) == 1

        _invoke_json(runner, ["collection", "rename", collection_id, f"{name}-b", *scope])
        renamed = tmp_path / f"{name}-b" / saved[0].name
        assert renamed.is_file() and not saved[0].exists()

        _invoke_json(runner, ["collection", "delete", collection_id, *scope, "--yes"])
        collection_id = None
        listed = _invoke_json(runner, ["collection", "list", *scope])
        assert str(renamed) in [e["local_path"] for e in listed["out_of_sync"]]
        assert renamed.is_file()
    finally:
        if collection_id:
            runner.invoke(main, ["collection", "delete", collection_id, *scope, "--yes"])


@pytest.mark.e2e_auth
async def test_e2e_mcp_twins_upload_move_rename_delete(
    e2e_profile_dir: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The MCP tools, each call relying on the one before: no waits, no duplicates.

    0 credits and no image quota. The project gets one test image, left in its Trash.
    """
    from PIL import Image

    from gflow_cli.mcp import collection_tools as mcp

    project = _pinned_project()
    profile = e2e_profile_dir.name.removeprefix("profile_")
    monkeypatch.setenv("GFLOW_CLI_HOME", str(e2e_profile_dir.parent))
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path))
    reset_settings()
    name = f"gflow-e2e-{uuid.uuid4().hex[:8]}"
    picture = tmp_path / f"{name}.png"
    Image.effect_noise((256, 256), 80).convert("RGB").save(picture)  # new bytes: no dedupe

    async def where(media_id: str) -> str | None:
        listed = await mcp.gflow_list_collections(project, profile=profile, include_items=True)
        for item in listed["items"]:
            if media_id in (item["item_id"], item["primary_media_id"]):
                return item.get("collection_path") or ""
        return None

    root_id: str | None = None
    try:
        first = await mcp.gflow_create_collection(project, name, profile=profile)
        assert first.get("created") is True, first
        root_id = first["collection"]["collection_id"]
        again = await mcp.gflow_create_collection(project, name, profile=profile)
        assert again["created"] is False, again
        assert again["collection"]["collection_id"] == root_id

        uploaded = await mcp.gflow_upload_image(
            str(picture), project=project, collection=f"{name}/in", profile=profile
        )
        media_id = uploaded["media_id"]
        assert await where(media_id) == f"{name}/in"

        moved = await mcp.gflow_move_to_collection(project, [media_id], "", profile=profile)
        assert moved["moved_count"] == 1, moved
        assert await where(media_id) == ""
        await mcp.gflow_move_to_collection(project, [media_id], f"{name}/in", profile=profile)
        renamed = await mcp.gflow_rename_collection(project, f"{name}/in", "out", profile=profile)
        assert renamed["collection"]["path"] == f"{name}/out", renamed
        assert await where(media_id) == f"{name}/out"

        # A bare nested title is not a path: it must be refused, never resolved.
        refused = await mcp.gflow_delete_collection(project, "out", profile=profile, confirm=True)
        assert refused["status"] != "ok", refused

        deleted = await mcp.gflow_delete_collection(project, root_id, profile=profile, confirm=True)
        assert deleted["status"] == "ok", deleted
        root_id = None
        assert await where(media_id) is None
        assert picture.is_file()
    finally:
        if root_id:
            await mcp.gflow_delete_collection(project, root_id, profile=profile, confirm=True)


@pytest.mark.e2e_image
def test_e2e_an_image_inside_a_collection_is_a_reference(
    e2e_profile_dir: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``i2i --ref <media id>`` of an image in a folder, with its local file still catalogued.

    Flow's picker does not show such an image, so the request must go direct (#2332). Costs no
    credits and draws one image of each model's daily quota.
    """
    from PIL import Image

    project_id = _pinned_project()
    profile = e2e_profile_dir.name.removeprefix("profile_")
    monkeypatch.setenv("GFLOW_CLI_HOME", str(e2e_profile_dir.parent))
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path))
    reset_settings()
    runner = CliRunner()
    scope = ["--project", project_id, "--profile", profile]
    name = f"gflow-e2e-{uuid.uuid4().hex[:8]}"
    picture = tmp_path / f"{name}.png"
    Image.effect_noise((256, 256), 80).convert("RGB").save(picture)
    collection_id: str | None = None
    try:
        uploaded = _invoke_json(
            runner, ["image", "upload", str(picture), *scope, "--collection", f"{name}/in"]
        )
        collection_id = _invoke_json(runner, ["collection", "create", name, *scope])["collection"][
            "collection_id"
        ]
        for model in ("nano2", "nano3", "nano2-lite"):
            made = _invoke_json(
                runner,
                ["image", "i2i", "tint it red", "--ref", uploaded["media_id"], "--model", model]
                + [*scope, "--aspect", "9:16", "--collection", f"{name}/in"],
            )
            assert made["route"] == "direct", model
            assert made["collection"]["moved_count"] == 1, model
    finally:
        if collection_id:
            runner.invoke(main, ["collection", "delete", collection_id, *scope, "--yes"])
