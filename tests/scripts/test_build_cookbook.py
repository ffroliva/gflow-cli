"""The cookbook generator turns recipe markdown into the catalog and one page per recipe."""

import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

# scripts/ is not an importable package; load by path (as test_active_plan.py does).
_MOD_PATH = Path(__file__).resolve().parents[2] / "scripts" / "site" / "build_cookbook.py"
_spec = importlib.util.spec_from_file_location("build_cookbook", _MOD_PATH)
assert _spec is not None and _spec.loader is not None
bc = importlib.util.module_from_spec(_spec)
sys.modules["build_cookbook"] = bc
_spec.loader.exec_module(bc)

FRONT = """---
title: A recipe
summary: Does a thing.
intro: Does the thing.
description: A recipe for the thing.
tags: video, image
version: "0.1"
date: 2026-01-02
duration: PT4S
card_meta: 4 s, 4 credits
poster: assets/p.webp
video: assets/v.mp4
video_label: A clip
ingredient_image: assets/i.webp
ingredient_size: 100x50
ingredient_alt: The still
download: assets/i.png
download_label: Download
facts:
  - Model: Omni
  - Tool: `uv tool install gflow-cli`
---
"""


def _write(
    directory: Path, name: str, front: str = FRONT, body: str = "## 1. Go\n\nRun it.\n"
) -> Path:
    path = directory / f"{name}.md"
    path.write_text(front + body, encoding="utf-8", newline="\n")
    return path


def test_a_recipe_file_is_read_into_its_fields(tmp_path: Path) -> None:
    recipe = bc.parse_recipe(_write(tmp_path, "a-recipe"))
    assert recipe.slug == "a-recipe"
    assert recipe.tags == ("video", "image")
    assert recipe.meta["version"] == "0.1"
    assert recipe.facts == (("Model", "Omni"), ("Tool", "`uv tool install gflow-cli`"))
    assert not recipe.is_new


def test_crlf_files_parse_like_lf_files(tmp_path: Path) -> None:
    path = _write(tmp_path, "crlf")
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    assert bc.parse_recipe(path).meta["title"] == "A recipe"


@pytest.mark.parametrize(
    ("front", "message"),
    [
        (FRONT.replace("title: A recipe\n", ""), "missing title"),
        (
            FRONT.replace("facts:\n  - Model: Omni\n  - Tool: `uv tool install gflow-cli`\n", ""),
            "facts",
        ),
        (FRONT.replace("  - Model: Omni", "  - Model"), "needs 'Label: value'"),
        (FRONT.replace("title: A recipe", "no colon here"), "cannot read front matter line"),
        ("title: x\n", "front matter must open and close"),
        (FRONT.replace("ingredient_size: 100x50", "ingredient_size: 100"), "ingredient_size must"),
        (
            FRONT.replace("duration: PT4S", "ingredient_width: wide\nduration: PT4S"),
            "ingredient_width",
        ),
        (FRONT.replace("tags: video, image", "tags: image to video"), "a tag is one word"),
        (FRONT.replace("tags: video, image", "tags: video, all"), "reset chip"),
    ],
)
def test_a_malformed_recipe_is_refused_with_its_file_name(
    tmp_path: Path, front: str, message: str
) -> None:
    path = tmp_path / "bad.md"
    path.write_text(front, encoding="utf-8")
    with pytest.raises(bc.RecipeError, match=f"bad.md: .*{message}|bad.md: {message}"):
        bc.parse_recipe(path)


def test_a_file_name_that_is_not_a_url_safe_slug_is_refused(tmp_path: Path) -> None:
    with pytest.raises(bc.RecipeError, match="file name must be"):
        bc.parse_recipe(_write(tmp_path, "Say Hi"))


def test_inline_markup_is_escaped_before_code_and_links_are_made() -> None:
    out = bc.inline('Use `<b>` and [the guide](paper-plane.html) & "more"')
    assert "<code>&lt;b&gt;</code>" in out
    assert '<a href="paper-plane.html">the guide</a>' in out
    assert "&amp;" in out
    assert "<b>" not in out


def test_a_link_is_http_or_relative_and_never_made_inside_code() -> None:
    assert "<a" not in bc.inline("[x](javascript:alert(1))")
    assert '<a href="https://x.com/a?b=1&amp;c=2">x</a>' in bc.inline(
        "[x](https://x.com/a?b=1&c=2)"
    )
    assert "<a" not in bc.inline("Show `[a](b)` literally")


def test_a_double_hash_line_inside_a_code_block_is_not_a_heading() -> None:
    html = bc.render_steps("## 1. Go\n\n```\n## not a heading\necho hi\n```\n")
    assert html.count("<h2>") == 1
    assert "## not a heading" in html


def test_paths_from_the_front_matter_cannot_break_out_of_their_attribute(tmp_path: Path) -> None:
    bad = FRONT.replace("poster: assets/p.webp", 'poster: x" onerror="alert(1)')
    recipe = bc.parse_recipe(_write(tmp_path, "evil", bad))
    for page in (bc.render_recipe(recipe), bc.render_catalog([recipe])):
        assert 'onerror="alert' not in page
        assert "&quot; onerror=" in page


def test_steps_render_paragraphs_lists_and_copyable_code() -> None:
    body = '## 1. Go\n\nFirst line\nsecond line.\n\n```\necho "<hi>"\n```\n\n- one\n- two `x`\n'
    html = bc.render_steps(body)
    assert "<h2>1. Go</h2>" in html
    assert "<p>First line second line.</p>" in html
    assert '<div class="code">echo "&lt;hi&gt;"</div>' in html
    assert 'data-cmd="echo &quot;&lt;hi&gt;&quot;"' in html
    assert '<ul class="points"><li>one</li><li>two <code>x</code></li></ul>' in html


