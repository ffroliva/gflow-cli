r"""Flow Music: direct tool call, per-song debit and clarifying questions (#1539).

Findings: docs/superpowers/spikes/2026-12-06-flow-music-open-questions.md

    python scripts/dev/spike_flow_music_open_questions.py self-check        # $0, offline
    python scripts/dev/spike_flow_music_open_questions.py bundle            # $0, signed out
    python scripts/dev/spike_flow_music_open_questions.py read --profile P  # $0, reads only
    python scripts/dev/spike_flow_music_open_questions.py tool-call --profile P   # ONE song
    python scripts/dev/spike_flow_music_open_questions.py conversation --profile P  # fallback

`bundle` downloads the public JavaScript chunks and records the code around the tool-call,
compose and clarifying-question paths. `read` reads the balance, the tier and the tool list.
`tool-call` reads the balance, sends one `POST /__api/producer/tool-call` with
`audio__create_song`, follows the job's event stream, fetches the clip record and the `.m4a`,
runs ffprobe, and reads the balance twice more. `conversation` is the fallback: one chat
message with question options switched off. The session is taken from the profile's cookies
after the page has loaded under the profile's ProfileLease (the page renews it itself).

`--session-stdin` takes the session from another browser that is already signed in to Flow
Music instead: a line `SESSION:<base64 JSON with access_token>` on stdin, piped straight from
that browser's script so the token never reaches a terminal. No refresh happens on this route,
so the other browser's stored session is never rotated. `self-check` runs the event-stream
parser and the lyrics-id derivation against fixed samples ($0, no network).

Everything lands in scripts/dev/_spike_out/ (gitignored). Tokens, cookies and secret-named
fields are never printed or written.

Pre-registered readings (2026-12-06, before the billed run):

| Observation | Reading |
|---|---|
| tool-call 2xx `job_id`; stream has `audio__create_song` success | direct call works, no agent |
| clip record `sound_prompt` equals the one sent | the prompt reaches the model unedited |
| tool-call 400/422, balance unchanged | wrong body shape, unbilled: fix it, do not fall back |
| tool-call 401/403, balance unchanged | refused and unbilled: use the fallback |
| clip within 30 +/- 5 s with `[End - 0:30]` lyrics | the compose form's length control works |
| clip far from 30 s | the length marker is a hint, not a cap |
| balance drop D tokens around exactly one song | per-song debit is D tokens (D / 12 credits) |
| fallback reply carries an `<options>` block | the agent asks even with options off |
| fallback reply calls `audio__create_song` | a fully specified prompt generates directly |
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import re
import shutil
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import httpx
from playwright.async_api import async_playwright

from gflow_cli.auth import profile_dir as resolve_profile_dir  # noqa: E402
from gflow_cli.browser_manager import channel_for_profile  # noqa: E402
from gflow_cli.profile_lease import ProfileLease  # noqa: E402

SITE = "https://www.flowmusic.app"
OUT = Path(__file__).parent / "_spike_out"
_SECRET = re.compile(r"access_token|refresh_token|provider_|secret|password|apikey|cookie", re.I)
# The web client derives lyrics_id as a UUIDv5 of the lyrics text in this namespace.
_LYRICS_NS = uuid.UUID("b8f9e3a1-7c2d-4f5e-9a8b-1c3d5e7f9a2b")
_INSTRUMENTAL = "[Instrumental]"
_BUNDLE_MARKERS = {
    "tool_call_route": r"sendToolCall:e=>",
    "tool_call_body": r"async doToolCall\(e\)",
    "direct_method_map": r"generateSong:\"audio__create_song\"",
    "direct_song_args": r"function k\(e,t\)\{var r,n,i;let s=null!=\(r=e\.lyrics\)",
    "compose_tool_name": r"case\"create\":return\"audio__create_song\"",
    "compose_args": r"_constructCreateArgs\(e,t\)\{",
    "lyrics_id": r"lyricsIdFromLyricsText\(e\)\{",
    "client_context": r"async getClientContext\(\)\{",
    "clarifying_context": r"supports_question_options:!0",
    "clarifying_setting": r"k5\(\[\"off\",\"questionnaire\"\]\)",
    "options_parser": r"<options\\b",
    "quick_reply": r"async sendQuickReply\(e,t\)",
    "send_message_body": r"producer\.sendMessage\(\{conversation_id",
    "tool_list_route": r"tools:\(\)=>this\.Fetch\(\"get\",\"/producer/tools\"",
}


def _stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%d_%H%M%S")


def scrub(value: Any, key: str = "") -> Any:
    if isinstance(value, dict):
        return {k: scrub(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v, key) for v in value]
    if isinstance(value, str) and (
        _SECRET.search(key) or (value.startswith("eyJ") and value.count(".") >= 2)
    ):
        return "<redacted>"
    return value


def _save(name: str, record: dict[str, Any]) -> Path:
    OUT.mkdir(exist_ok=True)
    path = OUT / f"flow_music_open_questions_{name}_{_stamp()}.json"
    path.write_text(json.dumps(scrub(record), indent=2), encoding="utf-8")
    return path


# --- bundle ($0) -------------------------------------------------------------------------


def bundle() -> dict[str, Any]:
    seen: set[str] = set()
    texts: dict[str, str] = {}
    with httpx.Client(follow_redirects=True, timeout=30) as client:
        html = client.get(SITE + "/").text
        pending = [urljoin(SITE + "/", s) for s in re.findall(r'src="([^"]+\.js)"', html)]
        while pending and len(seen) < 400:
            url = pending.pop()
            if url in seen:
                continue
            seen.add(url)
            try:
                text = client.get(url).text
            except httpx.HTTPError:
                continue
            texts[url.rsplit("/", 1)[-1]] = text
            for ref in re.findall(r'["\'`]([A-Za-z0-9_/\-.]*?[A-Za-z0-9_-]+\.js)["\'`]', text):
                nxt = urljoin(url, ref)
                if "flowmusic" in nxt and nxt not in seen:
                    pending.append(nxt)
    found: dict[str, Any] = {}
    for label, pattern in _BUNDLE_MARKERS.items():
        hits = []
        for name, text in texts.items():
            for m in re.finditer(pattern, text):
                hits.append({"chunk": name, "excerpt": text[m.start() : m.start() + 700]})
        found[label] = hits[:3]
    return {"chunks_read": len(texts), "markers": found}


# --- session and reads --------------------------------------------------------------------


async def session_for(profile: str) -> dict[str, Any]:
    sys.path.insert(0, str(Path(__file__).parent))
    from spike_flow_music_signin import _find_session  # the sign-in spike's cookie decoder

    profile_dir = resolve_profile_dir(profile)
    async with ProfileLease(profile_dir), async_playwright() as pw:
        context = await pw.chromium.launch_persistent_context(
            str(profile_dir),
            headless=True,
            channel=channel_for_profile(profile_dir),
            args=["--disable-blink-features=AutomationControlled"],
        )
        try:
            page = context.pages[0] if context.pages else await context.new_page()
            await page.goto(SITE)
            await page.wait_for_timeout(6000)
            found = await _find_session(context, page)
        finally:
            await context.close()
    if found is None:
        raise SystemExit("no Flow Music session in this profile")
    return found[1]


def _json(reply: httpx.Response) -> Any:
    try:
        return reply.json()
    except ValueError:
        return reply.text[:500]


def balance(client: httpx.Client) -> dict[str, Any]:
    reply = client.get(SITE + "/__api/billing/credits")
    body = (_json(reply) or {}) if reply.status_code == 200 else {}
    data = body.get("data", {})
    return {
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "status": reply.status_code,
        "tokens_remaining": data.get("tokens_remaining"),
        "credits_remaining": data.get("credits_remaining"),
        "grant_count": len(body.get("add_token_transactions") or []),
    }


def _client(session: dict[str, Any]) -> httpx.Client:
    return httpx.Client(
        timeout=httpx.Timeout(30, read=120),
        headers={
            "Authorization": f"Bearer {session['access_token']}",
            "Referer": SITE + "/",
            "Origin": SITE,
        },
    )


def reads(session: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    with _client(session) as client:
        out["balance"] = balance(client)
        sub = client.get(SITE + "/__api/billing/subscription")
        body = _json(sub)
        data = body.get("data", body) if isinstance(body, dict) else {}
        out["subscription"] = {
            "status": sub.status_code,
            "tier": data.get("subscription_tier") if isinstance(data, dict) else None,
            "plan": data.get("subscription_plan") if isinstance(data, dict) else None,
        }
        tools = client.get(SITE + "/__api/producer/tools")
        out["producer_tools"] = {"status": tools.status_code, "body": _json(tools)}
    return out


# --- job following ------------------------------------------------------------------------


def parse_sse(lines: list[str]) -> dict[str, Any]:
    """Fold server-sent event lines into event names, final parts and the reply text.

    Measured shape: `event: part` carries `{index, status, part, delta}`; only
    `status: final` parts are complete. A tool-call job sends `event: message` with
    `{parts: [...]}`; `suggestion` events carry follow-up chips and are skipped.
    `complete` ends the turn; `final` ends the stream.
    """
    events: list[str] = []
    parts: list[dict[str, Any]] = []
    conversation_id = None
    name, data_lines = "message", []
    for raw_line in [*lines, ""]:
        line = raw_line.rstrip("\r")
        if line.startswith(":") or line.startswith("id:"):
            continue
        if line.startswith("event:"):
            name = line[6:].strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].strip())
        elif line == "" and data_lines:
            try:
                data: Any = json.loads("\n".join(data_lines))
            except ValueError:
                data = None
            data_lines = []
            events.append(name)
            if name == "conversation_id" and isinstance(data, dict):
                conversation_id = data.get("id")
            if isinstance(data, dict):
                part = data.get("part")
                if isinstance(part, dict) and data.get("status") == "final":
                    parts.append(part)
                if name != "suggestion" and isinstance(data.get("parts"), list):
                    parts.extend(p for p in data["parts"] if isinstance(p, dict))
            name = "message"
    return {
        "events": events,
        "conversation_id": conversation_id,
        "parts": [p for p in parts if p.get("part_kind") != "text"],
        "text": "".join(str(p.get("content", "")) for p in parts if p.get("part_kind") == "text"),
    }


def _self_check() -> None:
    sample = [
        "event: conversation_id\r",
        'data: {"id":"c1"}',
        "",
        "event: part\r",
        'data: {"status":"final","part":{"part_kind":"tool-return",'
        '"tool_name":"audio__create_song","content":{"operation_id":"o1","clip_id":"k1"}}}',
        "",
        "event: part\r",
        'data: {"status":"final","part":{"part_kind":"text","content":"hi <options>a\\nb'
        '</options>"}}',
        "",
        "event: final\r",
        "data: {}",
    ]
    got = parse_sse(sample)
    assert got["conversation_id"] == "c1"
    ret = _tool_return(got["parts"], "audio__create_song")
    assert ret == {"operation_id": "o1", "clip_id": "k1"}
    assert "<options>" in got["text"] and got["events"][-1] == "final"
    lyrics = str(uuid.uuid5(_LYRICS_NS, _INSTRUMENTAL))
    assert lyrics == "55161754-f78d-5b7f-9fa2-6a3cc8d6ba93"  # the id the server stored


def follow_stream(
    client: httpx.Client, job_id: str, stem: str, limit_s: float = 420
) -> dict[str, Any]:
    """Read the job's event stream until `final`; keep the scrubbed raw lines on disk."""
    lines: list[str] = []
    started = time.time()
    status: int | str = "not-started"
    try:
        with client.stream(
            "GET",
            f"{SITE}/__api/messages/{job_id}/stream",
            params={"last_id": "0", "tool_progress": "true"},
            timeout=limit_s,
        ) as reply:
            status = reply.status_code
            current = ""
            for line in reply.iter_lines():
                lines.append(line)
                if line.startswith("event:"):
                    current = line[6:].strip()
                if (current == "final" and line == "") or time.time() - started > limit_s:
                    break
    except httpx.HTTPError as exc:
        status = type(exc).__name__
    raw = OUT / f"{stem}_stream_{_stamp()}.txt"
    raw.write_text(
        "\n".join(re.sub(r"eyJ[\w-]+\.[\w-]+\.[\w-]+", "<jwt>", x) for x in lines), "utf-8"
    )
    parsed = parse_sse(lines)
    parsed["text"] = parsed["text"][:4000]
    return {"status": status, "elapsed_s": round(time.time() - started, 1), **parsed}


