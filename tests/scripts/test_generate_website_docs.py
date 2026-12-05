"""Offline coverage for the website-docs mirror generator
(scripts/ci/generate_website_docs.py) + the sync it enforces.

Two guarantees: (1) the generator's anonymization map produces PII-clean output
(every FORBIDDEN token from check_website_docs_pii.py is rewritten), and (2) the
committed mirror is actually in sync with what the generator produces — a
regression net for the whole docs/→website/docs pipeline."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]


def _load(name: str) -> object:
    path = _REPO / "scripts" / "ci" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


_gen = _load("generate_website_docs")
_pii = _load("check_website_docs_pii")


def test_committed_mirror_is_in_sync() -> None:
    """The same check CI runs — the published mirror must equal a fresh
    regeneration from canonical (no hand-drift)."""
    assert _gen.main(["--check"]) == 0


def test_render_strips_every_forbidden_pii_token() -> None:
    """Anything the PII guard forbids must be rewritten by the generator's map,
    on a synthetic doc packed with every private token."""
    dirty = (
        "Profile `denon82`, user `/home/ffrol/x`, dir `profile_ffroliva`, "
        "email `ffroliva@gmail.com`, name `flavio.oliva`, `Flavio`.\n"
        "Public URL github.com/ffroliva/gflow-cli must survive.\n"
    )
    out = _gen.render("SYNTHETIC.md", dirty)
    assert not _pii.find_pii(out), f"generator left PII: {_pii.find_pii(out)}"
    # Placeholders present; public handle preserved.
    assert "my-profile" in out and "your-user" in out and "your.name" in out
    assert "github.com/ffroliva/gflow-cli" in out  # public reference untouched


def test_security_reporting_row_is_semantically_rewritten() -> None:
    """SECURITY's maintainer-email reporting row becomes GitHub private
    reporting — not a placeholder email (a token swap would be wrong). Feeds the
    override's exact canonical literal, which also proves the override target
    still exists in the map (the generator raises if canonical drifts from it)."""
    # Feed ALL of SECURITY's canonical override rows (render fails loud if any
    # override target is absent — a feature that catches canonical drift).
    canonical = "\n".join(old for old, _new in _gen.FILE_OVERRIDES["SECURITY.md"]) + "\n"
    out = _gen.render("SECURITY.md", canonical)
    assert "private vulnerability reporting" in out
    assert "gmail.com" not in out  # the email is GONE, not placeholdered
    assert "@" not in out


def test_bespoke_pages_are_never_generated() -> None:
    """The site's distinct landing/onboarding pages have no canonical source."""
    for name in ("index.md", "agents.md", "installation.md", "onboarding.md"):
        assert _gen._source_for(name) is None  # noqa: SLF001


