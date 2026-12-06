r"""Which host serves Flow Music, and what does its public bundle name? (#1539) $0, signed out.

Plan: docs/superpowers/plans/2026-12-05-audio-spikes/PLAN.md, Task 2.

    python scripts/dev/spike_flow_music_bundle.py

Fetches each candidate host signed out, follows redirects, then downloads the page's own
script chunks and greps them. No account, no cookies. A JSON record lands in
scripts/dev/_spike_out/ (gitignored).

Pre-registered readings (2026-12-05, before the run):

| Observation | Reading |
|---|---|
| an anti-bot loader or site key in bundle | generation likely needs a token; Task 7 finds where |
| no loader string found | settles nothing: a missing string is not absence; Task 7 decides |
| one host redirects to the other | record the canonical host |
| `/__api/` routes found | the contributor's REST report is confirmed first-hand, by name only |
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urljoin

import httpx

HOSTS = ("https://www.flowmusic.app/", "https://flowmusic.app/", "https://flowmusic.google/")
OUT = Path(__file__).parent / "_spike_out"
_SCRIPT_SRC = re.compile(r"<script[^>]+src=\"([^\"]+)\"")
_API_ROUTE = re.compile(r"[\"'`](/__api/[A-Za-z0-9_\-/{}:$.]+)")
_ANTI_BOT = {
    "recaptcha": re.compile(r"recaptcha|grecaptcha", re.I),
    "turnstile": re.compile(r"turnstile|challenges\.cloudflare\.com", re.I),
    "hcaptcha": re.compile(r"hcaptcha", re.I),
    "arkose": re.compile(r"arkoselabs|funcaptcha", re.I),
}
_OTHER = {
    "supabase": re.compile(r"supabase", re.I),
    "lyria": re.compile(r"lyria", re.I),
    "stems": re.compile(r"\bstems?\b", re.I),
    "instrumental": re.compile(r"instrumental", re.I),
}
_MAX_CHUNKS = 80


def _visit(client: httpx.Client, url: str) -> dict[str, object]:
    try:
        reply = client.get(url)
    except httpx.HTTPError as exc:
        return {"url": url, "error": type(exc).__name__}
    return {
        "url": url,
        "status": reply.status_code,
        "hops": [str(r.headers.get("location")) for r in reply.history],
        "final": str(reply.url),
        "html": reply.text,
    }


def _scan(client: httpx.Client, page: dict[str, object]) -> dict[str, object]:
    html = str(page.get("html", ""))
    base = str(page["final"])
    srcs = [urljoin(base, s) for s in _SCRIPT_SRC.findall(html)][:_MAX_CHUNKS]
    texts = [html]
    for src in srcs:
        try:
            texts.append(client.get(src).text)
        except httpx.HTTPError:
            continue
    blob = "\n".join(texts)
    return {
        "chunks_read": len(texts) - 1,
        "api_routes": sorted(set(_API_ROUTE.findall(blob))),
        "anti_bot": {k: len(p.findall(blob)) for k, p in _ANTI_BOT.items()},
        "other": {k: len(p.findall(blob)) for k, p in _OTHER.items()},
    }


def main() -> int:
    OUT.mkdir(exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    record: dict[str, object] = {"at": stamp, "hosts": []}
    hosts: list[dict[str, object]] = []
    with httpx.Client(follow_redirects=True, timeout=30) as client:
        for url in HOSTS:
            page = _visit(client, url)
            if page.get("status") == 200:
                page.update(_scan(client, page))
            page.pop("html", None)
            hosts.append(page)
    record["hosts"] = hosts
    (OUT / f"flow_music_bundle_{stamp}.json").write_text(json.dumps(record, indent=2))
    print(json.dumps(record, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
