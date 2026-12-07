"""Offline coverage for the website-docs mirror generator
(scripts/ci/generate_website_docs.py) + the sync it enforces.

Two guarantees: (1) the generator's anonymization map produces PII-clean output
(every FORBIDDEN token from check_website_docs_pii.py is rewritten), and (2) the
committed mirror is actually in sync with what the generator produces — a
regression net for the whole docs/→website/docs pipeline."""

from __future__ import annotations

import importlib.util
import json
import sys
import time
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


def _ignore_descriptions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Synthetic link trees carry no front matter; descriptions are tested on their own."""
    monkeypatch.setattr(_gen, "DESCRIPTIONS", {})
    monkeypatch.setattr(_gen, "_description_problems", lambda: iter(()))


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
        f"> ~~~markdown\n> {example}\n> ~~~\n"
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
    _ignore_descriptions(monkeypatch)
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
    _ignore_descriptions(monkeypatch)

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


def test_nested_parens_code_span_boundaries_and_char_refs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = tmp_path / "docs"
    web = tmp_path / "website" / "docs"
    docs.mkdir(parents=True)
    web.mkdir(parents=True)
    (tmp_path / "PLAN.md").touch()
    (docs / "plan(v1).md").touch()
    (docs / "café.md").touch()
    (web / "café.md").touch()
    monkeypatch.setattr(_gen, "_REPO", tmp_path)
    monkeypatch.setattr(_gen, "_DOCS", docs)
    monkeypatch.setattr(_gen, "_WEB", web)

    source = (
        "- `open\n"
        "- [Plan](../PLAN.md) close`\n\n"
        "[Nested](plan(v1).md) and [Entity](caf&eacute;.md#a--b)\n"
    )
    rendered = _gen.render("SYNTHETIC.md", source)
    assert "](https://github.com/ffroliva/gflow-cli/blob/develop/PLAN.md)" in rendered
    assert (
        "[Nested](https://github.com/ffroliva/gflow-cli/blob/develop/docs/plan%28v1%29.md)"
        in rendered
    )
    assert "[Entity](caf%C3%A9.md#a-b)" in rendered

    (web / "SYNTHETIC.md").write_text("[Entity](caf&eacute;.md#a-b)\n", encoding="utf-8")
    assert list(_gen._unresolved_relative_links()) == []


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
    for bad_url in (
        "[Draft](https://[example) then [Plan](../PLAN.md)\n",
        "[Draft](https&#58;//[example) then [Plan](../PLAN.md)\n",
        "[Draft](&#32;//[example) then [Plan](../PLAN.md)\n",
    ):
        assert [t for _, _, t in _gen._relative_links(bad_url)] == ["../PLAN.md"]
        assert f"[Plan]({gh}/blob/develop/PLAN.md)" in _gen.render("SYNTHETIC.md", bad_url)

    # Character references decode before the URL is split at '#'.
    entity = "[Guide](..&#47;docs&#47;USER_GUIDE.md)\n"
    assert _gen.render("SYNTHETIC.md", entity) == f"[Guide]({gh}/blob/develop/docs/USER_GUIDE.md)\n"
    (web / "SYNTHETIC.md").write_text("[Guide](missing&#47;page.md)\n", encoding="utf-8")
    assert list(_gen._unresolved_relative_links()) == [
        "UNRESOLVED-LINK: website/docs/SYNTHETIC.md:1: missing&#47;page.md"
    ]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        # A stray backtick in a table row or around a heading does not hide the lines between.
        ("| a ` x |\n| [L](FOO.md) |\n| b ` y |\n", ["FOO.md"]),
        ("para `one\n# Head [L](FOO.md)\nmore ` two\n", ["FOO.md"]),
        # A backticked comment opener does not open a comment.
        ("`<!--` [L](FOO.md) `-->`\n", ["FOO.md"]),
        ("<!-- [Hidden](missing.md) -->\n[L](FOO.md)\n", ["FOO.md"]),
        # Text after a comment that closes mid-line is not a reference definition.
        ("Text <!--\n--> [r]: missing.md\n[s]: FOO.md\n", ["FOO.md"]),
        ("> [r]: FOO.md\n", ["FOO.md"]),
        ("[Abs](/site/page.md) [L](FOO.md)\n", ["FOO.md"]),
        ("[Enc](&#47;site/page.md) [L](FOO.md)\n", ["FOO.md"]),
        ("[M](mailto&#58;a@example.com) [L](FOO.md)\n", ["FOO.md"]),
        # Two levels of balanced parentheses stay in the destination.
        ("[L](a(b(c)).md)\n", ["a(b(c)).md"]),
        # A link-shaped title of a reference definition is not a second link.
        ('[g]: FOO.md "See [d](missing.md)"\n', ["FOO.md"]),
        # Text after the destination makes the line prose, so its inline link is scanned.
        ("Text\n[g]: FOO.md [d](bar.md)\n", ["bar.md"]),
        ("[r]: FOO.md and [Broken](missing.md)\n", ["missing.md"]),
        # Titles are greedy, as the renderer reads them: each line below is one definition.
        ("[a]: A.md 'it's'\n", ["A.md"]),
        ('[a]: A.md "a "b" c"\n', ["A.md"]),
        ("[a]: A.md (see (x))\n", ["A.md"]),
        ("[a]: A.md (see [d](B.md))\n", ["A.md"]),
        ('[a]: A.md "t"   \n', ["A.md"]),
        # An inline title ends at the first quote followed by ")", as the renderer reads it.
        ('x [l](A.md "a "b" c") y\n', ["A.md"]),
        ('[l](A.md "a) b") [m](B.md)\n', ["A.md", "B.md"]),
        ('[l](A.md "t") and [m](B.md "u")\n', ["A.md", "B.md"]),
        # A title of any length is consumed whole, on its own line or the next.
        ('[l](A.md "' + "a" * 300 + ' See [m](missing.md)")\n', ["A.md"]),
        ('[l](A.md\n"t [m](missing.md)") x\n', ["A.md"]),
        ("[l](A.md \"\") [m](B.md 'it's')\n", ["A.md", "B.md"]),
        # A title ends only at its own quote on its own line.
        ('[l](A.md "t\') [m](B.md) x")\n', ["A.md"]),
        # The opening quote never closes its own title (an unterminated title; see _mask).
        ('[l](A.md ") [m](B.md)\n', ["B.md"]),
        ('[l](A.md "t\n\nu") [m](B.md)\n', ["B.md"]),
        # A blank line before the title ends the paragraph, so the quoted text is prose.
        ('[l](A.md\n\n"t [m](B.md)")\n', ["B.md"]),
        ('[l](A.md\n \n"t [m](B.md)")\n', ["B.md"]),
        ('[l](A.md \t\n\t"t [m](B.md)")\n', ["A.md"]),
        ('[l](A.md\r\n\r\n"t [m](B.md)")\r\n', ["B.md"]),
        # Any whitespace may precede the title, and a line of NBSP is not blank.
        ('[l](A.md\xa0"t [m](B.md)")\n', ["A.md"]),
        ('[l](A.md\x0c"t [m](B.md)")\n', ["A.md"]),
        ('[l](A.md\n\xa0\n"t [m](B.md)")\n', ["A.md"]),
    ],
)
def test_masking_keeps_links_outside_code_and_comments(source: str, expected: list[str]) -> None:
    assert [t for _, _, t in _gen._relative_links(source)] == expected


def test_a_link_outside_the_repository_is_left_as_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    docs = repo / "docs"
    web = repo / "website" / "docs"
    docs.mkdir(parents=True)
    web.mkdir(parents=True)
    (tmp_path / "outside.md").touch()
    monkeypatch.setattr(_gen, "_REPO", repo)
    monkeypatch.setattr(_gen, "_DOCS", docs)
    monkeypatch.setattr(_gen, "_WEB", web)

    assert _gen.render("SYNTHETIC.md", "[O](../../outside.md)\n") == "[O](../../outside.md)\n"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        # A backtick fence whose info string holds a backtick is a code span line, not a fence.
        ("``` `x` [L](FOO.md)\n[M](BAR.md)\n", ["FOO.md", "BAR.md"]),
        # A fence line with an info string does not close an open fence.
        ("```\n```py\n[X](missing.md)\n```\n[L](FOO.md)\n", ["FOO.md"]),
        # A tilde fence does not close a backtick fence.
        ("```\n~~~\n[X](missing.md)\n```\n[L](FOO.md)\n", ["FOO.md"]),
        # The renderer shows an unclosed fence as text, so it masks nothing.
        ("```\n[L](FOO.md)\n", ["FOO.md"]),
        ("<!--\n```markdown\n-->\n[L](FOO.md)\n", ["FOO.md"]),
        # Closed after the comment, superfences renders it as code, so the link inside is code.
        ("<!--\n```\n-->\n[X](missing.md)\n```\n\n[L](FOO.md)\n", ["FOO.md"]),
        ("```\n[X](missing.md)\n```\n```\n[L](FOO.md)\n", ["FOO.md"]),
        ("```[L](FOO.md)\n", ["FOO.md"]),
        # Measured on the site's renderer: a fence closes only on the same marker at the same
        # length, and after one that never closes, no later line opens a fence.
        ("```\n~~~\n[X](B.md)\n~~~\n[L](A.md)\n", ["B.md", "A.md"]),
        ("```\n[X](B.md)\n````\n\n[L](A.md)\n", ["B.md", "A.md"]),
        ("~~~~\n[X](B.md)\n~~~~~\n\n[L](A.md)\n", ["B.md", "A.md"]),
        ("````\n[X](B.md)\n```\n````\n\n[L](A.md)\n", ["A.md"]),
        ("``` `x` [L](A.md)\n\n```\n[M](B.md)\n```\n\n[N](C.md)\n", ["A.md", "C.md"]),
        ("```\n[X](B.md)\n```\n\n```\n[Y](C.md)\n\n[L](A.md)\n", ["C.md", "A.md"]),
        ("> ```\n> [X](B.md)\n> ```\n\n[L](A.md)\n", ["A.md"]),
        # A closer sits no deeper in a blockquote than its opener.
        (
            "```markdown\n> ```python\n> x\n> ```\n```\n\n[a](mid.md)\n\n"
            "```bash\nls\n```\n[b](A.md)\n",
            ["mid.md", "A.md"],
        ),
        ("```\n[X](B.md)\n> ```\n\n[L](A.md)\n", ["B.md", "A.md"]),
        # A deeper quote abandons a fence; a shallower one continues it until a blank line, and a
        # line holding only spaces after the prefix is content, not a blank line.
        ("> ~~~\n>> [X](B.md)\n> ~~~\n\n[L](A.md)\n", ["B.md", "A.md"]),
        (">> ~~~\n>   [X](B.md)\n>> ~~~\n\n[L](A.md)\n", ["A.md"]),
        (">> ~~~\n>\n>   [X](B.md)\n>> ~~~\n\n[L](A.md)\n", ["B.md", "A.md"]),
        (">> ~~~\n>>    \n>   [X](B.md)\n>> ~~~\n\n[L](A.md)\n", ["A.md"]),
        (">> ~~~\n>\n>> y\n>   [X](B.md)\n>> ~~~\n\n[L](A.md)\n", ["A.md"]),
        # Python-Markdown empties a line of spaces before superfences runs, so it is a blank line.
        (">> ~~~\n     \n>  [X](B.md)\n>> ~~~\n\n[L](A.md)\n", ["B.md", "A.md"]),
        # Lines split at "\n", "\r\n" and a bare "\r", as Markdown splits them; a form feed is text.
        ("~~~\nfoo\x0c~~~\n[x](B.md)\n~~~\n\n[r](A.md)\n", ["A.md"]),
        ("~~~\nfoo\r~~~\n[x](B.md)\n~~~\n\n[r](A.md)\n", ["B.md", "A.md"]),
        ("~~~\n[x](B.md)\r~~~\n\n[r](A.md)\n", ["A.md"]),
        # Outside a quote, a line of other whitespace is blank, not a shorter prefix.
        ("  ~~~\n\x0b\n  [x](B.md)\n  ~~~\n\n[r](A.md)\n", ["A.md"]),
        # Prefixes are measured in columns after tabs expand to stops of four, as Markdown does.
        (">   ~~~\n>\t[x](B.md)\n>   ~~~\n\n[L](A.md)\n", ["A.md"]),
        (">\t~~~\n>   [x](B.md)\n>   ~~~\n\n[L](A.md)\n", ["A.md"]),
        ("  ~~~\n\t[x](B.md)\n  ~~~\n\n[L](A.md)\n", ["A.md"]),
        # A prefix one column shorter than the opener's abandons the fence, quoted or not.
        ("> ~~~\n>[X](B.md)\n> ~~~\n\n[L](A.md)\n", ["B.md", "A.md"]),
        (" ~~~\n[X](B.md)\n ~~~\n\n[L](A.md)\n", ["B.md", "A.md"]),
        # A line with a shorter prefix abandons a quoted fence; it does not close it.
        ("> ~~~\n> [X](B.md)\n~~~\n\n[L](A.md)\n", ["B.md", "A.md"]),
        # A blank line ends a blockquote only when the next line is not quoted.
        ("> ```\n> [in](B.md)\n\n> ```\n[y](A.md)\n", ["A.md"]),
        ("> ```\n> [in](B.md)\n   \n> ```\n[y](A.md)\n", ["A.md"]),
        ("> ```\n> [in](B.md)\n\n\n> ```\n[y](A.md)\n", ["A.md"]),
        ("> ```\n> [in](B.md)\n\n> ```\n> [real](A.md)\n> ```\n", ["A.md"]),
        # After an unclosed fence, no fence opens in the rest of its quote.
        ("> ```\n> ~~~\n> [B](B.md)\n> ~~~\n", ["B.md"]),
        ("> ```\n> x\n>\n> ~~~\n> [B](B.md)\n> ~~~\n", ["B.md"]),
        # The line that abandons a fence is consumed, never read as an opener.
        (
            "> ```\n> ~~~\n> [B](B.md)\n> ~~~\n\n~~~\n[C](C.md)\n~~~\n[D](D.md)\n",
            ["B.md", "C.md", "D.md"],
        ),
        (
            "> ```\n> ~~~\n> [B](B.md)\n> ~~~\n\n~~~\n[C](C.md)\n~~~\n[D](D.md)\n"
            "~~~\n[E](E.md)\n~~~\n[F](F.md)\n",
            ["B.md", "C.md", "E.md", "F.md"],
        ),
        # A blockquoted fence that does not close before the quote ends renders as text.
        (
            "> ```\n> [X](B.md)\n\n[M](C.md)\n\n```\n[L](A.md)\n```\n[N](D.md)\n",
            ["B.md", "C.md", "D.md"],
        ),
        # A header superfences rejects is text, so a later fence still opens.
        ("``` invalid stuff\n\n~~~\n[c](B.md)\n~~~\n\n[r](A.md)\n", ["A.md"]),
        ("```py x\n\n~~~\n[c](B.md)\n~~~\n\n[r](A.md)\n", ["A.md"]),
        ('```py x="1"\n\n~~~\n[c](B.md)\n~~~\n\n[r](A.md)\n', ["A.md"]),
        ("```py{.x}\n\n~~~\n[c](B.md)\n~~~\n\n[r](A.md)\n", ["A.md"]),
        # A header it accepts opens a fence that never closes, so the rest renders as text.
        ('```py title="a b"\n\n~~~\n[c](B.md)\n~~~\n\n[r](A.md)\n', ["B.md", "A.md"]),
        ("```{.py}\n\n~~~\n[c](B.md)\n~~~\n\n[r](A.md)\n", ["B.md", "A.md"]),
        ("```c++ hl_lines='1'\n\n~~~\n[c](B.md)\n~~~\n\n[r](A.md)\n", ["B.md", "A.md"]),
        # Option values are checked too, and options need no space before them.
        ('```py hl_lines="abc"\n\n~~~\n[c](B.md)\n~~~\n\n[r](A.md)\n', ["A.md"]),
        ('```py linenums="abc"\n\n~~~\n[c](B.md)\n~~~\n\n[r](A.md)\n', ["A.md"]),
        ('```py title="a" b"\n\n~~~\n[c](B.md)\n~~~\n\n[r](A.md)\n', ["A.md"]),
        ('```py hl_lines="1 2-3"\n\n~~~\n[c](B.md)\n~~~\n\n[r](A.md)\n', ["B.md", "A.md"]),
        ('```title="x"\n\n~~~\n[c](B.md)\n~~~\n\n[r](A.md)\n', ["B.md", "A.md"]),
        ('```py title="a"linenums="1"\n\n~~~\n[c](B.md)\n~~~\n\n[r](A.md)\n', ["B.md", "A.md"]),
        # Each option ends at a space or the end of the line; a value may run on to a later quote
        # that does, and superfences then reads its options again and ignores what is not one.
        ('~~~python hl_lines="1"title\n[x](B.md)\n~~~\n\n[r](A.md)\n', ["B.md", "A.md"]),
        ("~~~python title=\"a\"title='b'\n[x](B.md)\n~~~\n\n[r](A.md)\n", ["B.md", "A.md"]),
        ('~~~python linenums="1"title\n[x](B.md)\n~~~\n\n[r](A.md)\n', ["B.md", "A.md"]),
        ('~~~python title="a" - "\n[x](B.md)\n~~~\n\n[r](A.md)\n', ["A.md"]),
        ('~~~python title="a" "title"\n[x](B.md)\n~~~\n\n[r](A.md)\n', ["A.md"]),
        ("~~~python title='b'\n[x](B.md)\n~~~\n\n[r](A.md)\n", ["A.md"]),
        # hl_lines must be whole numbers and ranges, not only start with a digit.
        ('~~~python hl_lines="1x"\n[x](B.md)\n~~~\n\n[r](A.md)\n', ["B.md", "A.md"]),
        ('~~~python hl_lines="1-2-3"\n[x](B.md)\n~~~\n\n[r](A.md)\n', ["B.md", "A.md"]),
        # A repeated option keeps its last value.
        ('~~~python hl_lines hl_lines="1"\n[x](B.md)\n~~~\n\n[r](A.md)\n', ["A.md"]),
        ('~~~python hl_lines="1" hl_lines\n[x](B.md)\n~~~\n\n[r](A.md)\n', ["B.md", "A.md"]),
        # A closing fence may carry trailing spaces or tabs.
        ("~~~\n[x](B.md)\n~~~  \n\n[r](A.md)\n", ["A.md"]),
        # A bare title takes its own name as its value; bare linenums and hl_lines are refused.
        ("~~~python title\n[x](B.md)\n~~~\n\n[r](A.md)\n", ["A.md"]),
        ("~~~python linenums\n[x](B.md)\n~~~\n\n[r](A.md)\n", ["B.md", "A.md"]),
        ("~~~python hl_lines\n[x](B.md)\n~~~\n\n[r](A.md)\n", ["B.md", "A.md"]),
        # linenums is checked by prefix: any value that starts with a digit opens the fence.
        ('~~~python linenums="2 "\n[x](B.md)\n~~~\n\n[r](A.md)\n', ["A.md"]),
        ('~~~python linenums="2-3"\n[x](B.md)\n~~~\n\n[r](A.md)\n', ["A.md"]),
        ('~~~python linenums=" 2"\n[x](B.md)\n~~~\n\n[r](A.md)\n', ["B.md", "A.md"]),
    ],
)
def test_fence_opening_and_closing_rules(source: str, expected: list[str]) -> None:
    assert [t for _, _, t in _gen._relative_links(source)] == expected


def test_many_unclosed_fences_do_not_exhaust_the_stack() -> None:
    assert list(_gen._relative_links("```x\n" * 3000 + "[L](FOO.md)\n"))[0][2] == "FOO.md"


@pytest.mark.parametrize(
    "source",
    [
        # A lazy "<!--.*?-->" regex rescans to the end once per opener: about 10 s.
        "<!--" * 20000 + "\n[L](FOO.md)\n",
        # A lazy inline-title regex rescans the rest of the line once per "](": about 30 s.
        '](a "' * 20000 + "\n[L](FOO.md)\n",
    ],
)
def test_hostile_lines_scan_in_linear_time(source: str) -> None:
    start = time.perf_counter()
    assert [t for _, _, t in _gen._relative_links(source)] == ["FOO.md"]
    assert time.perf_counter() - start < 5.0


def _site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    docs = tmp_path / "docs"
    web = tmp_path / "website" / "docs"
    docs.mkdir(parents=True)
    web.mkdir(parents=True)
    monkeypatch.setattr(_gen, "_REPO", tmp_path)
    monkeypatch.setattr(_gen, "_DOCS", docs)
    monkeypatch.setattr(_gen, "_WEB", web)
    return docs, web


def test_a_link_to_a_site_only_page_keeps_its_path_and_takes_the_slug(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, web = _site(tmp_path, monkeypatch)
    (web / "agents.md").touch()  # bespoke page, no canonical source
    assert _gen.render("USAGE.md", "[A](agents.md#x--y)\n") == "[A](agents.md#x-y)\n"


def test_file_lookups_are_case_exact_on_every_platform(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs, web = _site(tmp_path, monkeypatch)
    (docs / "USAGE.md").touch()
    (web / "USAGE.md").touch()
    (tmp_path / "PLAN.md").touch()
    # A case mismatch or a trailing dot names no file on a case-sensitive host: left for --check.
    assert _gen.render("GUIDE.md", "[u](usage.md) [p](../plan.md) [d](../PLAN.md.)\n") == (
        "[u](usage.md) [p](../plan.md) [d](../PLAN.md.)\n"
    )


def test_an_unmirrored_image_links_to_the_raw_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs, _ = _site(tmp_path, monkeypatch)
    (docs / "assets").mkdir()
    (docs / "assets" / "shot.png").touch()
    (docs / "assets" / "LOGO.PNG").touch()
    raw = "https://github.com/ffroliva/gflow-cli/raw/develop/docs/assets"
    assert _gen.render("GUIDE.md", "![s](assets/shot.png) ![l](assets/LOGO.PNG)\n") == (
        f"![s]({raw}/shot.png) ![l]({raw}/LOGO.PNG)\n"
    )


def test_links_are_rewritten_in_document_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _site(tmp_path, monkeypatch)
    (tmp_path / "PLAN.md").touch()
    plan = "https://github.com/ffroliva/gflow-cli/blob/develop/PLAN.md"
    # A reference definition is found by a second pattern but must still land in place.
    source = "[p]: ../PLAN.md\n\n[Plan](../PLAN.md#s)\n"
    assert _gen.render("GUIDE.md", source) == f"[p]: {plan}\n\n[Plan]({plan}#s)\n"


def test_check_line_numbers_and_percent_encoded_targets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, web = _site(tmp_path, monkeypatch)
    (web / "MY PAGE.md").touch()
    (web / "GUIDE.md").write_text(
        "<!--\nnote\n-->\n[ok](MY%20PAGE.md)\n[bad](missing.md)\n", encoding="utf-8"
    )
    assert list(_gen._unresolved_relative_links()) == [
        "UNRESOLVED-LINK: website/docs/GUIDE.md:5: missing.md"
    ]


def test_every_mirrored_page_has_a_description_within_the_length() -> None:
    names = {p.relative_to(_gen._WEB).as_posix() for p in _gen._mirrored_targets()}  # noqa: SLF001
    assert set(_gen.DESCRIPTIONS) == {n for n in names if n.endswith(".md")}
    assert all(len(d) in _gen.DESCRIPTION_LENGTH for d in _gen.DESCRIPTIONS.values())
    # json.dumps is valid YAML only for printable text (DEL, C1 and NEL break or change it)
    assert all(d.isprintable() for d in _gen.DESCRIPTIONS.values())
    assert len(set(_gen.DESCRIPTIONS.values())) == len(_gen.DESCRIPTIONS)


def test_front_matter_is_valid_yaml_for_any_description(monkeypatch: pytest.MonkeyPatch) -> None:
    tricky = 'Quotes " and back\\slash: café'
    monkeypatch.setattr(_gen, "DESCRIPTIONS", {"X.md": tricky})
    out = _gen._front_matter("X.md")  # noqa: SLF001
    assert out == '---\ndescription: "Quotes \\" and back\\\\slash: café"\n---\n\n'
    assert json.loads(out.split("description: ", 1)[1].split("\n", 1)[0]) == tricky
    assert _gen._front_matter("NONE.md") == ""  # noqa: SLF001


def test_check_reports_missing_and_out_of_range_descriptions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    web = tmp_path / "website" / "docs"
    web.mkdir(parents=True)
    monkeypatch.setattr(_gen, "_REPO", tmp_path)
    monkeypatch.setattr(_gen, "_WEB", web)
    (web / "a.md").write_text("# A\n", encoding="utf-8")
    (web / "b.md").write_text('---\ndescription: "short"\n---\n# B\n', encoding="utf-8")
    good = "x" * 140
    (web / "c.md").write_text(f'---\ntitle: C\ndescription: "{good}"\n---\n', encoding="utf-8")
    # a description after the closing delimiter is page body, not front matter
    body = f'---\ntitle: D\n---\n# D\n---\ndescription: "{good}"\n---\n'
    (web / "d.md").write_text(body, encoding="utf-8")
    # a value wrapped onto a second line, or with a YAML-only escape, is reported, not raised
    (web / "e.md").write_text(f'---\ndescription: "{good[:70]}\n  {good[70:]}"\n---\n', "utf-8")
    (web / "f.md").write_text(f'---\ndescription: "\\x41{good}"\n---\n', encoding="utf-8")
    (web / "g.md").write_text(f'---\ndescription: "{good}"\n---\n', encoding="utf-8")
    hint = ' (want one description: "..." line in front matter)'
    assert list(_gen._description_problems()) == [  # noqa: SLF001
        f"MISSING-DESCRIPTION: website/docs/a.md{hint}",
        "DESCRIPTION-LENGTH: website/docs/b.md: 5 chars, want 120-160",
        f"MISSING-DESCRIPTION: website/docs/d.md{hint}",
        f"MISSING-DESCRIPTION: website/docs/e.md{hint}",
        f"MISSING-DESCRIPTION: website/docs/f.md{hint}",
        "DUPLICATE-DESCRIPTION: website/docs/g.md repeats website/docs/c.md",
    ]