def _tool_return(parts: list[Any], tool: str) -> dict[str, Any] | None:
    for part in parts:
        if part.get("part_kind") == "tool-return" and part.get("tool_name") == tool:
            content = part.get("content")
            if isinstance(content, str):
                try:
                    content = json.loads(content)
                except ValueError:
                    pass
            return content if isinstance(content, dict) else {"raw": content}
    return None


def deliver(client: httpx.Client, ret: dict[str, Any], stem: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    op = ret.get("operation_id")
    if op:
        for _ in range(60):
            status = client.get(f"{SITE}/__api/audio-create-song-status/{op}")
            body = _json(status)
            out["status_poll"] = {"status": status.status_code, "body": body}
            if not isinstance(body, dict) or body.get("status") in ("complete", "failed", "error"):
                break
            time.sleep(5)
    clip_id = ret.get("clip_id")
    if not clip_id:
        return out
    for _ in range(24):  # the record's duration fills in after the job completes
        clips = client.post(f"{SITE}/__api/clips", json={"clip_ids": [clip_id]})
        record = _json(clips)
        clip = (record.get("clips") or {}).get(clip_id, {}) if isinstance(record, dict) else {}
        if (clip.get("duration") or {}).get("status") == "completed" and clip.get("audio_url"):
            break
        time.sleep(5)
    out["clip_record"] = {"status": clips.status_code, "clip": clip}
    audio_url = clip.get("audio_url")
    if audio_url:
        target = OUT / f"{stem}_{clip_id}.m4a"
        with httpx.Client(timeout=120, follow_redirects=True) as plain:
            reply = plain.get(audio_url)
        target.write_bytes(reply.content)
        out["download"] = {"status": reply.status_code, "bytes": len(reply.content)}
        probe = subprocess.run(  # noqa: S603 - fixed argv, our own downloaded file
            [
                shutil.which("ffprobe") or "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "json",
                target,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        out["ffprobe_duration_s"] = (
            json.loads(probe.stdout or "{}").get("format", {}).get("duration")
        )
    return out


def debit(client: httpx.Client, before: dict[str, Any], out: dict[str, Any]) -> None:
    try:  # a failed read must not lose the billed run's record
        out["balance_after"] = balance(client)
        time.sleep(90)  # the debit may be booked after the clip completes
        out["balance_after_90s"] = balance(client)
    except Exception as exc:
        out["balance_error"] = repr(exc)
        return
    if before.get("tokens_remaining") is not None:
        late = out["balance_after_90s"].get("tokens_remaining")
        out["debit_tokens"] = (before["tokens_remaining"] - late) if late is not None else None


# --- the billed calls ---------------------------------------------------------------------

_SOUND_PROMPT = "calm ambient felt piano, soft warm pads, slow tempo, minimal"
_TITLE = "Spike cue 30s"


def _base_context(lyrics_id_map: dict[str, str]) -> dict[str, Any]:
    return {
        "song_queue": [],
        "selected_model": "Lyria 3.5",
        "lyrics_id_map": lyrics_id_map,
        "ghostwriter_version": "standard",
        "onboarding_variant": None,
        "client_platform": "web",
    }


def tool_call(session: dict[str, Any]) -> dict[str, Any]:
    OUT.mkdir(exist_ok=True)
    # The compose form: instrumental marker plus a length marker, keyed by a UUIDv5 id.
    lyrics = f"{_INSTRUMENTAL}\n[End - 0:30]"
    lyrics_id = str(uuid.uuid5(_LYRICS_NS, lyrics))
    args = {
        "sound_prompt": _SOUND_PROMPT,
        "lyrics_id": lyrics_id,
        "title": _TITLE,
        "seed": None,
        "image_id": None,
    }
    body = {  # no conversation_id: the web client leaves it undefined for a new session
        "part": {
            "tool_name": "audio__create_song",
            "args": args,
            "part_kind": "tool-call",
            "tool_call_id": str(uuid.uuid4()),
        },
        "client_context": _base_context({lyrics_id: lyrics}),
    }
    out: dict[str, Any] = {"request_body": body}
    with _client(session) as client:
        out["balance_before_1"] = balance(client)
        time.sleep(5)
        out["balance_before"] = before = balance(client)
        reply = client.post(SITE + "/__api/producer/tool-call", json=body)
        out["tool_call"] = {"status": reply.status_code, "body": _json(reply)}
        if reply.status_code >= 300:  # 400/422 = wrong shape; 401/403 = refused
            time.sleep(10)
            out["balance_after_refusal"] = balance(client)
            return out
        job_id = (_json(reply) or {}).get("job_id")
        out["stream"] = stream = follow_stream(client, job_id, "tool_call")
        ret = _tool_return(stream.get("parts", []), "audio__create_song")
        out["tool_return"] = ret
        if ret:
            try:
                out.update(deliver(client, ret, "tool_call"))
            except Exception as exc:  # keep the billed run's balance evidence
                out["deliver_error"] = repr(exc)
        debit(client, before, out)
    return out


def conversation(session: dict[str, Any]) -> dict[str, Any]:
    OUT.mkdir(exist_ok=True)
    prompt = (
        "Create one instrumental track now, do not ask me anything. Title: Spike cue 30s. "
        "Style: calm ambient felt piano with soft warm pads, slow tempo, minimal. "
        "No vocals. Length: 30 seconds."
    )
    body = {
        "parts": [{"content": prompt, "part_kind": "user-prompt"}],
        "client_context": {
            **_base_context({}),
            "clarifying_questions": {
                "supports_question_options": False,
                "supports_multi_question_options": False,
            },
        },
        "model_name": "producer:standard",
        "mode": "standard",
    }
    out: dict[str, Any] = {"request_body": body}
    with _client(session) as client:
        out["balance_before_1"] = balance(client)
        time.sleep(5)
        out["balance_before"] = before = balance(client)
        reply = client.post(SITE + "/__api/conversation", json=body)
        out["conversation"] = {"status": reply.status_code, "body": _json(reply)}
        if reply.status_code >= 300:
            out["balance_after_refusal"] = balance(client)
            return out
        job_id = (_json(reply) or {}).get("job_id")
        out["stream"] = stream = follow_stream(client, job_id, "conversation")
        out["has_options_block"] = "<options" in stream.get("text", "")
        ret = _tool_return(stream.get("parts", []), "audio__create_song")
        out["tool_return"] = ret
        if ret:
            try:
                out.update(deliver(client, ret, "conversation"))
            except Exception as exc:  # keep the billed run's balance evidence
                out["deliver_error"] = repr(exc)
        debit(client, before, out)
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "phase", choices=("self-check", "bundle", "read", "tool-call", "conversation")
    )
    parser.add_argument("--profile", help="gflow profile holding a Flow Music session")
    parser.add_argument(
        "--session-stdin",
        action="store_true",
        help="read a `SESSION:<base64 JSON>` line from stdin (a browser outside gflow)",
    )
    args = parser.parse_args()
    _self_check()
    if args.phase == "self-check":
        print("self-check ok")
        return 0
    if args.phase == "bundle":
        record = bundle()
    else:
        if args.session_stdin:
            line = next((x for x in sys.stdin if x.startswith("SESSION:")), "")
            if not line:
                raise SystemExit("no SESSION line on stdin")
            session = json.loads(base64.b64decode(line[len("SESSION:") :].strip()))
        elif args.profile:
            session = asyncio.run(session_for(args.profile))
        else:
            parser.error("--profile or --session-stdin is required")
        phases = {"read": reads, "tool-call": tool_call, "conversation": conversation}
        record = phases[args.phase](session)
    path = _save(args.phase.replace("-", "_"), record)
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
