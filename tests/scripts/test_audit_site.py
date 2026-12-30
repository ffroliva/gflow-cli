"""The site audit's own rules; axe-core's are its own."""

import importlib.util
import io
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Barrier, Thread
from urllib.parse import parse_qs, urlsplit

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


class _Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *_args: object) -> None:
        pass


def _installed_audit(urls: list[str], axe: Path) -> list[tuple[str, str]]:
    api = pytest.importorskip("playwright.async_api")
    try:
        return list(audit_site._audit(urls, axe))
    except api.Error as exc:
        if "Executable doesn't exist" not in str(exc):
            raise
        pytest.skip("Playwright Chromium is not installed")


def test_each_scheme_is_checked_as_a_reader_sees_it(tmp_path: Path) -> None:
    """The page behaves like the published ones: the theme answers a change of the browser's
    scheme late, and a block is transparent until it is scrolled into view."""
    (tmp_path / "404.html").write_text(
        """<!DOCTYPE html><html lang="en"><body data-md-color-scheme="default">
        <div style="height: 3000px"></div><p style="opacity: 0">late</p><script>
        matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () =>
          setTimeout(() => { document.body.dataset.mdColorScheme = 'stale'; }, 60));
        new IntersectionObserver(([e]) => { if (e.isIntersecting) e.target.style.opacity = 1; })
          .observe(document.querySelector('p'));
        </script></body></html>""",
        encoding="utf-8",
    )
    axe = tmp_path / "axe.js"
    axe.write_text(
        """window.axe = { run: async () => ({ violations: [{
          id: [document.body.dataset.mdColorScheme,
               matchMedia('(prefers-color-scheme: dark)').matches,
               'opacity ' + getComputedStyle(document.querySelector('p')).opacity].join(' '),
          nodes: [{ target: ['p'] }] }] }) };""",
        encoding="utf-8",
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(_Quiet, directory=str(tmp_path)))
    Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/404.html"
    try:
        found = _installed_audit([url], axe)
    finally:
        server.shutdown()
        server.server_close()
    assert found == [
        (url, "light: default false opacity 1 x1: p"),
        (url, "dark: slate true opacity 1 x1: p"),
    ]


def test_schemes_overlap_but_each_keeps_its_url_order(tmp_path: Path) -> None:
    events: list[tuple[str, str, str]] = []
    first_page = Barrier(2, timeout=15)

    class Handler(_Quiet):
        def do_GET(self) -> None:
            parsed = urlsplit(self.path)
            if parsed.path == "/event":
                query = parse_qs(parsed.query)
                if query["kind"] == ["finish"] and query["page"] == ["one"]:
                    # Require both audits to reach axe, regardless of scheduler latency.
                    first_page.wait()
                events.append((query["kind"][0], query["scheme"][0], query["page"][0]))
                self.send_response(204)
                self.end_headers()
                return
            super().do_GET()

    for name in ("one", "two"):
        html = f"""<!doctype html><html><head><title>Page</title>
        <meta name="description" content="{"d" * 120}">
        <link rel="canonical" href="https://local/page">
        <meta property="og:image" content="https://local/image.png">
        </head><body data-md-color-scheme="default"><h1>Page</h1><script type="module">
        const scheme = matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
        await fetch(`/event?kind=begin&scheme=${{scheme}}&page=PAGE`);
        </script></body></html>"""
        (tmp_path / f"{name}.html").write_text(
            html.replace("PAGE", name),
            encoding="utf-8",
        )
    axe = tmp_path / "axe.js"
    axe.write_text(
        """window.axe = { run: async () => {
          const scheme = matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
          await fetch(`/event?kind=finish&scheme=${scheme}&page=${location.pathname.slice(1, -5)}`);
          return { violations: [] };
        } };""",
        encoding="utf-8",
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=str(tmp_path)))
    Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    urls = [f"{base}/one.html", f"{base}/two.html"]
    try:
        assert _installed_audit(urls, axe) == []
        for scheme in ("light", "dark"):
            assert [event for event in events if event[1] == scheme] == [
                ("begin", scheme, "one"),
                ("finish", scheme, "one"),
                ("begin", scheme, "two"),
                ("finish", scheme, "two"),
            ]
        starts = [events.index(("begin", scheme, "one")) for scheme in ("light", "dark")]
        finishes = [events.index(("finish", scheme, "one")) for scheme in ("light", "dark")]
        assert max(starts) < min(finishes)

        axe.write_text(
            """window.axe = { run: async () => {
              if (document.body.dataset.mdColorScheme === 'slate')
                throw new Error('synthetic axe failure');
              return { violations: [] };
            } };""",
            encoding="utf-8",
        )
        from playwright.async_api import Error

        with pytest.raises(Error, match="synthetic axe failure"):
            list(audit_site._audit(urls[:1], axe))
        axe.write_text("window.axe = { run: async () => ({ violations: [] }) };", encoding="utf-8")
        assert list(audit_site._audit(urls[:1], axe)) == []
    finally:
        server.shutdown()
        server.server_close()


def test_the_site_is_audited_before_it_is_uploaded() -> None:
    workflow = (ROOT / ".github" / "workflows" / "pages.yml").read_text(encoding="utf-8")
    steps = yaml.safe_load(workflow)["jobs"]["build"]["steps"]
    audit = next(i for i, s in enumerate(steps) if "scripts/site/audit_site.py" in s.get("run", ""))
    upload = next(i for i, s in enumerate(steps) if "upload-pages-artifact" in s.get("uses", ""))
    assert audit < upload
    assert not {"if", "continue-on-error"} & steps[audit].keys()
