---
description: "A free Google Flow bulk image generator for the command line: put one prompt per line in a text file and download every image, with no browser extension."
---

# Google Flow bulk image generator: from a list of prompts

gflow-cli is a free, open-source Google Flow bulk image generator for the command line: put one
prompt on each line of a text file, run one command, and the images download to a folder. It drives
your own Google account, and you do not need a browser extension.

## Before you start

You need a Google account with access to Flow, Google Chrome and
[uv](https://docs.astral.sh/uv/getting-started/installation/).

```bash
uv tool install gflow-cli
gflow auth login --browser chrome
```

## Generate images from a list

Create `prompts.txt`. Lines that start with `#` are comments.

```text
# product shots
a red ceramic mug on a white table, studio light
a blue ceramic mug on a white table, studio light
```

Run the batch:

```bash
gflow image t2i --prompts-file prompts.txt --out ./images
```

Up to 50 prompts per run. They run one after another, with a short random pause between them. By default a failed
prompt does not stop the others; `--fail-fast` stops at the first failure.

## Options

| Option | What it does |
|---|---|
| `--aspect 16:9` | Sets the shape of every image. The default is `9:16`. |
| `-n 4` | Makes 1 to 4 images for each prompt. |
| `--jitter 10-30` | Waits 10 to 30 seconds between prompts. |
| `--stdin` | Reads the prompts from another program. |

Flow applies its own daily limit to images.

## Different settings for each image

A `gflow run` config gives each prompt its own count, shape and model, up to 50 prompts:

```bash
gflow run --config batch.json
```

The [usage guide](USAGE.md#gflow-run) has the format.

## Let an agent run it

With the [MCP server](GOOGLE_FLOW_MCP.md) added, an assistant can write the prompts and generate the
images. Its image tool takes one prompt per call and is rate limited (a burst of 8, then one call
every 20 seconds), so for a long list ask it to write `prompts.txt`, then run `gflow image t2i --prompts-file prompts.txt` yourself.
The command also works in scripts and scheduled jobs.

## Next steps

- [Google Flow API options](GOOGLE_FLOW_API.md)
- [Comparison with other Google Flow tools](COMPARISON.md)