def test_a_code_fence_that_never_closes_is_refused() -> None:
    with pytest.raises(bc.RecipeError, match="never closed"):
        bc.render_steps("## 1.\n\n```\nunfinished\n")


def test_text_before_the_first_heading_is_refused() -> None:
    with pytest.raises(bc.RecipeError, match="before the first"):
        bc.render_steps("stray text\n\n## 1. Go\n")


def test_the_site_builds_a_catalog_and_a_page_per_recipe(tmp_path: Path) -> None:
    recipes = tmp_path / "recipes"
    recipes.mkdir()
    _write(recipes, "older")
    _write(
        recipes,
        "newer",
        FRONT.replace("2026-01-02", "2026-02-03").replace(
            "title: A recipe", "title: Newer</title>"
        ),
    )
    written = bc.build(tmp_path / "site", bc.load_recipes(recipes))
    assert [p.name for p in written] == ["cookbook.html", "newer.html", "older.html"]
    catalog = (tmp_path / "site" / "cookbook.html").read_text(encoding="utf-8")
    assert catalog.index("cookbook/newer.html") < catalog.index("cookbook/older.html")
    assert 'data-tag="image"' in catalog and 'data-tag="video"' in catalog
    page = (tmp_path / "site" / "cookbook" / "older.html").read_text(encoding="utf-8")
    assert 'src="../assets/v.mp4"' in page
    assert 'href="https://ffroliva.github.io/gflow-cli/cookbook/older.html"' in page
    assert "{root}" not in page and "{root}" not in catalog


def test_the_video_description_is_valid_json_even_when_a_title_closes_a_tag(tmp_path: Path) -> None:
    recipes = tmp_path / "recipes"
    recipes.mkdir()
    _write(recipes, "tricky", FRONT.replace("title: A recipe", "title: Evil</script>"))
    bc.build(tmp_path / "site", bc.load_recipes(recipes))
    page = (tmp_path / "site" / "cookbook" / "tricky.html").read_text(encoding="utf-8")
    payload = re.search(r'<script type="application/ld\+json">(.*?)</script>', page, re.S)
    assert payload is not None
    assert json.loads(payload.group(1))["name"] == "Evil</script>"
    assert "<h1>Evil&lt;/script&gt;</h1>" in page


def test_a_new_recipe_gets_a_new_chip_and_an_old_one_does_not(tmp_path: Path) -> None:
    recipes = tmp_path / "recipes"
    recipes.mkdir()
    _write(recipes, "fresh", FRONT.replace("tags:", "new: true\ntags:"))
    _write(recipes, "stale")
    bc.build(tmp_path / "site", bc.load_recipes(recipes))
    assert "chip new" in (tmp_path / "site" / "cookbook" / "fresh.html").read_text(encoding="utf-8")
    assert "chip new" not in (tmp_path / "site" / "cookbook" / "stale.html").read_text(
        encoding="utf-8"
    )


def test_a_youtube_recipe_plays_from_youtube(tmp_path: Path) -> None:
    recipes = tmp_path / "recipes"
    recipes.mkdir()
    _write(recipes, "tube", FRONT.replace("video: assets/v.mp4", "youtube: EbPpdjdAI7w"))
    bc.build(tmp_path / "site", bc.load_recipes(recipes))
    page = (tmp_path / "site" / "cookbook" / "tube.html").read_text(encoding="utf-8")
    embed = "https://www.youtube-nocookie.com/embed/EbPpdjdAI7w"
    assert f'<iframe src="{embed}"' in page
    assert 'href="https://youtu.be/EbPpdjdAI7w"' in page
    assert "<video" not in page
    assert 'rel="preload" as="image"' not in page  # nothing shows the poster here
    found = re.search(r'<script type="application/ld\+json">(.*?)</script>', page)
    assert found is not None
    data = json.loads(found.group(1))
    assert data["embedUrl"] == embed
    assert "contentUrl" not in data


def test_a_youtube_link_in_place_of_the_id_is_refused(tmp_path: Path) -> None:
    front = FRONT.replace("video: assets/v.mp4", "youtube: https://youtu.be/EbPpdjdAI7w")
    with pytest.raises(bc.RecipeError, match="video id"):
        bc.parse_recipe(_write(tmp_path, "tube", front))


def test_a_recipe_with_a_clip_and_a_youtube_id_is_refused(tmp_path: Path) -> None:
    front = FRONT.replace("video: assets/v.mp4", "video: assets/v.mp4\nyoutube: EbPpdjdAI7w")
    with pytest.raises(bc.RecipeError, match="video or youtube"):
        bc.parse_recipe(_write(tmp_path, "tube", front))


def test_a_wrapped_list_item_stays_one_item() -> None:
    steps = bc.render_steps("## One\n\n- first line\n  second line\n- next\n\nafter")
    assert "<li>first line second line</li><li>next</li>" in steps
    assert "<p>after</p>" in steps


def test_no_recipes_at_all_is_refused(tmp_path: Path) -> None:
    with pytest.raises(bc.RecipeError, match="no recipes"):
        bc.build(tmp_path / "site", [])


def test_the_shipped_recipes_build(tmp_path: Path) -> None:
    written = bc.build(tmp_path)
    names = {p.name for p in written}
    assert {"cookbook.html", "zib.html", "paper-plane.html"} <= names


def test_the_command_line_reports_success_and_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert bc.main([str(tmp_path / "ok")]) == 0
    assert re.search(r"wrote \d+ pages", capsys.readouterr().out)
    monkeypatch.setattr(bc, "load_recipes", lambda: [])
    assert bc.main([str(tmp_path / "bad")]) == 1
    assert "no recipes" in capsys.readouterr().err
