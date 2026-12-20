---
title: Your first AI video in five steps
summary: Draw a talking presenter, give it a voice, upscale the take and add free music.
intro: "A talking presenter from the terminal: `gflow` draws and animates it, [musectl](https://github.com/ffroliva/musectl) can give it another voice, and `gflow` adds the music."
description: "Make a first talking-presenter video with gflow: draw the presenter, make it talk, upscale the take and add free music, with the exact commands."
tags: video, voice
version: "0.120"
new: true
date: 2026-12-20
duration: PT1M16S
card_meta: 5 steps, a 6 s take, about 6 credits
poster: assets/first-video-poster.webp
youtube: EbPpdjdAI7w
video_label: The kitten presenter from the gflow 0.120 announcement
note: The kitten from the 0.120 announcement. That video has more scenes and editing than these five steps make.
ingredient_image: assets/first-video-kitten.webp
ingredient_size: 720x1280
ingredient_width: 240
ingredient_alt: "The presenter: an orange tabby kitten with a red knitted scarf at a podcast desk"
download: assets/first-video-kitten.webp
download_label: Download the kitten
facts:
  - Model: Omni 1.2 Flash, image to video
  - Length: 6 seconds, drafted at 360p and upscaled to 720p, 9:16
  - Cost: 6 Flow credits, as quoted on 20 December 2026
  - Tool: `uv tool install "gflow-cli[chain]"`
---

## Prerequisite

- A Google account with [Google Flow](https://labs.google/fx/tools/flow) access. Step 2 spends Flow
  credits; the command below stops before submitting if Flow quotes more than 8.
- [uv](https://docs.astral.sh/uv/getting-started/installation/), which installs the tools and Python.
- Step 3 only: a [Muse](https://muse.ai) account, `git`, `ffmpeg` and Python 3.10.

## Set up once

```bash
uv tool install "gflow-cli[chain]"
uv tool run --from gflow-cli playwright install chromium   # about 150 MB
gflow auth login --browser chrome
gflow auth open   # upload any image once and accept Flow's "Rights to use this image" dialog
```

## 1. Draw your presenter

No Flow credits; Flow's daily image limit applies.

```bash
gflow image t2i "Photorealistic orange tabby kitten with a red knitted scarf at a podcast desk, cosy studio, looking into the camera, vertical portrait, no text" --aspect 9:16 --out-file presenter.jpg
```

## 2. Make it talk

A 6-second draft at 360p; Flow quoted 6 credits for it. A Chrome window opens while it runs. Run it again
until the take is the one you want.

```bash
gflow video i2v --initial-frame presenter.jpg "The kitten talks straight to the camera in a bright, animated voice. It says exactly: 'Hi there! This is my first video.' No music. The camera slowly pushes in." --model omni-1.2-flash --duration 6 --resolution 360p --aspect 9:16 --max-credits 8 --out-file talk.mp4 --json
```

Keep the `media_id` from the output: step 4 needs it.

## 3. Give it a `musectl` voice (optional)

`musectl` makes a sample line in the voice you want, and
[Seed-VC](https://github.com/Plachtaa/seed-vc), an open-source voice converter (GPL-3.0), re-voices the
take with it. The timing is kept, so the lips stay in sync. Seed-VC runs on your computer, downloads its
models on the first run and is slow without a graphics card.

Once:

```bash
uv tool install musectl
uvx --from playwright==1.65.3 playwright install chromium   # the browser musectl uses
musectl auth login
git clone https://github.com/Plachtaa/seed-vc
cd seed-vc
python -m venv .venv
source .venv/Scripts/activate    # Git Bash; macOS or Linux: source .venv/bin/activate
pip install -r requirements.txt  # Mac with Apple Silicon: requirements-mac.txt
# No NVIDIA card? Half precision fails on a CPU, so switch Seed-VC to full precision:
sed -i.bak 's/^dtype = torch.float16/dtype = torch.float32/' inference_v2.py
```

For each take, inside `seed-vc`, with `talk.mp4` copied there:

```bash
musectl voice tts "A ten second sample line in the voice you want." --voice "Scandalized Toast" --out-file sample.mp3
ffmpeg -y -i talk.mp4 -vn -ac 1 -ar 44100 talk.wav
python inference_v2.py --source talk.wav --target sample.mp3 --output converted --diffusion-steps 10 --convert-style false
cd ..                             # back to the folder that holds talk.mp4
```

## 4. Upscale the take you like

360p to 720p spends no credits. The file is written to `out/videos/<date>/`.

```bash
gflow video upscale <media_id from step 2> --scale 720p --out out
```

The upscaled file carries the original voice. If you did step 3, put the new voice on it, and use
`talk-voiced.mp4` in step 5:

```bash
ffmpeg -y -i out/videos/<date>/<file>.mp4 -i seed-vc/converted/<file>.wav -map 0:v -map 1:a -c:v copy talk-voiced.mp4
```

## 5. Add music

`gflow audio generate` can fetch a free track from [Openverse](https://openverse.org). Save this as
`sounds.toml`:

```toml
out = "sfx"

[[sounds]]
id = "music"
prompt = "upbeat electronic"
seconds = 10.0
source = "openverse"
```

```bash
gflow audio generate sounds.toml
gflow video assemble talk-voiced.mp4 --music sfx/music.mp3 --out-file first-video.mp4
```

Without step 3, assemble the upscaled file from `out/videos/<date>/` instead.

`sfx/manifest.json` records the licence and the credit line of the track. Include the credit where you
publish the video, and label the video as AI-generated where the platform asks for it.

## Where to go next

- [gflow-cli on GitHub](https://github.com/ffroliva/gflow-cli): the source, the issues and the releases.
- [musectl on GitHub](https://github.com/ffroliva/musectl): Muse voices, music and video from the terminal.
- [Avatar video recipe](../docs/AVATAR_VIDEO_RECIPE/): a consistent character, three angles and lip-sync checks.
