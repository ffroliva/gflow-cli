"""Spike (#2376): one Lyria 4 song over the two tool calls the Flow Music site sends.

For Lyria 4 the site does not send ``audio__create_song``. It calls ``lyria__write_song_plan`` and
then ``lyria__generate_song`` in the same conversation. This prints the balance after each step.
Spends the credits of one song. Prints no token.

    uv run python scripts/dev/spike_flow_music_lyria4.py PROFILE_DIR [M:SS]
"""

from __future__ import annotations

import json
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from gflow_cli.auth.flow_music import FLOW_MUSIC_SITE, ensure_valid_music_session
from gflow_cli.services.sound_generators import flow_music as fm


def call(client: Any, tool: str, args: dict[str, Any], conversation: str | None) -> tuple[Any, str]:
    body: dict[str, Any] = {
        "part": {
            "tool_name": tool,
            "args": args,
            "part_kind": "tool-call",
            "tool_call_id": str(uuid.uuid4()),
        },
        "client_context": {
            "song_queue": [],
            "selected_model": "Lyria 4",
            "lyrics_id_map": {},
            "ghostwriter_version": "standard",
            "onboarding_variant": None,
            "client_platform": "web",
        },
    }
    if conversation:
        body["conversation_id"] = conversation
    start = time.monotonic()
    reply = client.post(f"{FLOW_MUSIC_SITE}/__api/producer/tool-call", json=body)
    print(tool, "HTTP", reply.status_code, reply.text[:300])
    reply.raise_for_status()
    result: Any = None
    event = ""
    url = f"{FLOW_MUSIC_SITE}/__api/messages/{reply.json()['job_id']}/stream"
    with client.stream("GET", url, params={"last_id": "0", "tool_progress": "true"}) as stream:
        for line in fm._lines_until(stream, start + 300):
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data = json.loads(line[5:])
                if event == "conversation_id":
                    conversation = data["id"]
                elif event == "error":
                    print("  error", json.dumps(data)[:600])
                for part in data.get("parts") or []:
                    if part.get("part_kind") == "tool-return":
                        result = part["content"]
            elif line == "" and event == "final":
                break
    print(f"  {time.monotonic() - start:.1f}s", json.dumps(result)[:2500])
    return result, conversation or ""


def main() -> None:
    length = sys.argv[2] if len(sys.argv) > 2 else "0:15"
    session = ensure_valid_music_session(Path(sys.argv[1]), skew_s=900)
    with fm._api_client(session, None) as client:
        before = fm._read_tokens_best_effort(client)
        intent = f"calm ambient felt piano, soft warm pads, slow tempo, length {length}"
        plan, conversation = call(
            client,
            "lyria__write_song_plan",
            {
                "user_intent": f"{intent}, instrumental, no vocals",
                "reference_clip_ids": [],
                "region_edits": [],
                "title": "calm-cue",
            },
            None,
        )
        planned = fm._read_tokens_best_effort(client)
        print("tokens: plan", (before or 0) - (planned or 0))
        song, _ = call(
            client,
            "lyria__generate_song",
            {"song_plan_id": plan["song_plan_id"], "prompt_strength": 1},
            conversation,
        )
        start = time.monotonic()
        generator = fm.FlowMusicSoundGenerator(poll_timeout_s=300)
        if song.get("operation_id"):
            generator._wait_for_operation(client, song["operation_id"])
        audio = generator._wait_for_clip_url(client, song["clip_id"])
        print(f"clip ready after {time.monotonic() - start:.1f}s", audio)
        for _ in range(12):  # the debit can land after the clip
            spent = (planned or 0) - (fm._read_tokens_best_effort(client) or 0)
            print(f"tokens: song {spent} at {time.monotonic() - start:.1f}s after the reply")
            if spent:
                break
            time.sleep(1)
        clips = client.post(
            f"{FLOW_MUSIC_SITE}/__api/clips", json={"clip_ids": [song["clip_id"]]}
        ).json()["clips"]
        clip = clips[song["clip_id"]]
        keys = ("op_type", "operation", "duration", "has_vocals", "lyrics", "allow_public_use")
        print("clip", json.dumps({k: clip.get(k) for k in keys})[:1500])


if __name__ == "__main__":
    main()
