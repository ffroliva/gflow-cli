"""Build the cookbook pages from ``cookbook/recipes/*.md``.

    python scripts/site/build_cookbook.py OUT_DIR

Writes ``OUT_DIR/cookbook.html`` (the catalog) and ``OUT_DIR/cookbook/<slug>.html`` (one page per
recipe). The Pages workflow runs it, so the generated pages are never committed. The recipe
format is described in ``cookbook/README.md``. The script uses the standard library only.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

SITE = "https://ffroliva.github.io/gflow-cli/"
COOKBOOK = Path(__file__).resolve().parents[2] / "cookbook"
CONTRIBUTE_URL = "https://github.com/ffroliva/gflow-cli/blob/develop/cookbook/README.md"
REQUIRED = (
    "title", "summary", "intro", "description", "tags", "version", "date", "duration", "card_meta",
    "poster", "video", "video_label", "ingredient_image", "ingredient_size", "ingredient_alt",
    "download", "download_label",
)  # fmt: skip


class RecipeError(ValueError):
    """A recipe file the generator cannot turn into a page."""


@dataclass(frozen=True)
class Recipe:
    slug: str
    meta: dict[str, str]
    facts: tuple[tuple[str, str], ...]
    body: str

    @property
    def tags(self) -> tuple[str, ...]:
        return tuple(t.strip() for t in self.meta["tags"].split(",") if t.strip())

    @property
    def is_new(self) -> bool:
        return self.meta.get("new") == "true"


# ---- parsing -----------------------------------------------------------------------------------


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def parse_recipe(path: Path) -> Recipe:
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    parts = text.split("\n---\n", 1)
    if not text.startswith("---\n") or len(parts) != 2:
        raise RecipeError(f"{path.name}: front matter must open and close with a --- line")
    meta: dict[str, str] = {}
    facts: list[tuple[str, str]] = []
    in_facts = False
    for line in parts[0].removeprefix("---\n").split("\n"):
        if in_facts and line.startswith("  - "):
            label, sep, value = line[4:].partition(":")
            if not sep:
                raise RecipeError(f"{path.name}: a fact needs 'Label: value', got {line!r}")
            facts.append((label.strip(), _unquote(value)))
            continue
        key, sep, value = line.partition(":")
        if not sep or not key.strip():
            raise RecipeError(f"{path.name}: cannot read front matter line {line!r}")
        in_facts = key.strip() == "facts"
        if not in_facts:
            meta[key.strip()] = _unquote(value)
    video_id = meta.get("youtube")
    if video_id is not None and not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        raise RecipeError(f"{path.name}: youtube is the 11-character video id, not a link")
    if video_id and meta.get("video"):
        raise RecipeError(f"{path.name}: set video or youtube, not both")
    # a YouTube recipe has no file of its own to play
    missing = [k for k in REQUIRED if not meta.get(k) and not (k == "video" and video_id)]
    if missing or not facts:
        raise RecipeError(
            f"{path.name}: missing {', '.join(missing + ([] if facts else ['facts']))}"
        )
    if not re.fullmatch(r"\d+x\d+", meta["ingredient_size"]):
        raise RecipeError(f"{path.name}: ingredient_size must look like 1040x580")
    if not meta.get("ingredient_width", "0").isdigit():
        raise RecipeError(f"{path.name}: ingredient_width must be a whole number")
    if any(re.search(r"\s", tag.strip()) for tag in meta["tags"].split(",")):
        raise RecipeError(f"{path.name}: a tag is one word; use a hyphen, not a space")
    if "all" in {tag.strip() for tag in meta["tags"].split(",")}:
        raise RecipeError(f"{path.name}: 'all' is the catalog's reset chip, not a tag")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", path.stem):
        raise RecipeError(
            f"{path.name}: the file name must be lowercase letters, digits and hyphens"
        )
    return Recipe(path.stem, meta, tuple(facts), parts[1])


def load_recipes(directory: Path = COOKBOOK / "recipes") -> list[Recipe]:
    recipes = [parse_recipe(p) for p in sorted(directory.glob("*.md"))]
    # newest first, so a new recipe leads the catalog
    return sorted(recipes, key=lambda r: (r.meta["date"], r.slug), reverse=True)


# ---- body rendering ----------------------------------------------------------------------------


_LINK = re.compile(r"\[([^\]]+)\]\(((?:https?://|/|\./|\.\./|#)[^)\s]*|[\w-][\w./#-]*)\)")


def inline(text: str) -> str:
    """Escape ``text``, then turn `code` and [label](http-or-relative-url) into markup."""
    parts = re.split(r"`([^`]+)`", html.escape(text))
    # odd parts are code spans: they are never linked
    return "".join(
        f"<code>{part}</code>" if i % 2 else _LINK.sub(r'<a href="\2">\1</a>', part)
        for i, part in enumerate(parts)
    )


def code_block(source: str) -> str:
    return (
        f'<div class="codewrap"><div class="code">{html.escape(source, quote=False)}</div>'
        f'<button class="copy" type="button" data-cmd="{html.escape(source)}">Copy</button></div>'
    )


def _blocks(lines: list[str]) -> list[str]:
    out: list[str] = []
    para: list[str] = []
    items: list[str] = []
    fence: list[str] | None = None

    def flush() -> None:
        if para:
            out.append(f"<p>{inline(' '.join(para))}</p>")
            para.clear()
        if items:
            lis = "".join(f"<li>{inline(item)}</li>" for item in items)
            out.append(f'<ul class="points">{lis}</ul>')
            items.clear()

    for line in lines:
        if fence is not None:
            if line.startswith("```"):
                out.append(code_block("\n".join(fence)))
                fence = None
            else:
                fence.append(line)
        elif line.startswith("```"):
            flush()
            fence = []
        elif line.startswith("- "):
            if para:
                flush()
            items.append(line[2:])
        elif items and line.startswith("  ") and line.strip():
            items[-1] += " " + line.strip()
        elif line.strip():
            if items:
                flush()
            para.append(line.strip())
        else:
            flush()
    if fence is not None:
        raise RecipeError("a code fence is never closed")
    flush()
    return out


def render_steps(body: str) -> str:
    sections: list[tuple[str, list[str]]] = []
    fenced = False
    for line in body.split("\n"):
        if line.startswith("```"):
            fenced = not fenced
        if line.startswith("## ") and not fenced:
            sections.append((line[3:].strip(), []))
        elif sections:
            sections[-1][1].append(line)
        elif line.strip():
            raise RecipeError("text before the first '## ' heading")
    return "\n".join(
        f'<section class="s step"><h2>{inline(title)}</h2>{"".join(_blocks(lines))}</section>'
        for title, lines in sections
    )


# ---- pages -------------------------------------------------------------------------------------


def _theme(name: str, root: str) -> str:
    return (COOKBOOK / "theme" / name).read_text(encoding="utf-8").replace("{root}", root)


def page(
    *, root: str, title: str, description: str, path: str, og_title: str, og_type: str,
    preload: str, main: str, extra_head: str = "", script: str = "",
) -> str:  # fmt: skip
    url = SITE + path
    e = html.escape
    cover = (
        f'<link rel="preload" as="image" href="{root}{e(preload)}" fetchpriority="high">'
        if preload
        else ""
    )
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{e(title)}</title>"
        f'<meta name="description" content="{e(description)}">'
        f'<link rel="canonical" href="{url}">'
        f'<meta property="og:type" content="{og_type}"><meta property="og:url" content="{url}">'
        f'<meta property="og:title" content="{e(og_title)}">'
        f'<meta property="og:description" content="{e(description)}">'
        f'<meta property="og:image" content="{SITE}og-image.png">'
        '<meta name="twitter:card" content="summary_large_image">'
        '<meta name="theme-color" content="#FFCB00">'
        f'<link rel="apple-touch-icon" href="{root}assets/apple-touch-icon.png">'
        f'<link rel="preload" href="{root}assets/fonts/archivo-black-400-latin.woff2" as="font" '
        'type="font/woff2" crossorigin>'
        f"{cover}"
        f'<link rel="icon" href="{root}assets/favicon.svg" type="image/svg+xml">'
        f'<link rel="icon" href="{root}assets/favicon-48.png" sizes="48x48" type="image/png">'
        f"<style>{_theme('style.css', root)}</style>{extra_head}</head><body>"
        f"{_theme('header.html', root)}{main}{_theme('footer.html', root)}"
        f"<script>{_theme('copy.js', root)}</script>{script}</body></html>\n"
    )  # fmt: skip


def _chips(recipe: Recipe) -> str:
    chips = ['<span class="chip new">NEW</span>'] if recipe.is_new else []
    chips += [f'<span class="chip">{html.escape(tag)}</span>' for tag in recipe.tags]
    chips.append(f'<span class="chip">gflow {html.escape(recipe.meta["version"])}</span>')
    return "".join(chips)


def _embed(video_id: str) -> str:
    return f"https://www.youtube-nocookie.com/embed/{video_id}"


def _video_json_ld(recipe: Recipe) -> str:
    video_id = recipe.meta.get("youtube")
    source = (
        {"embedUrl": _embed(video_id)} if video_id else {"contentUrl": SITE + recipe.meta["video"]}
    )
    data = {
        "@context": "https://schema.org",
        "@type": "VideoObject",
        "name": recipe.meta["title"],
        "description": recipe.meta["description"],
        "thumbnailUrl": SITE + recipe.meta["poster"],
        **source,
        "uploadDate": recipe.meta["date"],
        "duration": recipe.meta["duration"],
    }
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return f'<script type="application/ld+json">{payload}</script>'


def render_recipe(recipe: Recipe) -> str:
    root, m, e = "../", recipe.meta, html.escape
    width, height = m["ingredient_size"].split("x")
    shown = f' style="max-width:{m["ingredient_width"]}px"' if "ingredient_width" in m else ""
    note = f"<p>{inline(m['note'])}</p>" if m.get("note") else ""
    facts = "".join(f"<dt>{e(label)}</dt><dd>{inline(value)}</dd>" for label, value in recipe.facts)
    if video_id := m.get("youtube"):
        player = (
            f'<div class="frame"><iframe src="{_embed(video_id)}" title="{e(m["video_label"])}" '
            'allow="encrypted-media; picture-in-picture; fullscreen" allowfullscreen>'
            "</iframe></div>"
            f'<a class="btn" href="https://youtu.be/{video_id}">Watch on YouTube</a>'
        )
    else:
        player = (
            '<div class="player on-color">'
            f'<video preload="metadata" controls playsinline poster="{root}{e(m["poster"])}" '
            f'src="{root}{e(m["video"])}" aria-label="{e(m["video_label"])}"></video>'
            '<button class="big-play" type="button" hidden aria-label="Play the clip">'
            '<svg viewBox="0 0 24 24" width="30" height="30" aria-hidden="true">'
            '<path d="M7 4l13 8-13 8z" fill="currentColor"/></svg></button></div>'
        )
    main = (
        '<main class="wrap recipe">'
        '<p class="crumbs"><a href="../cookbook.html">Cookbook</a> › '
        f'{e(m["title"])}</p><h1>{e(m["title"])}</h1><p class="intro">{inline(m["intro"])}</p>'
        f'<div class="chips">{_chips(recipe)}</div>'
        f'<section class="s step"><h2>{"Example" if video_id else "What you get"}</h2>{player}'
        f"{note}</section>"
        '<section class="s step"><h2>Ingredients</h2>'
        f'<div class="frame" style="width:fit-content;max-width:100%"><img class="still" '
        f'src="{root}{e(m["ingredient_image"])}" width="{width}" height="{height}"{shown} '
        f'alt="{e(m["ingredient_alt"])}"></div>'
        f'<a class="btn" href="{root}{e(m["download"])}" download>{e(m["download_label"])}</a>'
        f'<dl class="facts">{facts}</dl></section>'
        f"{render_steps(recipe.body)}"
        '<div class="next"><a class="btn" href="../cookbook.html">← All recipes</a></div></main>'
    )
    return page(
        root=root, title=f"{m['title']} · gflow cookbook", description=m["description"],
        path=f"cookbook/{recipe.slug}.html", og_title=m.get("page_title", m["title"]),
        og_type="article", preload="" if video_id else m["poster"], main=main,
        extra_head=_video_json_ld(recipe),
    )  # fmt: skip


def render_card(recipe: Recipe) -> str:
    m, e = recipe.meta, html.escape
    tags = e(" ".join(recipe.tags))
    return (
        f'<a class="rcard" href="cookbook/{recipe.slug}.html" data-tags="{tags}">'
        f'<img src="{e(m["poster"])}" alt="{e(m["video_label"])}" width="1280" height="720">'
        f'<div class="body"><div class="chips" style="margin:0">{_chips(recipe)}</div>'
        f"<h2>{e(m['title'])}</h2><p>{e(m['summary'])}</p>"
        f'<p class="meta">{e(m["card_meta"])}</p><span class="go-line">Open the recipe →</span>'
        "</div></a>"
    )


def render_catalog(recipes: list[Recipe]) -> str:
    tags = sorted({tag for r in recipes for tag in r.tags})
    chips = ['<button class="chip" type="button" data-tag="all" aria-pressed="true">All</button>']
    chips += [
        f'<button class="chip" type="button" data-tag="{html.escape(t)}" aria-pressed="false">'
        f"{html.escape(t)}</button>"
        for t in tags
    ]
    main = (
        '<main class="wrap recipe catalog"><h1>Cookbook</h1>'
        '<p class="intro">A finished clip next to commands you can copy and run. Copy a recipe '
        "and run it on your own Flow account.</p>"
        f'<div class="chips" role="group" aria-label="Filter recipes">{"".join(chips)}</div>'
        f'<div class="cards">{"".join(render_card(r) for r in recipes)}'
        f'<a class="rcard add" href="{CONTRIBUTE_URL}"><h2>Made something with gflow?</h2>'
        "<p>Recipes are one markdown file each. Open a pull request.</p>"
        '<span class="go-line">Add yours →</span></a></div></main>'
    )
    return page(
        root="./", title="Cookbook · gflow",
        description="Finished Google Flow clips next to the exact gflow commands that made them.",
        path="cookbook.html", og_title="The gflow cookbook", og_type="website",
        preload=recipes[0].meta["poster"], main=main,
        script=f"<script>{_theme('filter.js', './')}</script>",
    )  # fmt: skip


def build(out: Path, recipes: list[Recipe] | None = None) -> list[Path]:
    recipes = load_recipes() if recipes is None else recipes
    if not recipes:
        raise RecipeError("no recipes found")
    (out / "cookbook").mkdir(parents=True, exist_ok=True)
    written = [out / "cookbook.html"]
    written[0].write_text(render_catalog(recipes), encoding="utf-8")
    for recipe in recipes:
        target = out / "cookbook" / f"{recipe.slug}.html"
        target.write_text(render_recipe(recipe), encoding="utf-8")
        written.append(target)
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("out", type=Path, help="directory to write the pages into")
    args = parser.parse_args(argv)
    try:
        written = build(args.out)
    except RecipeError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"wrote {len(written)} pages to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
