---
title: Your first AI video, step by step
summary: Start from nothing: create an avatar and a desk studio, make the avatar talk, and add free music.
intro: A talking presenter from the terminal, starting with nothing set up. gflow creates the avatar, the desk studio and the video, [musectl](https://github.com/ffroliva/musectl) can give it another voice, and gflow adds the music.
description: Make a first AI video from nothing with gflow-cli: create an avatar and a desk studio in Google Flow, make it talk, voice it with musectl and add music.
tags: video, voice
version: "0.121"
new: true
date: 2026-12-20
duration: PT1M16S
card_meta: 7 steps, a 6 s take, about 6 credits
poster: assets/first-video-poster.webp
youtube: EbPpdjdAI7w
video_label: The kitten presenter from the gflow 0.120 announcement
note: The kitten from the 0.120 announcement. That video has more scenes and editing than these steps make.
ingredient_image: assets/first-video-avatar.webp
ingredient_size: 720x720
ingredient_width: 320
ingredient_alt: The presenter from the video, an orange tabby cat with a red knitted scarf on a plain background
download: assets/first-video-avatar.webp
download_label: Download the cat from the video
facts:
  - Models: Nano Banana for the pictures, Omni 1.2 Flash for image to video
  - Settings: 6 s, 360p upscaled to 720p, 9:16
  - Cost: 6 Flow credits, as quoted on 20 December 2026
  - Tool: `uv tool install "gflow-cli[chain]"`
---

## Accounts you need

- A Google account with [Google Flow](https://labs.google/fx/tools/flow) access.
  [Create an account](https://accounts.google.com/signup) if you have none, open Flow once and accept its
  terms. Flow is offered [in these countries](https://support.google.com/flow/answer/16353544). Step 4
  spends Flow credits, and its command stops before submitting if Flow quotes more than 8.
- For the voice in step 5 only: a [Muse](https://muse.ai) account.

## Install the tools

These steps were run on Windows. The macOS and Linux commands are untested.

On Windows, in PowerShell:

```powershell
winget install --id Git.Git -e
winget install --id astral-sh.uv -e
winget install --id Gyan.FFmpeg -e
winget install --id Google.Chrome -e
```

Then open Git Bash, which comes with Git, and run everything below in it.

On macOS, in Terminal, with [Homebrew](https://brew.sh):

```bash
brew install git uv ffmpeg
brew install --cask google-chrome
```

On Debian or Ubuntu, with [Google Chrome](https://www.google.com/chrome/) installed from its download page:

```bash
sudo apt install git ffmpeg curl
curl -LsSf https://astral.sh/uv/install.sh | sh
. "$HOME/.local/bin/env"   # makes uv available here; if the installer prints another path, use that one
```

## Install gflow and sign in

```bash
uv tool install "gflow-cli[chain]"
uv tool update-shell   # puts the installed commands on your PATH
```

Close the terminal and open it again. Then:

```bash
uv tool run --from gflow-cli playwright install chromium   # about 150 MB
gflow auth login --browser chrome   # a window opens: sign in with your Google account
mkdir first-video
cd first-video
```

Run everything that follows in the `first-video` folder, and steps 1 to 3 in the same terminal.

## 1. Create your avatar

No Flow credits; Flow's daily image limit applies. A project holds your pictures. First draw the avatar:

```bash
PROJECT=$(gflow project create --name "My first video" --json | uv run --no-project python -c "import json,sys; print(json.load(sys.stdin)['project_id'])")
gflow image t2i "Photorealistic adult orange tabby cat with amber eyes and a chunky red knitted scarf, front view, looking into the camera, evenly lit, plain light grey background, no text" --aspect 1:1 --project "$PROJECT" --out-file avatar.jpg
```

To use the cat from the video above instead of your own, replace `avatar.jpg` with it:

```bash
ffmpeg -y -i https://ffroliva.github.io/gflow-cli/assets/first-video-avatar.webp avatar.jpg
```

Flow asks once whether you have the rights to the images you upload. Run this, open the project
"My first video", upload `avatar.jpg`, accept the dialog and close the window:

```bash
gflow auth open
```

Then turn the picture into a character, which keeps the avatar's face the same from picture to picture:

```bash
ENTITY=$(gflow character create --project "$PROJECT" --name Pip --image avatar.jpg --personality "A bright, cheerful cat who presents videos." --json | uv run --no-project python -c "import json,sys; print(json.load(sys.stdin)['character']['entity_id'])")
```

## 2. Build the desk studio

The studio is drawn empty and close up, so that the avatar fills the frame in the next step. No Flow
credits.

```bash
gflow image t2i "Close shot across a wooden podcast desk in a cosy studio, camera at seated eye level: a microphone low at the left edge, a warm lamp at the right, softly blurred bookshelves behind, shallow depth of field, no chair, no people, no animals, no text" --aspect 9:16 --project "$PROJECT" --out-file studio.jpg
```

## 3. Seat the avatar at the desk

No Flow credits.

```bash
gflow image i2i "Head-and-shoulders close-up of Pip at this podcast desk, the face fills the middle of the frame and looks into the camera; the microphone at the lower left and the warm lamp at the right stay visible behind; vertical portrait, no text" --ref studio.jpg --reference-entity "$ENTITY" --reference-entity-name Pip --aspect 9:16 --project "$PROJECT" --out-file presenter.jpg
```

Open `presenter.jpg` before going on. The avatar's face should be large and clear.

## 4. Make it talk

A 6-second draft at 360p; Flow quoted 6 credits for it. A Chrome window opens while it runs. Run it again
until the take is the one you want.

```bash
gflow video i2v --initial-frame presenter.jpg "The cat talks straight to the camera in a bright, animated voice. It says exactly: 'Hi there! This is my first video.' No music. The camera slowly pushes in." --model omni-1.2-flash --duration 6 --resolution 360p --aspect 9:16 --max-credits 8 --out-file talk.mp4 --json
```

Keep the `media_id` from the output: step 6 needs it.

## 5. Give it a `musectl` voice (optional)

`musectl` makes a sample line in the voice you want, and
[Seed-VC](https://github.com/Plachtaa/seed-vc), an open-source voice converter (GPL-3.0), re-voices the
take with it. The timing is kept, so the lips stay in sync. Seed-VC runs on your computer. It needs about
6 GB of disk for its libraries and models, and it is slow without a graphics card.

Set it up once:

```bash
uv tool install musectl
uvx --from playwright==1.65.3 playwright install chromium   # the browser musectl uses
musectl auth login   # a window opens: sign in to Muse
git clone https://github.com/Plachtaa/seed-vc
cd seed-vc
uv venv --python 3.10 --seed .venv   # downloads Python 3.10 if you do not have it
source .venv/Scripts/activate    # Git Bash; macOS or Linux: source .venv/bin/activate
pip install -r requirements.txt  # Mac with Apple Silicon: requirements-mac.txt
# Half precision needs a usable NVIDIA card. Without one, this switches Seed-VC to full precision.
python -c "import torch; raise SystemExit(not torch.cuda.is_available())" || sed -i.bak 's/^dtype = torch.float16/dtype = torch.float32/' inference_v2.py
cd ..
```

Then, for each take:

```bash
cd seed-vc
source .venv/Scripts/activate    # macOS or Linux: source .venv/bin/activate
cp ../talk.mp4 .
musectl voice tts "A ten second sample line in the voice you want." --voice "Scandalized Toast" --out-file sample.mp3
ffmpeg -y -i talk.mp4 -vn -ac 1 -ar 44100 talk.wav
python inference_v2.py --source talk.wav --target sample.mp3 --output converted --diffusion-steps 10 --convert-style false
cd ..
```

`musectl voice list` shows the other voices.

## 6. Upscale the take you like

360p to 720p spends no credits. The file is written to `out/videos/<date>/`.

```bash
gflow video upscale <media_id from step 4> --scale 720p --out out
```

The upscaled file carries the original voice. If you did step 5, put the new voice on it, and use
`talk-voiced.mp4` in step 7:

```bash
ffmpeg -y -i out/videos/<date>/<file>.mp4 -i seed-vc/converted/<file>.wav -map 0:v -map 1:a -c:v copy talk-voiced.mp4
```

## 7. Add music

`gflow audio generate` can fetch a free track from [Openverse](https://openverse.org). The first command
writes `sounds.toml`, which describes the track:

```bash
cat > sounds.toml <<'EOF'
out = "sfx"

[[sounds]]
id = "music"
prompt = "upbeat electronic"
seconds = 10.0
source = "openverse"
EOF
gflow audio generate sounds.toml
gflow video assemble talk-voiced.mp4 --music sfx/music.mp3 --out-file first-video.mp4
```

Without step 5, assemble the upscaled file from `out/videos/<date>/` instead.

`sfx/manifest.json` records the licence and the credit line of the track. Include the credit where you
publish the video, and label the video as AI-generated where the platform asks for it.

## Where to go next

- [gflow-cli on GitHub](https://github.com/ffroliva/gflow-cli): the source, the issues and the releases.
- [musectl on GitHub](https://github.com/ffroliva/musectl): Muse voices, music and video from the terminal.
- [Avatar video recipe](../docs/AVATAR_VIDEO_RECIPE/): a consistent character, three angles and lip-sync checks.
