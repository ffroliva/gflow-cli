"""Read opt-in Chrome profile labels, never an authorization source for Flow."""

from __future__ import annotations

import asyncio
import os
import stat
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

SOCKET = Path.home() / "chat-aggregator/server/data/gflow/profiles.sock"


class ChromeProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: str = Field(min_length=1, max_length=80)
    profile: str = Field(min_length=1, max_length=80)
    email: str = Field(max_length=254, pattern=r"^(?:[^@\s]+@[^@\s]+)?$")
    busy: bool


_PROFILES = TypeAdapter(list[ChromeProfile])


async def active_profiles() -> list[dict[str, str | bool]] | None:
    """None means disconnected. An empty list means no profiles are sharing."""
    if os.name != "posix":
        return None
    try:
        folder = SOCKET.parent.lstat()
        sock = SOCKET.lstat()
        if (
            not stat.S_ISDIR(folder.st_mode)
            or folder.st_mode & 0o077
            or not stat.S_ISSOCK(sock.st_mode)
            or folder.st_uid != os.getuid()
            or sock.st_uid != os.getuid()
        ):
            return None
        async with asyncio.timeout(1):
            reader, writer = await asyncio.open_unix_connection(SOCKET)
            try:
                payload = await reader.readline()
            finally:
                writer.close()
                await writer.wait_closed()
        profiles = _PROFILES.validate_json(payload)
        if len({item.id for item in profiles}) != len(profiles):
            return None
        return [item.model_dump() for item in profiles]
    except (OSError, ValueError):
        return None
