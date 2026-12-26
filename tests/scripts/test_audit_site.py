"""The site audit's own rules; axe-core's are its own."""

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "audit_site", ROOT / "scripts" / "site" / "audit_site.py"
)
assert _spec is not None and _spec.loader is not None
audit_site = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(audit_site)

GOOD = {"title": "T", "description": "d" * 120, "canonical": "c", "image": "i", "h1": 1}


@pytest.mark.parametrize(
    ("change", "problems"),
    [
        ({}, []),
        ({"title": ""}, ["no title"]),
        ({"image": ""}, ["no image"]),
        ({"description": "d" * 49}, ["description of 49 characters"]),
        ({"description": "d" * 171}, ["description of 171 characters"]),
        ({"h1": 8}, ["8 h1 headings"]),
        ({"h1": 0}, ["0 h1 headings"]),
    ],
)
def test_seo_problems(change: dict[str, str | int], problems: list[str]) -> None:
    assert audit_site.seo_problems(GOOD | change) == problems


def test_only_the_html_pages_of_a_sitemap_are_read() -> None:
    locs = ("https://x.io/a/", "https://x.io/a/b.html", "https://x.io/a/llms.txt")
    sitemap = "".join(f"<url><loc>{loc}</loc></url>" for loc in locs)
    assert audit_site.page_paths(sitemap) == ["/a/", "/a/b.html"]


def test_the_site_is_audited_before_it_is_uploaded() -> None:
    workflow = (ROOT / ".github" / "workflows" / "pages.yml").read_text(encoding="utf-8")
    assert (
        0 < workflow.index("scripts/site/audit_site.py") < workflow.index("upload-pages-artifact")
    )