def test_nav_orphan_detection_flags_unlinked_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A published page with no `nav:` entry is a FAIL.

    Mirroring a doc and wiring it into `mkdocs.yml` are separate acts, and the
    drift check only ever caught the first — so a new page could ship live but
    unreachable. Pins both directions on a synthetic site tree.
    """
    web = tmp_path / "website" / "docs"
    web.mkdir(parents=True)
    (web / "LINKED.md").write_text("x", encoding="utf-8")
    (web / "index.md").write_text("x", encoding="utf-8")
    (tmp_path / "website" / "mkdocs.yml").write_text(
        "site_name: t\nnav:\n  - Linked: LINKED.md\n", encoding="utf-8"
    )
    monkeypatch.setattr(_gen, "_REPO", tmp_path)
    monkeypatch.setattr(_gen, "_WEB", web)

    assert _gen._nav_orphans() == []

    (web / "ORPHAN.md").write_text("x", encoding="utf-8")
    assert _gen._nav_orphans() == ["ORPHAN.md"]


def test_a_docs_link_to_a_mirrored_root_file_becomes_a_sibling_link() -> None:
    """`docs/X.md` links `../KNOWN_ISSUES.md`; on the site KNOWN_ISSUES.md is a sibling page,
    so `../` would leave the docs tree (PR #1237 review). Fragment and query survive."""
    out = _gen.render("USAGE.md", "see [KI](../KNOWN_ISSUES.md#a-b) and [C](../CHANGELOG.md)")
    assert "](KNOWN_ISSUES.md#a-b)" in out
    assert "](https://github.com/ffroliva/gflow-cli/blob/develop/CHANGELOG.md)" in out


def test_a_relative_anchor_takes_the_mkdocs_slug() -> None:
    """GitHub slugs `Ports & adapters` as `ports--adapters`; MkDocs' toc collapses the run to
    `ports-adapters` (PR #1237 review). External links keep GitHub's anchor."""
    text = "[P](#ports--adapters) [U](USER_GUIDE.md#a--b) [G](https://github.com/x#a--b)"
    out = _gen.render("ARCHITECTURE.md", text)
    assert "](#ports-adapters)" in out
    assert "](USER_GUIDE.md#a-b)" in out
    assert "](https://github.com/x#a--b)" in out


@pytest.mark.parametrize(
    ("source", "target", "expected"),
    [
        ("SYNTHETIC.md", "../PLAN.md#phase--7", "blob/develop/PLAN.md#phase--7"),
        ("USAGE.md", "../src/gflow_cli/cli.py", "blob/develop/src/gflow_cli/cli.py"),
        ("USAGE.md", "../src/gflow_cli/mcp/", "tree/develop/src/gflow_cli/mcp"),
        ("USAGE.md", "FLOW_WIRE_RPCS.md", "blob/develop/docs/FLOW_WIRE_RPCS.md"),
        (
            "USAGE.md",
            "superpowers/spikes/2026-11-10-rpc-descriptor-churn.md",
            "blob/develop/docs/superpowers/spikes/2026-11-10-rpc-descriptor-churn.md",
        ),
        ("KNOWN_ISSUES.md", "PLAN.md", "blob/develop/PLAN.md"),
        (
            "KNOWN_ISSUES.md",
            "docs/INDEX.md#topic--shortcuts",
            "blob/develop/docs/INDEX.md#topic--shortcuts",
        ),
    ],
)
def test_repository_links_use_the_canonical_target(source: str, target: str, expected: str) -> None:
    assert _gen.render(source, f"[`ref`]({target})") == (
        f"[`ref`](https://github.com/ffroliva/gflow-cli/{expected})"
    )


def test_root_source_links_to_mirrored_page_and_site_asset() -> None:
    text = "[Guide](docs/USER_GUIDE.md?q=1#a--b) [CSS](website/docs/stylesheets/extra.css)"
    assert _gen.render("KNOWN_ISSUES.md", text) == (
        "[Guide](USER_GUIDE.md?q=1#a-b) [CSS](stylesheets/extra.css)"
    )


def test_nested_site_assets_resolve_relative_to_the_published_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = tmp_path / "docs"
    web = tmp_path / "website" / "docs"
    for base in (docs, web):
        (base / "images").mkdir(parents=True)
        (base / "images" / "diagram.svg").touch()
    monkeypatch.setattr(_gen, "_REPO", tmp_path)
    monkeypatch.setattr(_gen, "_DOCS", docs)
    monkeypatch.setattr(_gen, "_WEB", web)
    text = "![diagram](../images/diagram.svg#a--b) and [missing](absent.md#a--b)"
    assert _gen.render("guides/example.md", text) == (
        "![diagram](../images/diagram.svg#a-b) and [missing](absent.md#a--b)"
    )


def test_link_examples_in_inline_code_and_fences_are_literal() -> None:
    example = "[plan](../PLAN.md) [anchor](#a--b)"
    literal = (
        f"`{example}` and ``a ` {example}``\n"
        f"````md\n```\n{example}\n````\n"
        f"> ~~~markdown\n> {example}\n> ~~~~\n"
    )
    assert _gen.render("USAGE.md", literal + "[`real`](#a--b)") == literal + "[`real`](#a-b)"


@pytest.mark.parametrize(
    "scheme", ["http", "https", "mailto", "tel", "data", "gflow", "capabilities"]
)
def test_non_file_schemes_keep_their_fragments(scheme: str) -> None:
    text = f"[example]({scheme}:example#a--b)"
    assert _gen.render("SYNTHETIC.md", text) == text


def test_check_reports_unresolved_links_on_bespoke_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    web = tmp_path / "website" / "docs"
    web.mkdir(parents=True)
    monkeypatch.setattr(_gen, "_REPO", tmp_path)
    monkeypatch.setattr(_gen, "_DOCS", tmp_path / "docs")
    monkeypatch.setattr(_gen, "_WEB", web)
    (web.parent / "private.txt").touch()
    (web / "index.md").write_text(
        "```md\n[example](missing.md)\n```\n`[example](missing.md)`\n"
        "[bad](missing.md#a--b) and [outside](../private.txt)\n[case](INDEX.md)\n",
        encoding="utf-8",
    )
    assert _gen.main(["--check"]) == 1
    assert capsys.readouterr().out.splitlines() == [
        "UNRESOLVED-LINK: website/docs/index.md:5: missing.md#a--b",
        "UNRESOLVED-LINK: website/docs/index.md:5: ../private.txt",
        "UNRESOLVED-LINK: website/docs/index.md:6: INDEX.md",
    ]


def test_escaped_backticks_and_link_titles_do_not_hide_or_invent_links(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = tmp_path / "docs"
    web = tmp_path / "website" / "docs"
    docs.mkdir(parents=True)
    web.mkdir(parents=True)
    (tmp_path / "PLAN.md").touch()
    (web / "USER_GUIDE.md").touch()
    (docs / "USER_GUIDE.md").touch()
    monkeypatch.setattr(_gen, "_REPO", tmp_path)
    monkeypatch.setattr(_gen, "_DOCS", docs)
    monkeypatch.setattr(_gen, "_WEB", web)

    text = (
        r"Escaped \` [Plan](../PLAN.md) \` and "
        r'[Guide](USER_GUIDE.md "See [missing](missing.md)").'
    )
    rendered = _gen.render("GUIDE.md", text)
    assert "](https://github.com/ffroliva/gflow-cli/blob/develop/PLAN.md)" in rendered
    assert "[missing](missing.md)" in rendered
    (web / "GUIDE.md").write_text(rendered, encoding="utf-8")
    assert _gen.main(["--check"]) == 0


def test_reference_definitions_and_markdown_escaped_destinations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = tmp_path / "docs"
    web = tmp_path / "website" / "docs"
    docs.mkdir(parents=True)
    web.mkdir(parents=True)
    (tmp_path / "PLAN.md").touch()
    (docs / "part(1).md").touch()
    (web / "part(1).md").touch()
    monkeypatch.setattr(_gen, "_REPO", tmp_path)
    monkeypatch.setattr(_gen, "_DOCS", docs)
    monkeypatch.setattr(_gen, "_WEB", web)

    source = (
        "[Plan][p] [Escaped](part\\(1\\).md#a--b) [Pct](part%281%29.md#a--b)\n\n"
        "[p]: ../PLAN.md#s--1\n"
        "[e]: part\\(1\\).md#a--b\n"
    )
    rendered = _gen.render("SYNTHETIC.md", source)
    assert "[p]: https://github.com/ffroliva/gflow-cli/blob/develop/PLAN.md#s--1" in rendered
    assert "[Escaped](part%281%29.md#a-b)" in rendered
    assert "[Pct](part%281%29.md#a-b)" in rendered
    assert "[e]: part%281%29.md#a-b" in rendered
    (web / "SYNTHETIC.md").write_text(
        "[Escaped](part\\(1\\).md#a-b)\n\n[bad]: missing.md\n",
        encoding="utf-8",
    )
    unresolved = list(_gen._unresolved_relative_links())
    assert unresolved == ["UNRESOLVED-LINK: website/docs/SYNTHETIC.md:3: missing.md"]


def test_nested_parens_indented_code_block_boundaries_and_char_refs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = tmp_path / "docs"
    web = tmp_path / "website" / "docs"
    docs.mkdir(parents=True)
    web.mkdir(parents=True)
    (tmp_path / "PLAN.md").touch()
    (docs / "plan(v1(draft)).md").touch()
    (docs / "café.md").touch()
    (web / "café.md").touch()
    monkeypatch.setattr(_gen, "_REPO", tmp_path)
    monkeypatch.setattr(_gen, "_DOCS", docs)
    monkeypatch.setattr(_gen, "_WEB", web)

    source = (
        "    [IndentedCode](missing.md)\n\n"
        "- `open\n"
        "- [Plan](../PLAN.md) close`\n\n"
        "[Nested](plan(v1(draft)).md) and [Entity](caf&eacute;.md#a--b)\n"
    )
    rendered = _gen.render("SYNTHETIC.md", source)
    assert "    [IndentedCode](missing.md)" in rendered
    assert "](https://github.com/ffroliva/gflow-cli/blob/develop/PLAN.md)" in rendered
    assert (
        "[Nested](https://github.com/ffroliva/gflow-cli/blob/develop/docs/plan%28v1%28draft%29%29.md)"
        in rendered
    )
    assert "[Entity](caf%C3%A9.md#a-b)" in rendered

    (web / "SYNTHETIC.md").write_text(
        "    [IndentedCode](missing.md)\n[Entity](caf&eacute;.md#a-b)\n",
        encoding="utf-8",
    )
    assert list(_gen._unresolved_relative_links()) == []


def test_list_item_continuation_paragraph_links_are_rewritten_and_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = tmp_path / "docs"
    web = tmp_path / "website" / "docs"
    docs.mkdir(parents=True)
    web.mkdir(parents=True)
    (tmp_path / "PLAN.md").touch()
    monkeypatch.setattr(_gen, "_REPO", tmp_path)
    monkeypatch.setattr(_gen, "_DOCS", docs)
    monkeypatch.setattr(_gen, "_WEB", web)

    ordered = "1.  Item\n\n    [Plan](../PLAN.md)\n"
    assert [t for _, _, t in _gen._relative_links(ordered)] == ["../PLAN.md"]
    assert _gen.render("SYNTHETIC.md", ordered) == (
        "1.  Item\n\n    [Plan](https://github.com/ffroliva/gflow-cli/blob/develop/PLAN.md)\n"
    )

    bullet = "- Item\n\n    [Plan](../PLAN.md)\n"
    assert [t for _, _, t in _gen._relative_links(bullet)] == ["../PLAN.md"]

    indented_in_list = "1.  Item\n\n        [Code](missing.md)\n"
    assert list(_gen._relative_links(indented_in_list)) == []

    after_list_ends = "1.  Item\n\nParagraph\n\n    [Code](missing.md)\n"
    assert list(_gen._relative_links(after_list_ends)) == []

    (web / "SYNTHETIC.md").write_text("1.  Item\n\n    [Bad](missing.md)\n", encoding="utf-8")
    assert list(_gen._unresolved_relative_links()) == [
        "UNRESOLVED-LINK: website/docs/SYNTHETIC.md:3: missing.md"
    ]


def test_fenced_code_block_after_indented_code_block_is_masked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = tmp_path / "docs"
    web = tmp_path / "website" / "docs"
    docs.mkdir(parents=True)
    web.mkdir(parents=True)
    (tmp_path / "PLAN.md").touch()
    monkeypatch.setattr(_gen, "_REPO", tmp_path)
    monkeypatch.setattr(_gen, "_DOCS", docs)
    monkeypatch.setattr(_gen, "_WEB", web)

    only_fence = "    example\n\n```\n[Example](missing.md)\n```\n"
    assert list(_gen._relative_links(only_fence)) == []
    (web / "SYNTHETIC.md").write_text(only_fence, encoding="utf-8")
    assert list(_gen._unresolved_relative_links()) == []

    with_after = f"{only_fence}[After](../PLAN.md)\n"
    assert [t for _, _, t in _gen._relative_links(with_after)] == ["../PLAN.md"]
    assert _gen.render("SYNTHETIC.md", with_after) == (
        f"{only_fence}[After](https://github.com/ffroliva/gflow-cli/blob/develop/PLAN.md)\n"
    )

    no_blank = "    example\n```\n[Example](missing.md)\n```\n[After](../PLAN.md)\n"
    assert [t for _, _, t in _gen._relative_links(no_blank)] == ["../PLAN.md"]

    indented_ticks = "    ```\n    [Example](missing.md)\n\n[After](../PLAN.md)\n"
    assert [t for _, _, t in _gen._relative_links(indented_ticks)] == ["../PLAN.md"]

    inside_list = (
        "1.  Item\n\n    ```\n    [Example](missing.md)\n    ```\n\n    [Plan](../PLAN.md)\n"
    )
    assert [t for _, _, t in _gen._relative_links(inside_list)] == ["../PLAN.md"]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("Paragraph\n2. item\n\n    [Example](missing.md)\n", []),
        ("Paragraph\n1. item\n\n    [Plan](../PLAN.md)\n", ["../PLAN.md"]),
        (
            "1.  Item\n\n    ~~~\n    example\n\n[Issues](../KNOWN_ISSUES.md)\n",
            ["../KNOWN_ISSUES.md"],
        ),
        (
            "> ~~~\n> [Example](missing.md)\n\n[Issues](../KNOWN_ISSUES.md)\n",
            ["../KNOWN_ISSUES.md"],
        ),
        ("```\n[Example](missing.md)\n\n[AlsoInside](missing.md)\n", []),
        (
            "- ~~~\n  [Example](missing.md)\n  ~~~\n\n[Issues](../KNOWN_ISSUES.md)\n",
            ["../KNOWN_ISSUES.md"],
        ),
        (
            "- - ~~~\n    [Example](missing.md)\n    ~~~\n\n[Issues](../KNOWN_ISSUES.md)\n",
            ["../KNOWN_ISSUES.md"],
        ),
        (
            "1. Item\n2. ~~~\n   [Example](missing.md)\n   ~~~\n\n[Out](../PLAN.md)\n",
            ["../PLAN.md"],
        ),
        (
            "> - ~~~\n>   [Example](missing.md)\n>   ~~~\n>\n> [Issues](../KNOWN_ISSUES.md)\n",
            ["../KNOWN_ISSUES.md"],
        ),
        (
            "-     [Code](missing.md)\n      [Code2](missing.md)\n\n  [Plan](../PLAN.md)\n",
            ["../PLAN.md"],
        ),
        ("-\n\n    [Code](missing.md)\n", []),
        ("-\n  [Plan](../PLAN.md)\n\n  [Plan2](../PLAN.md)\n", ["../PLAN.md", "../PLAN.md"]),
        ("-\tItem\n\n\t[Plan](../PLAN.md)\n", ["../PLAN.md"]),
        ("-\tItem\n\n\t\t[Code](missing.md)\n", []),
        ("# Heading\n    [Code](missing.md)\n", []),
        ("---\n    [Code](missing.md)\n", []),
        ("Heading\n===\n    [Code](missing.md)\n", []),
        (">     [Code](missing.md)\n", []),
        ("> quote\n>     [Plan](../PLAN.md)\n", ["../PLAN.md"]),
        ("<!--\n[Commented](missing.md)\n-->\n[Real](../PLAN.md)\n", ["../PLAN.md"]),
        ("<div>\n[Raw](missing.md)\n</div>\n\n[Real](../PLAN.md)\n", ["../PLAN.md"]),
        ("<details>\n\n[Real](../PLAN.md)\n\n</details>\n", ["../PLAN.md"]),
        ('<a title="[Fake](missing.md)">x</a> [Real](../PLAN.md)\n', ["../PLAN.md"]),
        ("[![alt](img.png)](../PLAN.md)\n", ["img.png", "../PLAN.md"]),
        ("![alt [inner](../PLAN.md)](img.png)\n", ["../PLAN.md", "img.png"]),
        ("[outer [inner](../PLAN.md)](missing.md)\n", ["../PLAN.md"]),
        (r"\![alt](../PLAN.md)" + "\n", ["../PLAN.md"]),
        ("- Item\n\n  [p]: ../PLAN.md\n\n  [Plan][p]\n", ["../PLAN.md"]),
        ("> [p]: ../PLAN.md\n>\n> [Plan][p]\n", ["../PLAN.md"]),
        ("Paragraph\n[p]: missing.md\n", []),
    ],
)
def test_commonmark_container_fence_and_inline_edge_cases(source: str, expected: list[str]) -> None:
    assert [t for _, _, t in _gen._relative_links(source)] == expected


