"""The site audit's own rules; axe-core's are its own."""

import importlib.util
import io
from pathlib import Path

import pytest
import yaml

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


def test_a_sitemap_without_pages_stops_the_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(audit_site, "urlopen", lambda *_a, **_k: io.BytesIO(b"<urlset/>"))
    with pytest.raises(SystemExit, match="lists no page"):
        audit_site._pages("http://127.0.0.1/x/")


@pytest.mark.parametrize(("problems", "status"), [([], 0), ([("u", "no title")], 1)])
def test_a_problem_is_a_failing_exit(
    monkeypatch: pytest.MonkeyPatch, problems: list[tuple[str, str]], status: int
) -> None:
    monkeypatch.setattr("sys.argv", ["audit_site.py", "http://127.0.0.1/x/", "--axe", "axe.js"])
    monkeypatch.setattr(audit_site, "_pages", lambda _base: ["u"])
    monkeypatch.setattr(audit_site, "_audit", lambda _urls, _axe: iter(problems))
    assert audit_site.main() == status


def test_the_site_is_audited_before_it_is_uploaded() -> None:
    workflow = (ROOT / ".github" / "workflows" / "pages.yml").read_text(encoding="utf-8")
    steps = yaml.safe_load(workflow)["jobs"]["build"]["steps"]
    audit = next(i for i, s in enumerate(steps) if "scripts/site/audit_site.py" in s.get("run", ""))
    upload = next(i for i, s in enumerate(steps) if "upload-pages-artifact" in s.get("uses", ""))
    assert audit < upload
    assert not {"if", "continue-on-error"} & steps[audit].keys()
