# Cookbook recipes

A recipe is one markdown file in `cookbook/recipes/`. `scripts/site/build_cookbook.py` turns the
folder into the catalog page (`cookbook.html`) and one page per recipe (`cookbook/<name>.html`)
when the site is published. The generated pages are not committed.

```
python scripts/site/build_cookbook.py OUT_DIR
```

## Format

A file starts with a front matter block between two `---` lines, then the steps.

| Key | Meaning |
|---|---|
| `title`, `summary`, `intro` | Page title, one line on the catalog card, line under the title |
| `description` | Search and social description |
| `page_title` | Optional. Social title when it differs from `title` |
| `tags` | Comma-separated, each tag one word (`image-to-video`). The catalog filter is built from them |
| `version` | The gflow version the recipe was made with |
| `new` | Optional. `true` shows a NEW chip |
| `date`, `duration` | `YYYY-MM-DD`, and the clip length as an ISO 8601 duration (`PT42S`) |
| `card_meta` | Short line under the card summary (length, resolution, cost) |
| `poster`, `video`, `video_label` | Site-root paths and the accessible description of the clip |
| `youtube` | Optional, in place of `video`: the YouTube video id (not the link). The page shows that player and a "Watch on YouTube" link |
| `note` | Optional line under the clip |
| `ingredient_image`, `ingredient_size`, `ingredient_alt` | The still shown under Ingredients, its `WIDTHxHEIGHT`, its description. `ingredient_width` optionally limits its displayed width in pixels |
| `download`, `download_label` | The file offered for download and the button text |
| `facts` | A list of `  - Label: value` lines (model, length, cost, tool) |

The body is a series of `## ` sections, one card each. A section holds paragraphs, `- ` bullet lists
and fenced code blocks, which get a Copy button. Inline, `` `code` `` and `[text](url)` work.
Write a cost with the date Flow quoted it. Links go to `https://` addresses or to site pages.

Also add the recipe's page, `cookbook/<file name>.html`, to `sitemap.xml`; a test fails without it.

## Media

Images that are small enough live in `website/landing/` and are served from `assets/`. Video is not
kept in git: upload the clip to a release as an asset, then add a download line and its sha256 to the
`Assemble site` step of `.github/workflows/pages.yml`, as for `assets/flight.mp4` and
`assets/zib.mp4`. The build fails if the checksum does not match.
