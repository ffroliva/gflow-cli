"""Open one GitHub issue per new entry on flow.google.com/changelogs.

Flow announces product changes (new models, retired ones, UI changes) on its changelog page.
The entries ship inside the public shell bundle, which answers without cookies
(docs/superpowers/spikes/2026-12-05-changelog-bundle-discovery.md), so this job needs no
account and no browser. Each entry not in the committed baseline and not already named by a
``flow-changelog`` issue gets one issue. ``--dry-run`` prints the plan and changes nothing.

A bundle that no longer parses fails the run (exit 2): an empty parse means the format
changed, never that nothing is new. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin

SHELL = "https://flow.google.com/"
CHANGELOG_PAGE = "https://flow.google.com/changelogs"
#: Each entry's own page, as the app's changelog dialog loads it.
DETAIL_URL = "https://www.gstatic.com/aitestkitchen/website/flow/changelogs/"
LABEL = "flow-changelog"
BASELINE = Path(__file__).with_name("flow_changelog_baseline.json")
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36"
)

_SCRIPT_RE = re.compile(r'<script[^>]+src="([^"]*/_/js/[^"]*)"')
# `{title:"…",date:"M/D/YYYY",id:"…"}`; the minifier may break a line between keys.
_ENTRY_RE = re.compile(
    r'\{\s*title:"((?:[^"\\]|\\.)*)",\s*date:"(\d{1,2}/\d{1,2}/\d{4})",\s*id:"([^"\\]+)"\s*\}'
)


@dataclass(frozen=True)
class Entry:
    id: str
    title: str
    date: str


def script_url(shell_html: str, base: str) -> str | None:
    m = _SCRIPT_RE.search(shell_html)
    return urljoin(base, m.group(1).replace("&amp;", "&")) if m else None


def entries(bundle: str) -> list[Entry]:
    """The changelog entries in bundle order (newest first), JS string escapes decoded."""
    return [
        Entry(entry_id, json.loads(f'"{title}"'), date)
        for title, date, entry_id in _ENTRY_RE.findall(bundle)
    ]


def marker(entry_id: str) -> str:
    return f"<!-- flow-changelog-id: {entry_id} -->"


def title(entry: Entry) -> str:
    return f"Flow changelog: {entry.title} ({entry.date})"


def plan(found: list[Entry], issues: list[dict[str, object]], baseline: set[str]) -> list[Entry]:
    """New entries, oldest first. An issue in any state names its entry: a closed one is
    never reopened or duplicated."""
    named = "\n".join(str(issue.get("body", "")) for issue in issues)
    return [e for e in reversed(found) if e.id not in baseline and marker(e.id) not in named]


def body(entry: Entry) -> str:
    return (
        f"Flow published a changelog entry: **{entry.title}** ({entry.date}).\n\n"
        f"- Entry: {DETAIL_URL}{entry.id}.html\n"
        f"- All entries: {CHANGELOG_PAGE}\n\n"
        "Read it and decide whether it changes a surface gflow drives: a model added or "
        "retired, a composer or settings change, a new tool, or a wire change. If it does, "
        "open a spike or a fix and link it here; otherwise close this issue as not planned.\n\n"
        "This issue is opened by the scheduled `flow-changelog` job "
        "(`.github/workflows/flow-changelog-watch.yml`).\n\n"
        f"{marker(entry.id)}\n"
    )


def load_baseline() -> set[str]:
    """The entries that existed when the watch started, so its first run opens nothing."""
    return set(json.loads(BASELINE.read_text(encoding="utf-8")))


def _fetch(url: str) -> str:
    req = urllib.request.Request(  # noqa: S310 - fixed https URLs
        url, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"}
    )
    with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310 - fixed https URLs
        return resp.read().decode("utf-8", errors="replace")


def _gh(*args: str, stdin: str | None = None) -> str:
    done = subprocess.run(  # noqa: S603 - argv list, no shell
        ["gh", *args],  # noqa: S607 - gh from the runner's PATH
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode:
        sys.stderr.write(done.stderr)
        done.check_returncode()
    return done.stdout


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="print the plan only")
    args = parser.parse_args(argv)

    url = script_url(_fetch(SHELL), SHELL)
    if url is None:
        print("PARSE-CHANGED: the flow.google.com shell names no /_/js/ bundle", file=sys.stderr)
        return 2
    found = entries(_fetch(url))
    if not found:
        print("PARSE-CHANGED: the shell bundle holds no changelog entries", file=sys.stderr)
        return 2
    issues = json.loads(
        _gh(
            "issue",
            "list",
            "--label",
            LABEL,
            "--state",
            "all",
            "--limit",
            "1000",
            "--json",
            "number,body",
        )
    )
    new = plan(found, issues, load_baseline())
    print(f"entries: {len(found)}; new: {len(new)}")
    for entry in new:
        print("create", title(entry))
        if args.dry_run:
            continue
        _gh(
            "label",
            "create",
            LABEL,
            "--force",
            "--color",
            "BFD4F2",
            "--description",
            "An entry on flow.google.com/changelogs",
        )
        _gh(
            "issue",
            "create",
            "--title",
            title(entry),
            "--label",
            LABEL,
            "--body-file",
            "-",
            stdin=body(entry),
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
