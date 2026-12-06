r"""What does one ElevenLabs sound effect cost, and how exact is its length? (#1797) Spends credits.

Plan: docs/superpowers/plans/2026-12-05-audio-spikes/PLAN.md, Task 6.

    ELEVENLABS_API_KEY=... python scripts/dev/spike_elevenlabs_sound.py

The key is read from the environment and never printed. Steps:

  1. GET /v1/user/subscription                     (free; character_count before)
  2. POST /v1/sound-generation, 2.0 s, influence 0.3  (one billed sound)
  3. GET /v1/user/subscription                     (character_count after)
  4. POST with an invalid key                       (expected 401, free)
  5. POST with duration_seconds=-1                  (expected 422, free)

The MP3 and a JSON record land in scripts/dev/_spike_out/ (gitignored).

Pre-registered readings (2026-12-05, before the run):

| Observation | Reading |
|---|---|
| debit == 2 x a per-second rate (22 for 11/s) | quota floor and dry-run quote count seconds |
| debit is a flat amount | they count generations; a run at another length decides |
| debit is 0 or the read is refused | unmeasured; #1797's pre-flight needs another source |
| ffprobe duration within +/-0.1 s of 2.0 | the live test's tolerance is +/-0.1 s |
| step 4 or 5 answers 2xx | a refusal is not where the docs put it; record the shape |
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx

API = "https://api.elevenlabs.io/v1"
OUT = Path(__file__).parent / "_spike_out"
_KEEP_HEADERS = (
    "content-type",
    "request-id",
    "x-request-id",
    "character-cost",
    "x-character-count",
)


def _subscription(client: httpx.Client) -> dict[str, object]:
    reply = client.get(f"{API}/user/subscription")
    body: dict[str, object] = reply.json() if reply.status_code == 200 else {}
    return {
        "status": reply.status_code,
        "character_count": body.get("character_count"),
        "character_limit": body.get("character_limit"),
        "tier": body.get("tier"),
        "error": None if reply.status_code == 200 else reply.text[:300],
    }


def _post(client: httpx.Client, body: dict[str, object]) -> httpx.Response:
    return client.post(f"{API}/sound-generation", json=body, timeout=120)


def _shape(reply: httpx.Response) -> dict[str, object]:
    kept = {k: v for k, v in reply.headers.items() if k.lower() in _KEEP_HEADERS}
    is_audio = reply.headers.get("content-type", "").startswith("audio/")
    return {
        "status": reply.status_code,
        "headers": kept,
        "body": None if is_audio else reply.text[:500],
    }


def _ffprobe_seconds(path: Path) -> float:
    out = subprocess.run(  # noqa: S603 - fixed executable; arguments are constructed here
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],  # noqa: S607 - ffprobe is PATH-resolved
        capture_output=True,
        text=True,
        check=True,
    )
    return float(out.stdout.strip())


def main() -> int:
    key = os.environ.get("ELEVENLABS_API_KEY")
    if not key:
        print("ELEVENLABS_API_KEY is not set", file=sys.stderr)
        return 2
    OUT.mkdir(exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    record: dict[str, object] = {"at": stamp}
    with httpx.Client(headers={"xi-api-key": key}, timeout=30) as client:
        record["before"] = _subscription(client)
        reply = _post(
            client,
            {
                "text": "a heavy wooden door kicked open",
                "duration_seconds": 2.0,
                "prompt_influence": 0.3,
            },
        )
        record["generate"] = _shape(reply)
        if reply.status_code == 200:
            mp3 = OUT / f"elevenlabs_sound_{stamp}.mp3"
            mp3.write_bytes(reply.content)
            record["file"] = {"bytes": len(reply.content)}
            try:
                record["file"]["ffprobe_seconds"] = _ffprobe_seconds(mp3)
            except (OSError, subprocess.SubprocessError, ValueError) as exc:
                record["file"]["ffprobe_error"] = type(exc).__name__
        record["after"] = _subscription(client)
        record["bad_duration"] = _shape(_post(client, {"text": "a door", "duration_seconds": -1}))
    with httpx.Client(headers={"xi-api-key": "invalid"}, timeout=30) as bad:
        record["bad_key"] = _shape(_post(bad, {"text": "a door", "duration_seconds": 1.0}))
    before, after = record["before"], record["after"]
    if isinstance(before, dict) and isinstance(after, dict):
        b, a = before.get("character_count"), after.get("character_count")
        record["debit"] = a - b if isinstance(a, int) and isinstance(b, int) else None
    (OUT / f"elevenlabs_sound_{stamp}.json").write_text(json.dumps(record, indent=2))
    print(json.dumps(record, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
