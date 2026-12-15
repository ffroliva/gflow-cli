"""``ImageSource`` over the local filesystem and ``data:`` URIs, confined to the SVG's folder."""

from __future__ import annotations

import base64
import binascii
import os
import re
from pathlib import Path, PurePosixPath, PureWindowsPath

from gflow_cli.services.svg_pptx import limits


class FilesystemImageSource:
    """Reads an ``<image>`` href from a ``data:`` URI or from beside the SVG, nowhere else."""

    def read(self, href: str, svg_dir: Path) -> bytes | None:
        if href.startswith("data:"):
            header, _, payload = href.partition(",")
            if ";base64" not in header:
                return None
            try:
                return base64.b64decode(payload, validate=False)
            except (binascii.Error, ValueError):
                return None
        if not href or re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", href):
            return None  # remote or other scheme: never fetched
        windows = PureWindowsPath(href)
        if href[0] in "/\\" or windows.drive or windows.root or PurePosixPath(href).is_absolute():
            # //host/share or \\host\share is a UNC path on Windows, and resolving it can open
            # an SMB connection; refuse every rooted reference before touching the filesystem.
            return None
        candidate = (svg_dir / href).resolve()
        if not candidate.is_relative_to(svg_dir) or not candidate.is_file():
            return None
        try:
            with candidate.open("rb") as handle:  # one handle: the size check and the read agree
                if os.fstat(handle.fileno()).st_size > limits.MAX_IMAGE_BYTES:
                    return None
                data = handle.read(limits.MAX_IMAGE_BYTES + 1)  # a file that grew is still capped
        except OSError:
            return None
        return None if len(data) > limits.MAX_IMAGE_BYTES else data
