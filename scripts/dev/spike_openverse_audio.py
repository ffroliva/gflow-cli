r"""Can Openverse supply a film's library sounds, fully licensed, at full length? $0, anonymous.

Plan: docs/superpowers/plans/2026-12-05-audio-spikes/PLAN.md, Task 3.

    python scripts/dev/spike_openverse_audio.py

Three anonymous searches restricted to licences allowing commercial use and modification,
then one download per source, measured with ffprobe against the reported duration. Files
and a JSON record land in scripts/dev/_spike_out/ (gitignored).

Pre-registered readings (2026-12-05, before the run):

| Observation | Reading |
|---|---|
| length within 1 s of the reported duration | that source's `url` is the full file |
| downloaded length clearly shorter | that source serves a preview; the library source refuses it |
| licence or attribution missing on a result | completeness fails for that source |
| HTTP 429 within these few calls | anonymous limit too low; registration goes in the docs |
"""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import httpx

API = "https://api.openverse.org/v1/audio/"
OUT = Path(__file__).parent / "_spike_out" / "openverse"
QUERIES = ("door slam", "wind", "crowd")
_FIELDS = (
    "id",
    "title",
    "source",
    "provider",
    "url",
    "filetype",
    "filesize",
    "duration",
    "license",
    "license_version",
    "creator",
    "attribution",
    "foreign_landing_url",
    "category",
)
_RATE_HEADERS = ("x-ratelimit", "retry-after")


def _ffprobe_seconds(path: Path) -> float | None:
    try:
        out = subprocess.run(  # noqa: S603 - fixed executable; arguments are constructed here
            [  # noqa: S607 - ffprobe is PATH-resolved
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "csv=p=0",
                str(path),
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None  # the record is still written; a missing duration marks the failed probe
    try:
        return float(out.stdout.strip())
    except ValueError:
        return None


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    record: dict[str, object] = {"at": stamp, "searches": [], "downloads": []}
    searches: list[dict[str, object]] = []
    picked: dict[str, dict[str, object]] = {}
    with httpx.Client(follow_redirects=True, timeout=60) as client:
        for query in QUERIES:
            params = {"q": query, "license_type": "commercial,modification", "page_size": 10}
            reply = client.get(API, params=params)
            rate = {k: v for k, v in reply.headers.items() if k.lower().startswith(_RATE_HEADERS)}
            results = reply.json().get("results", []) if reply.status_code == 200 else []
            rows = [{f: r.get(f) for f in _FIELDS} for r in results]
            searches.append(
                {
                    "query": query,
                    "status": reply.status_code,
                    "result_count": reply.json().get("result_count")
                    if reply.status_code == 200
                    else None,
                    "rate_headers": rate,
                    "results": rows,
                }
            )
            for row in rows:
                picked.setdefault(str(row["source"]), row)
        downloads: list[dict[str, object]] = []
        for source, row in picked.items():
            ext = str(row.get("filetype") or "bin")
            dest = OUT / f"{source}_{row['id']}.{ext}"
            try:
                got = client.get(str(row["url"]))
            except httpx.HTTPError as exc:
                downloads.append({"source": source, "error": type(exc).__name__})
                continue
            dest.write_bytes(got.content)
            reported = row.get("duration")
            downloads.append(
                {
                    "source": source,
                    "status": got.status_code,
                    "content_type": got.headers.get("content-type"),
                    "bytes": len(got.content),
                    "reported_filesize": row.get("filesize"),
                    "reported_ms": reported,
                    "ffprobe_seconds": _ffprobe_seconds(dest),
                }
            )
    record["searches"] = searches
    record["downloads"] = downloads
    (OUT / f"openverse_{stamp}.json").write_text(json.dumps(record, indent=2))
    print(
        json.dumps(
            {
                "searches": [
                    {k: s[k] for k in ("query", "status", "result_count", "rate_headers")}
                    for s in searches
                ],
                "downloads": downloads,
            },
            indent=2,
        )
    )  # noqa: E501
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
