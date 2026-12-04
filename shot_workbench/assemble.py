"""Join selected shots and copy the original audio into a new MP4."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


def run_ffmpeg(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True)


def probe(file):
    return json.loads(subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(file)]
    ))["streams"]


def sha_audio(file):
    return subprocess.check_output([
        "ffmpeg", "-v", "error", "-i", str(file), "-map", "0:a:0", "-c", "copy",
        "-f", "hash", "-hash", "sha256", "-"
    ])


def timecode(value):
    hours, minutes, seconds, milliseconds = map(int, re.split("[:,.]", value))
    return hours * 3600 + minutes * 60 + seconds + milliseconds / 1000


def read_srt(file):
    cues = []
    for block in re.split(r"\n\s*\n", file.read_text(encoding="utf-8-sig").strip()):
        lines = block.splitlines()
        index = next(i for i, line in enumerate(lines) if "-->" in line)
        begin, end = lines[index].split("-->")
        cues.append((timecode(begin.strip()), timecode(end.split()[0]), "\n".join(lines[index + 1:])))
    for i, (start, end, line) in enumerate(cues):
        if start >= end or not line or (i and start < cues[i - 1][1]):
            raise ValueError("SRT must contain ordered, non-overlapping captions with text")
    return cues


def add_subtitles(video, audio, destination, subtitle, font_path, width, height, frames):
    from PIL import Image, ImageDraw, ImageFont

    overlay_height = round(height * 0.18 / 2) * 2
    overlay_y = round(height * 0.76 / 2) * 2
    font = ImageFont.truetype(str(font_path), round(height * 0.05))
    stroke = max(2, round(height * 0.004))
    cue_frames = [(round(a * 30), round(b * 30), line) for a, b, line in read_srt(subtitle)]
    font_check = ImageDraw.Draw(Image.new("RGBA", (width, overlay_height)))
    for _, _, line in cue_frames:
        left, top, right, bottom = font_check.multiline_textbbox(
            (0, 0), line, font=font, stroke_width=stroke
        )
        if right - left > width * 0.9 or bottom - top > overlay_height * 0.85:
            raise ValueError(f"Caption exceeds subtitle area: {line}")
    command = [
        "ffmpeg", "-v", "error", "-y", "-i", str(video), "-i", str(audio), "-f", "rawvideo",
        "-pixel_format", "rgba", "-video_size", f"{width}x{overlay_height}", "-framerate", "30",
        "-i", "pipe:0", "-filter_complex", f"[0:v][2:v]overlay=0:{overlay_y}[v]",
        "-map", "[v]", "-map", "1:a:0", "-c:v", "libx264", "-crf", "17", "-preset", "fast",
        "-c:a", "copy", "-movflags", "+faststart", str(destination)
    ]
    with subprocess.Popen(command, stdin=subprocess.PIPE) as proc:
        cue_index = 0
        last_line = None
        for frame in range(frames):
            while cue_index < len(cue_frames) and frame >= cue_frames[cue_index][1]:
                cue_index += 1
            line = ""
            if cue_index < len(cue_frames) and frame >= cue_frames[cue_index][0]:
                line = cue_frames[cue_index][2]
            if line != last_line:
                image = Image.new("RGBA", (width, overlay_height))
                draw = ImageDraw.Draw(image)
                draw.multiline_text((width // 2, overlay_height // 2), line, align="center",
                                    anchor="mm", font=font, fill="white", stroke_width=stroke,
                                    stroke_fill=(15, 15, 15, 245))
                payload = image.tobytes()
                last_line = line
            proc.stdin.write(payload)
        proc.stdin.close()
        if proc.wait():
            raise RuntimeError("Subtitle rendering failed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("plan", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--size")
    parser.add_argument("--subtitle", type=Path)
    parser.add_argument("--font", type=Path)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a new output file")
    if args.subtitle and not args.font:
        parser.error("--font is required with --subtitle")
    streams = probe(args.original)
    video = next(stream for stream in streams if stream["codec_type"] == "video")
    audio = next(stream for stream in streams if stream["codec_type"] == "audio")
    if abs(float(audio["start_time"])) > 0.001 or abs(float(video["start_time"])) > 0.001:
        parser.error("This helper requires zero-start streams. Preserve source offsets in a custom edit.")
    width, height = map(int, args.size.split("x")) if args.size else (video["width"], video["height"])
    if min(width, height) <= 0 or width % 2 or height % 2:
        parser.error("MP4 canvas dimensions must be positive and even")
    shots = json.loads(args.plan.read_text())
    counts = [round(float(shot["duration"]) * 30) for shot in shots]
    if not counts or min(counts) < 1 or abs(sum(counts) / 30 - float(audio["duration"])) > 1 / 30:
        parser.error("Shot lengths must cover the original audio within one frame")

    with tempfile.TemporaryDirectory(prefix="bailian-render-") as temp:
        directory = Path(temp)
        for i, (shot, count) in enumerate(zip(shots, counts)):
            source = args.plan.parent / shot["path"]
            transform = (f"fps=30,scale={width}:{height}:force_original_aspect_ratio=increase,"
                         f"crop={width}:{height},setsar=1,format=yuv420p")
            # When subtitles are added, the high-quality intermediate avoids visible double compression.
            run_ffmpeg("-ss", shot.get("start", 0), "-i", source, "-map", "0:v:0", "-an",
                       "-vf", transform, "-frames:v", count, "-c:v", "libx264", "-preset", "fast",
                       "-crf", 12 if args.subtitle else 17, directory / f"{i}.mp4")
            duration = next(s["duration"] for s in probe(directory / f"{i}.mp4") if s["codec_type"] == "video")
            if abs(float(duration) - count / 30) > 0.005:
                raise ValueError(f"Shot is shorter than the plan: {source}")
        listing = directory / "concat.txt"
        listing.write_text("".join(f"file '{i}.mp4'\n" for i in range(len(shots))))
        picture = directory / "picture.mp4"
        run_ffmpeg("-f", "concat", "-safe", 1, "-i", listing, "-map", "0:v:0", "-c", "copy", picture)
        stage = directory / "final.mp4"
        if args.subtitle:
            add_subtitles(picture, args.original, stage, args.subtitle, args.font, width, height, sum(counts))
        else:
            run_ffmpeg("-i", picture, "-i", args.original, "-map", "0:v:0", "-map", "1:a:0",
                       "-c", "copy", "-movflags", "+faststart", stage)
        if sha_audio(stage) != sha_audio(args.original):
            raise RuntimeError("Audio hash differs from the original")
        with tempfile.NamedTemporaryFile(dir=args.output.parent, prefix=".bailian-output-") as target:
            with stage.open("rb") as result:
                shutil.copyfileobj(result, target)
            target.flush()
            os.link(target.name, args.output)


if __name__ == "__main__":
    main()
