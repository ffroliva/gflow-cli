"""Every local file the landing pages point at is one the Pages workflow publishes."""

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = (ROOT / ".github" / "workflows" / "pages.yml").read_text(encoding="utf-8")
PAGES = ("index.html", "cookbook.html")
# Files the workflow downloads instead of copying from the checkout.
DOWNLOADED = set(re.findall(r"-o _site/(assets/\S+)", WORKFLOW))
# CI publishes a checkout, so a file that is only on disk is a broken link on the site.
TRACKED = set(
    subprocess.run(
        ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.split("\n")
)


def _local_references(page: str) -> set[str]:
    html = (ROOT / page).read_text(encoding="utf-8")
    found = re.findall(r'(?:href|src|poster)="([^"]+)"', html) + re.findall(
        r'url\("([^"]+)"\)', html
    )
    return {
        ref.split("#")[0] for ref in found if not ref.startswith(("http", "#", "data:", "mailto:"))
    }


def _source_of(ref: str) -> Path:
    if ref.startswith("assets/"):
        return ROOT / "website" / "landing" / ref.removeprefix("assets/")
    if ref.startswith("docs/"):
        page = ref.removeprefix("docs/").strip("/") or "index"
        return ROOT / "website" / "docs" / f"{page}.md"
    return ROOT / ("index.html" if ref in ("", "./") else ref)


@pytest.mark.parametrize("page", PAGES)
def test_every_local_reference_is_committed(page: str) -> None:
    missing = sorted(
        ref
        for ref in _local_references(page)
        if ref not in DOWNLOADED and _source_of(ref).relative_to(ROOT).as_posix() not in TRACKED
    )
    assert missing == []


def test_the_workflow_publishes_the_pages_and_their_assets() -> None:
    assert re.search(r"cp [^\n]*\bcookbook\.html\b[^\n]*_site/", WORKFLOW)
    assert "cp -r website/landing _site/assets" in WORKFLOW
    assert '- "cookbook.html"' in WORKFLOW
