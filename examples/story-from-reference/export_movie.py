from __future__ import annotations

import argparse
import json
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description="Export a gflow movie manifest from the example.")
    parser.add_argument("story", type=Path)
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()

    story = json.loads(args.story.read_text(encoding="utf-8"))
    lines = ["schema_version = 1"]
    for key in ("title", "project"):
        lines.append(f"{key} = {json.dumps(story[key], ensure_ascii=False)}")
    lines += ["", "[style]", f"look = {json.dumps(story['look'], ensure_ascii=False)}"]
    for shot in story["shots"]:
        lines += ["", "[[scenes]]"]
        for key in ("id", "action", "framing", "aspect", "model", "duration"):
            lines.append(f"{key} = {json.dumps(shot[key], ensure_ascii=False)}")
    args.manifest.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
