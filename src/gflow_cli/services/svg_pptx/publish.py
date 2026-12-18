"""Atomic no-clobber publication of the finished deck.

The other publishers in the codebase (video assembly, SubRip export) link a finished temporary
file and raise their own error types; this one writes bytes and reports a leftover temporary
name as a warning, so it stays here. The final name appears only complete: by hard link, or,
where the filesystem has none, by an atomic rename that never replaces.
"""

from __future__ import annotations

import contextlib
import os
import secrets
from pathlib import Path

from gflow_cli.errors import SvgConversionError
from gflow_cli.services.no_replace_rename import no_replace_rename
from gflow_cli.services.svg_pptx.limits import ROUTE


def _discard(path: Path) -> None:
    with contextlib.suppress(OSError):
        path.unlink(missing_ok=True)


def publish(data: bytes, output: Path) -> list[str]:
    """Write without replacing an existing file, even under a race; returns warnings."""
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise SvgConversionError(
            detail=f"Cannot create {output.parent}: {exc}", route=ROUTE
        ) from exc
    temp = output.with_name(f".{output.name}.{secrets.token_hex(4)}.tmp")
    try:
        temp.write_bytes(data)
    except OSError as exc:
        _discard(temp)
        raise SvgConversionError(detail=f"Cannot write {temp}: {exc}", route=ROUTE) from exc
    try:
        os.link(temp, output)
    except FileExistsError as exc:
        _discard(temp)
        raise SvgConversionError(detail=f"Output already exists: {output}", route=ROUTE) from exc
    except OSError:  # no hard links here: rename the finished file, never replacing a target
        try:
            no_replace_rename(temp, output)
        except FileExistsError as exc:
            raise SvgConversionError(
                detail=f"Output already exists: {output}", route=ROUTE
            ) from exc
        except OSError as exc:  # no atomic no-replace rename either: publish nothing
            raise SvgConversionError(detail=f"Cannot publish {output}: {exc}", route=ROUTE) from exc
        finally:
            _discard(temp)  # gone after a rename; the leftover of a refused one
        return []
    try:  # the deck is published; a leftover temporary name is only a warning
        temp.unlink(missing_ok=True)
    except OSError as exc:
        return [f"Deck written, but the temporary file {temp} could not be removed: {exc}"]
    return []
