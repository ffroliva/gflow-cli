from __future__ import annotations

import argparse
import json
import shutil
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

PANELS = (
    ("Will it hold?", "flat"),
    ("Same paper", "bowed"),
    ("One fold", "fold"),
    ("Same span", "arch"),
    ("Two coins", "two"),
    ("Shape is the change", "both"),
)

FOLDED_SPAN = [(165, 222), (320, 160), (475, 222)]


def draw_panel(path: Path, title: str, stage: str) -> None:
    canvas = Image.new("RGB", (640, 360), "#193132")
    ink = ImageDraw.Draw(canvas)
    ink.text((38, 32), title, font=ImageFont.load_default(size=32), fill="#fff4da")
    ink.line((38, 277, 602, 277), fill="#78948e", width=3)
    for x in (140, 452):
        ink.rounded_rectangle((x, 223, x + 48, 276), 6, fill="#78948e", outline="#d2ded0", width=2)
    lines = {
        "flat": [(165, 222), (475, 222)],
        "bowed": [(165, 222), (320, 260), (475, 222)],
        "fold": FOLDED_SPAN,
        "arch": FOLDED_SPAN,
        "two": FOLDED_SPAN,
        "both": FOLDED_SPAN,
    }
    ink.line(lines[stage], fill="#fff4da", width=7, joint="curve")
    if stage == "both":
        ink.line(lines["bowed"], fill="#c09b74", width=4)
    coin_positions = {"flat": [(320, 202)], "bowed": [(320, 252)], "two": [(305, 154), (335, 154)]}
    for x, y in coin_positions.get(stage, []):
        ink.ellipse((x - 12, y - 9, x + 12, y + 9), fill="#efab4d", outline="#fff4da", width=2)
    canvas.save(path)


def main() -> None:
    parser = argparse.ArgumentParser(description="Render the paper-bridge reference clip.")
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    output = args.out.resolve()
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        parser.error("Install ffmpeg to render the reference clip.")
    say = shutil.which("say")
    if say is None:
        parser.error("Rendering narration requires the macOS say command.")
    output.mkdir(parents=True, exist_ok=True)
    report = json.loads(Path(__file__).with_name("report.json").read_text(encoding="utf-8"))
    concat = ["ffconcat version 1.0"]
    for index, (beat, (title, illustration)) in enumerate(
        zip(report["beats"], PANELS, strict=True), 1
    ):
        frame = output / f"frame-{index}.png"
        draw_panel(frame, title, illustration)
        concat += [f"file '{frame.name}'", f"duration {beat['end_s'] - beat['start_s']:.3f}"]
    concat.append(f"file 'frame-{len(PANELS)}.png'")
    (output / "frames.ffconcat").write_text(
        "\n".join(concat) + "\n", encoding="utf-8", newline="\n"
    )

    tracks = []
    filters = []
    for index, cue in enumerate(report["narration"], 1):
        audio = f"voice-{index}.aiff"
        script = output / f"voice-{index}.txt"
        script.write_text(cue["text"], encoding="utf-8")
        subprocess.run(  # noqa: S603 - fixed system executable and local source file
            [say, "-v", "Samantha", "-r", "165", "-o", audio, "-f", script.name],
            cwd=output,
            check=True,
        )
        tracks.extend(["-i", audio])
        milliseconds = round(cue["start_s"] * 1000)
        filters.append(f"[{index}:a]adelay={milliseconds}:all=1[a{index}]")
    inputs = "".join(f"[a{i}]" for i in range(1, len(filters) + 1))
    filters.append(f"{inputs}amix=inputs={len(filters)}:normalize=0,apad[audio]")
    subprocess.run(  # noqa: S603 - locally resolved ffmpeg and generated media files
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "concat",
            "-i",
            "frames.ffconcat",
            *tracks,
            "-filter_complex",
            ";".join(filters),
            "-map",
            "0:v:0",
            "-map",
            "[audio]",
            "-t",
            str(report["duration_s"]),
            "-r",
            "24",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-movflags",
            "+faststart",
            "paper-bridge.mp4",
        ],
        cwd=output,
        check=True,
    )


if __name__ == "__main__":
    main()
