---
title: The paper plane clip
page_title: "The paper plane clip: a gflow image-to-video recipe"
summary: One picture becomes a 4-second video, with one command.
intro: One picture becomes a 4-second video, with one command.
description: "A worked gflow-cli recipe: turn one still picture into a 4-second Google Flow video with gflow video i2v. First frame, prompt, command and credit cost."
tags: video, image
version: "0.117"
date: 2026-12-13
duration: PT4S
card_meta: 4 s, 360p, 4 credits
poster: assets/flight-poster.webp
video: assets/flight.mp4
video_label: A yellow folded paper plane flies over layered paper hills
note: "Generation is not deterministic: your clip will differ from this one."
ingredient_image: assets/first-frame.webp
ingredient_size: 1040x580
ingredient_alt: "The first frame: a yellow folded paper plane on cut-paper hills, with a dashed trail"
download: assets/first-frame.png
download_label: Download the first frame
facts:
  - Model: Omni 1.2 Flash
  - Length: 4 seconds, 360p, 16:9
  - Cost: 4 Flow credits, as quoted on 13 December 2026
  - Tool: `uv tool install gflow-cli`
---

## 1. Once per account

Sign in. Then open Flow with that profile, upload any image by hand and accept the one-time "Rights to use this image" dialog. gflow does not accept it for you: it affirms that you hold the rights to what you upload.

```
gflow auth login --browser chrome
gflow auth open
```

## 2. Make the picture

Nano Banana images spend no credits; they count against a daily limit.

```
gflow image t2i "Cut-paper craft scene, layered coloured card stock with visible paper grain, crisp cut edges and soft drop shadows between layers: one bright yellow folded paper airplane flying left to right across a cobalt blue sky, rolling bright green paper hills below, three small white paper clouds, a dashed flight trail made of tiny white paper strips curving behind the plane. Limited palette of blue, yellow, green and white. Studio lighting, straight-on view, simple clean composition with open sky, no text, no people." --aspect 16:9 --count 2
```

To animate your own picture, put its path after `--initial-frame` in step 4.

## 3. The motion prompt

```
Cut-paper stop-motion animation, locked-off camera. The yellow folded paper airplane flies on the spot in the right half of the frame, bobbing and banking gently, while the white paper clouds drift slowly to the left and the layered green paper hills slide slowly left, so the plane feels like it is flying forward. The dashed white paper trail flows along behind the plane. Same layered card look with soft drop shadows, no new objects, no text. Sound: soft paper rustle, a light whoosh and a cheerful marimba.
```

## 4. Cook it

```
gflow video i2v --initial-frame first-frame.png "Cut-paper stop-motion animation, locked-off camera. The yellow folded paper airplane flies on the spot in the right half of the frame, bobbing and banking gently, while the white paper clouds drift slowly to the left and the layered green paper hills slide slowly left, so the plane feels like it is flying forward. The dashed white paper trail flows along behind the plane. Same layered card look with soft drop shadows, no new objects, no text. Sound: soft paper rustle, a light whoosh and a cheerful marimba." --model omni-1.2-flash --duration 4 --resolution 360p --aspect 16:9 --max-credits 4 --out-file flight.mp4
```

`--max-credits 4` makes gflow refuse before submitting if Flow quotes more. Run it in the folder that holds the downloaded `first-frame.png`, or give its full path.