def test_link_destination_edge_cases_are_rewritten_and_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = tmp_path / "docs"
    web = tmp_path / "website" / "docs"
    docs.mkdir(parents=True)
    web.mkdir(parents=True)
    (tmp_path / "PLAN.md").touch()
    (docs / "src").mkdir()
    (docs / "USER_GUIDE.md").touch()
    monkeypatch.setattr(_gen, "_REPO", tmp_path)
    monkeypatch.setattr(_gen, "_DOCS", docs)
    monkeypatch.setattr(_gen, "_WEB", web)
    gh = "https://github.com/ffroliva/gflow-cli"

    # An angle-bracket destination is a link, not an HTML tag.
    angle = "[Sources](<src>)\n"
    assert [t for _, _, t in _gen._relative_links(angle)] == ["src"]
    assert _gen.render("SYNTHETIC.md", angle) == f"[Sources](<{gh}/tree/develop/docs/src>)\n"

    # A malformed external URL is skipped without aborting the scan.
    bad_url = "[Draft](https://[example) then [Plan](../PLAN.md)\n"
    assert [t for _, _, t in _gen._relative_links(bad_url)] == ["../PLAN.md"]

    # Character references decode before the URL is split at '#'.
    entity = "[Guide](..&#47;docs&#47;USER_GUIDE.md)\n"
    assert _gen.render("SYNTHETIC.md", entity) == f"[Guide]({gh}/blob/develop/docs/USER_GUIDE.md)\n"
    (web / "SYNTHETIC.md").write_text("[Guide](missing&#47;page.md)\n", encoding="utf-8")
    assert list(_gen._unresolved_relative_links()) == [
        "UNRESOLVED-LINK: website/docs/SYNTHETIC.md:1: missing&#47;page.md"
    ]
