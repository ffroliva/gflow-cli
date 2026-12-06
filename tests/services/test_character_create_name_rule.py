"""Both character-create services apply the name rule before any Flow call (#1808)."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from gflow_cli.display_names import NameRuleError
from gflow_cli.services.character_create import character_create, character_create_from_files

_BAD = "a\u202eb"


async def test_character_create_refuses_the_name_before_any_flow_call(tmp_path: Path) -> None:
    client: Any = MagicMock()
    with pytest.raises(NameRuleError):
        await character_create(
            client,
            MagicMock(),
            profile_name="p",
            profile_dir=tmp_path,
            project_id="pid",
            name=_BAD,
            face=MagicMock(),
        )
    assert client.method_calls == []


async def test_character_create_from_files_refuses_the_name_before_any_flow_call(
    tmp_path: Path,
) -> None:
    client: Any = MagicMock()
    with pytest.raises(NameRuleError):
        await character_create_from_files(
            client,
            MagicMock(),
            profile_name="p",
            profile_dir=tmp_path,
            project_id="pid",
            name=_BAD,
            portrait=tmp_path / "face.png",
        )
    assert client.method_calls == []
