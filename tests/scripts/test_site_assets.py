"""Every local link on the landing pages is something the Pages workflow publishes."""

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = (ROOT / ".github" / "workflows" / "pages.yml").read_text(encoding="utf-8")
PAGES = ("index.html", "cookbook.html")
# Files the workflow downloads instead of copying from the checkout.
DOWNLOADED = set(re.findall(r"-o _site/(assets/\S+)", WORKFLOW))


@pytest.fixture(scope="module")
def tracked() -> set[str]:
    """CI publishes a checkout, so a file that is only on disk is a broken link on the site."""
    if not (ROOT / ".git").exists():
        pytest.skip("needs a git checkout")
    listing = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True
    )
    return set(listing.stdout.split("\n"))


def _local_references(page: str) -> set[str]:
    html = (ROOT / page).read_text(encoding="utf-8")
    found = re.findall(r'(?:href|src|poster)="([^"]+)"', html)
    found += re.findall(r'url\("([^"]+)"\)', html)
    remote = ("http", "#", "data:", "mailto:")
    return {ref.split("#")[0] for ref in found if not ref.startswith(remote)}


def _published(ref: str, tracked: set[str]) -> bool:
    if ref in ("", "./") or ref in DOWNLOADED:
        return True
    if ref.startswith("assets/"):
        return f"website/landing/{ref.removeprefix('assets/')}" in tracked
    if ref.startswith("docs/"):
        page = ref.removeprefix("docs/").strip("/") or "index"
        return f"website/docs/{page}.md" in tracked
    copied = re.search(r"^ +cp (.+) _site/$", WORKFLOW, re.M)
    assert copied, "the workflow no longer copies the root pages with one cp line"
    return ref in {Path(source).name for source in copied.group(1).split()}


@pytest.mark.parametrize("page", PAGES)
def test_every_local_reference_is_published(page: str, tracked: set[str]) -> None:
    assert sorted(r for r in _local_references(page) if not _published(r, tracked)) == []


def test_a_tracked_file_the_workflow_does_not_copy_is_not_published(tracked: set[str]) -> None:
    assert "LICENSE" in tracked
    assert not _published("LICENSE", tracked)


def test_the_workflow_publishes_the_pages_and_their_assets() -> None:
    assert re.search(r"cp [^\n]*\bcookbook\.html\b[^\n]*_site/", WORKFLOW)
    assert "cp -r website/landing _site/assets" in WORKFLOW
    assert '- "cookbook.html"' in WORKFLOW


def test_docs_diagrams_are_drawn_not_shown_as_source() -> None:
    """Without the fence a diagram reaches the reader as its source, and a sequence diagram with
    a ``;`` or a note after a message does not parse at all;
    a ``\\n`` is printed as written."""
    pages = (ROOT / "website" / "docs").rglob("*.md")
    text = "".join(page.read_text(encoding="utf-8") for page in pages)
    sequences = re.findall(r"```mermaid\n(sequenceDiagram.*?)```", text, re.S)
    assert sequences, "no sequence diagram found: this test checks nothing"
    assert [block for block in sequences if re.search(r";|\\n|\S +%%", block)] == []
    config = (ROOT / "website" / "mkdocs.yml").read_text(encoding="utf-8")
    assert re.search(r"- name: mermaid\s+class: mermaid\s+format: \S+fence_code_format", config)
