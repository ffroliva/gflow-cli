---
description: "A recipe for film character and prop sheets with gflow-cli: generate the first image with image t2i, then carry its look into the next ones with image i2i."
---

# Make images for a film template with gflow

A film template supplies the brief, image sizes and filenames. Use `gflow image t2i` for the first character or prop sheet and `gflow image i2i` to carry its look into the next one. Each call uses the signed-in Google account's image quota. Image generation spends no Veo video credits.

[Lemo-Opuscar's image-generation guide](https://github.com/lemomo-ai/lemo-opuscar/blob/439b98af08b04400f8fd8a8dd19cd773c0c96532/core/README.md#image-generation) marks styles that need generated images with ✦. Its [Comic History style](https://github.com/lemomo-ai/lemo-opuscar/blob/439b98af08b04400f8fd8a8dd19cd773c0c96532/styles/comic-history/STYLE.md) asks for separate puppet parts on chroma green. The [demo extractor](https://github.com/lemomo-ai/lemo-opuscar/blob/439b98af08b04400f8fd8a8dd19cd773c0c96532/styles/comic-history/demo/tools/extract.py) reads three sheets by name from the film's `src/` folder.

## Check the account

```sh
gflow auth status
gflow doctor
```

Use the signed-in profile that owns the Flow project. If you have several profiles, set `GFLOW_CLI_PROFILE` for this session. Read any findings from `doctor` that concern your setup.

## Generate the sheets

Run the example in Bash (Git Bash on Windows) from a fresh film directory, in one shell session: the conversion step below reads the variables the first block sets. Set `PROJECT` to the ID from your Flow project URL. The commands use `jq` to read gflow's JSON and Python with Pillow to deliver PNGs. Adapt the character descriptions to your film.

```bash
mkdir -p gen src

first=$(gflow image t2i \
  'Cut-paper puppet parts sheet for a friendly 19th-century mapmaker in a blue coat. On a flat solid bright green background, lay out the separate head expressions, hat, torso, arms, hands, legs and map with wide green gaps. Cream edges, no text.' \
  --project "$PROJECT" --aspect 16:9 --out-file gen/sheet-fr.png --json |
  jq -er '.images[0].local_path')

variant() {
  gflow image i2i "$2" --ref "$first" --project "$PROJECT" --aspect 16:9 \
    --out-file "gen/$1.png" --json | jq -er '.images[0].local_path'
}
second=$(variant sheet-pr 'Keep the cut-paper treatment, green background, wide spacing and separate parts of the reference. Change the outfit to a rust-colored coat and the prop to a notebook.')
third=$(variant sheet-al 'Keep the cut-paper treatment, bright green background and wide spacing. Make a new character in a teal jacket and a straw hat carrying an apple basket. Separate head, torso, arms and legs.')
```

Flow can return JPEG for a requested `.png` name. For example, the first call can write `gen/sheet-fr.jpg`. The `local_path` in the response gives the file to pass to `--ref`. If your template accepts that format, use it directly. Comic History expects PNGs, so convert the three files before running its extractor. Any Python with Pillow works; if `python` has none, run the script with `uv run --with pillow python` instead.

```bash
python - "$first" "$second" "$third" <<'PYTHON'
import sys
from pathlib import Path

from PIL import Image

for source in map(Path, sys.argv[1:]):
    with Image.open(source) as image:
        image.save(Path("src") / (source.stem + ".png"), format="PNG")
PYTHON
```

In a working copy of the Comic History demo, place those three PNGs in the `src/` directory beside `tools/`. With NumPy, SciPy and Pillow installed, run the extractor from that film directory.

```sh
python tools/extract.py
```

It writes the cutouts and `parts/index.json`. Check the extracted parts against your brief before animating. If another style specifies exact pixel dimensions, check the saved image size as well as the requested aspect ratio.
