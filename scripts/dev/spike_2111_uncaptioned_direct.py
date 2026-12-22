"""Does direct ``ogiZ0b`` accept one same-project, uncaptioned image reference? (#2111 gap 2)

Seeds an image in PROJECT, drops its catalogued caption, then runs ``image i2i`` with each
model after lifting the in-project route gate in-process. Costs 0 Veo credits (images only).

    GFLOW_CLI_DB_PATH=<scratch.db> uv run python <this file> PROFILE PROJECT OUT_DIR
"""

import json
import os
import sqlite3
import sys

from click.testing import CliRunner

from gflow_cli.api import generation_route
from gflow_cli.cli import main

PROFILE, PROJECT, OUT = sys.argv[1:4]
MODELS = ("nano-pro", "nano2-lite", "nano3")


def run(*args: str) -> tuple[int, dict, str]:
    result = CliRunner().invoke(main, [*args, "--profile", PROFILE, "--out", OUT, "--json"])
    start = result.stdout.find("{")
    payload = json.JSONDecoder().raw_decode(result.stdout[start:])[0] if start >= 0 else {}
    return result.exit_code, payload, result.output[-600:]


code, seed, tail = run("image", "t2i", "a red lighthouse on a cliff", "--project", PROJECT)
assert code == 0, f"seed failed: {code} {tail}"
media_id = seed["images"][0]["media_name"]
with sqlite3.connect(os.environ["GFLOW_CLI_DB_PATH"]) as db:
    (meta,) = db.execute(
        "SELECT metadata_json FROM assets WHERE flow_media_id = ?", (media_id,)
    ).fetchone()
    data = json.loads(meta)
    data.pop("display_name", None)
    db.execute(
        "UPDATE assets SET metadata_json = ? WHERE flow_media_id = ?", (json.dumps(data), media_id)
    )

generation_route._model_shape_measured = lambda request: True
for model in MODELS:
    code, payload, tail = run(
        "image", "i2i", "the same scene at night", "--ref", media_id,
        "--project", PROJECT, "--model", model, "--aspect", "9:16",
    )  # fmt: skip
    ok = code == 0 and len(payload.get("images") or []) == 1
    print(f"RESULT model={model} exit={code} ok={ok} route={payload.get('route')}")
    if not ok:
        print("RESULT tail:", tail.replace("\n", " | "))
