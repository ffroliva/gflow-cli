---
title: Zib, the alien presenter
page_title: "Zib, the alien presenter: a gflow character recipe"
summary: Draw a character once, give it a voice, and have it present your project in six talking clips.
intro: "One character, one voice, six talking clips: the presenter of the gflow 0.118 announcement."
description: "Draw an original character, give it a voice and make it present in six talking clips, with the exact gflow commands: image, character, reference-to-video."
tags: video, character
version: "0.118"
new: true
date: 2026-12-15
duration: PT42S
card_meta: 6 clips, 6 to 11 s, 360p, about 47 credits
poster: assets/zib-poster.webp
video: assets/zib.mp4
video_label: Zib, a green alien, presents what is new in gflow 0.118
note: "Generation is not deterministic: your clips will differ from these."
ingredient_image: assets/zib-alien.webp
ingredient_size: 640x640
ingredient_width: 320
ingredient_alt: "Zib: a small green alien with two big black eyes, two antennae and a blue jacket with a yellow collar"
download: assets/zib-alien.webp
download_label: Download Zib
facts:
  - Model: Omni 1.2 Flash, reference to video
  - Length: 6 clips, 6 to 11 seconds each, 360p, 16:9
  - Cost: about 47 Flow credits for all six, as quoted on 14 December 2026
  - Tool: `uv tool install "gflow-cli[chain]"`
---

## 1. Once per account

Sign in, as in the [paper plane recipe](paper-plane.html). Then make a Flow project to keep everything in, and note its id.

```
gflow auth login --browser chrome
gflow project create
```

## 2. Draw the alien

Nano Banana images spend no credits; they count against a daily limit. The character is original, so no film or game is behind it. The pictures land in the `zib` folder as `<name>_1.png`. Pick the look you like and keep that file.

```
gflow image t2i "An original alien mascot, a friendly small presenter, not from any film or game. Head and shoulders, front-on, looking straight into the lens, a clearly readable mouth, slightly open smile. Plain pale blue background. No text, no logo, no border. Flat 2D sticker illustration with thick black outlines and solid colours: bright green skin, two large black eyes, two short antennae, a blue jacket with a yellow collar." --model nano2 --aspect 1:1 --count 1 --project PROJECT_ID --out zib
```

## 3. Make it a character

A character keeps one face and one voice across every clip. The voice is one of Flow's presets: `gflow character voices` lists them. Creating a character from a picture generates nothing, so it costs no video credits.

```
gflow character create --project PROJECT_ID --name Zib --image zib/PICKED.png --voice Pulcherrima --personality "A small friendly alien who presents a developer tool: bright, curious, plain-spoken, looks straight into the lens."
```

## 4. Write one prompt per line of speech

Each clip is one prompt: the style, the setting, the camera, the character and exactly what it says. Write numbers the way they are spoken ("zero point one eighteen"), or the voice reads them its own way. This is the prompt for the first clip, saved as `take1.txt`.

```
Flat 2D sticker-style cartoon animation with thick black outlines and solid colours, exactly matching the character design. Full-frame 16:9 image filling the entire frame edge to edge, no bars, no border.
Setting: a plain flat pale blue background, nothing else in the frame.
Camera: static medium shot, front on, eye level, the character centred with head and shoulders in frame.
Zib, a small friendly green alien with a large head, two big black glossy eyes, two short antennae with round tips, a blue jacket with a yellow collar. Zib looks into the camera, smiles and lifts one hand in a small wave.
Zib says to the camera, bright and curious: "G flow zero point one eighteen is out. I was made with it, and I'll show you what it brings." Then Zib smiles and holds the gaze in silence.
Audio: only Zib's voice. No music and no sound effects.
Avoid: letterbox bars, border, vignette, on-screen text, captions, subtitles, logos, extra characters, background music.
```

## 5. Cook each clip

One `r2v` call per prompt, with the character as the reference. Low resolution keeps it cheap: about one credit per second at 360p. `--max-credits` makes gflow refuse before submitting if Flow quotes more. Find `ENTITY_ID` with `gflow character list --project PROJECT_ID`.

```
gflow video r2v "$(cat take1.txt)" --project PROJECT_ID --reference-entity ENTITY_ID --reference-entity-name Zib --model omni-1.2-flash --duration 8 --resolution 360p --aspect 16:9 --max-credits 8 --out-file take1.mp4
```

Listen to every clip before you cook the next: a spoken line costs credits to redo.

## 6. Make the voice sound alien

The same ffmpeg filter on every clip keeps the voice consistent and the length unchanged, so lip sync holds.

```
ffmpeg -i take1.mp4 -af "rubberband=pitch=1.12,chorus=0.7:0.9:55:0.4:0.25:2" -c:v copy take1-final.mp4
```

## 7. Put it together

To join the clips as they are, `gflow video assemble` does it with no credits and no contact with Flow.

```
gflow video assemble take1-final.mp4 take2-final.mp4 --out-file zib.mp4
```

The video above was composed in Remotion: Zib starts large, moves to the corner, and screenshots with a moving pointer do the explaining.

## Good to know

- Spoken lines cannot be fixed cheaply. Read every prompt aloud before cooking it.
- Judge lip sync by watching the mouth. A flat cartoon face fools automatic sync checks.
- A character belongs to one project: keep every clip in that project.
- The voice step needs an ffmpeg built with the `rubberband` filter. `ffmpeg -filters` lists it.
