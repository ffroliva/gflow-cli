from __future__ import annotations

import argparse
import json
import re
import tempfile
from pathlib import Path

from gflow_cli.errors import ConfigurationError
from gflow_cli.movie_manifest import MovieManifest


def toml_assignment(key: str, value: object) -> str:
    bare_key = key if re.fullmatch(r"[A-Za-z0-9_-]+", key) else toml_value(key)
    return f"{bare_key} = {toml_value(value)}"


def toml_value(value: object) -> str:
    if isinstance(value, dict):
        fields = ", ".join(toml_assignment(key, item) for key, item in value.items())
        return f"{{ {fields} }}"
    if isinstance(value, list):
        return "[" + ", ".join(toml_value(item) for item in value) + "]"
    if value is None:
        raise ValueError("TOML has no null value. Omit the optional field instead.")
    return json.dumps(value, ensure_ascii=False, allow_nan=False).replace("\x7f", r"\u007f")


def render_manifest(story: dict[str, object]) -> str:
    shots = story.pop("shots", None)
    if not isinstance(shots, list) or not all(isinstance(shot, dict) for shot in shots):
        raise ValueError("shots must be a JSON array of objects")
    style = story.pop("style", {})
    if not isinstance(style, dict):
        raise ValueError("style must be a JSON object")
    if "look" in story:
        look = story.pop("look")
        if "look" in style and style["look"] != look:
            raise ValueError("Use one look value, at the top level or under style.")
        style = {"look": look, **style}

    lines = [toml_assignment("schema_version", story.pop("schema_version", 1))]
    lines.extend(toml_assignment(key, value) for key, value in story.items())
    lines += ["", "[style]"]
    lines.extend(toml_assignment(key, value) for key, value in style.items())
    for shot in shots:
        lines += ["", "[[scenes]]"]
        lines.extend(
            toml_assignment(key, value)
            for key, value in shot.items()
            if key not in {"inspired_by", "narration"}
        )
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Export a gflow movie manifest from the example.")
    parser.add_argument("story", type=Path)
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()

    try:
        story = json.loads(args.story.read_text(encoding="utf-8"))
        if not isinstance(story, dict):
            raise ValueError("story must be a JSON object")
        manifest = render_manifest(story)
        # Validate with the same parser the movie command uses before changing the output.
        args.manifest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=args.manifest.parent) as folder:
            candidate = Path(folder) / "movie.toml"
            candidate.write_text(manifest, encoding="utf-8", newline="\n")
            MovieManifest.from_toml_path(candidate)
            candidate.replace(args.manifest)
    except (ConfigurationError, OSError, ValueError) as exc:
        parser.error(f"{args.story}: {exc}")


if __name__ == "__main__":
    main()
