"""Initialize a local editing project from an original video and a shot plan."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

from .assemble import probe, run_ffmpeg


def make_project(source, plan_file, destination, subtitle=None, reference=None):
    plan_file = plan_file.resolve()
    plan = json.loads(plan_file.read_text(encoding="utf-8"))
    shots = plan.get("scenes", [])
    if not shots:
        raise ValueError("分镜计划至少需要一段")
    ranges = [round(float(shot["duration"]) * 30) for shot in shots]
    if min(ranges) < 1 or any(not 3 <= count / 30 <= 30 for count in ranges):
        raise ValueError("分镜时长须为 3 至 30 秒")
    if any(not isinstance(item.get("prompt"), str) or not item["prompt"].strip() for item in shots):
        raise ValueError("每段需要非空的分镜提示词")
    streams = probe(source)
    video = next((s for s in streams if s["codec_type"] == "video"), None)
    audio = next((s for s in streams if s["codec_type"] == "audio"), None)
    if not (video and audio and audio["codec_name"] == "aac"):
        raise ValueError("原文件须有视频和 AAC 原声，可先在本地转成 MP4")
    if any(abs(float(s.get("start_time", 0))) > .001 for s in (video, audio)):
        raise ValueError("原文件音视频轨须从 0 秒开始")
    if abs(sum(ranges) / 30 - float(audio["duration"])) > 1 / 30:
        raise ValueError("各分镜时长之和须覆盖原声，误差最多一帧")
    destination.mkdir(parents=True, exist_ok=True)
    assets = destination / "assets"
    if assets.exists() or (destination / "state.json").exists():
        raise ValueError("项目已存在，请选择新目录")
    with tempfile.TemporaryDirectory(dir=destination, prefix=".prepare-") as temp:
        draft = Path(temp) / "assets"
        draft.mkdir()
        run_ffmpeg("-i", source, "-map", "0:v:0", "-map", "0:a:0", "-c", "copy", draft / "original.mp4")
        run_ffmpeg("-i", draft / "original.mp4", "-map", "0:a:0", "-c", "copy", draft / "original.m4a")
        if subtitle:
            (draft / "subtitle.srt").write_text(subtitle.read_text(encoding="utf-8-sig").replace("\r\n", "\n").strip() + "\n")
        else:
            (draft / "subtitle.srt").touch()
        if reference:
            run_ffmpeg("-i", reference, "-frames:v", 1, draft / "cast.jpg")
        cursor, scenes = 0, []
        for index, (shot, count) in enumerate(zip(shots, ranges), 1):
            items = shot.get("candidates", [])
            source_clip = not items
            items = items or [{"label": "原片预览", "path": str(source.resolve()), "start": cursor / 30}]
            candidates = []
            for number, item in enumerate(items, 1):
                clip_id = f"s{index}-v{number}"
                start = float(item.get("start", 0))
                clip = (plan_file.parent / item["path"]).resolve()
                target = draft / f"{clip_id}.mp4"
                run_ffmpeg("-ss", start, "-i", clip, "-an", "-map", "0:v:0",
                           "-vf", "fps=30,scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1,format=yuv420p",
                           "-frames:v", count, "-c:v", "libx264", "-crf", 17,
                           "-preset", "fast", "-movflags", "+faststart", target)
                output = probe(target)[0]
                if abs(float(output["duration"]) - count / 30) > .005:
                    raise ValueError(f"候选镜头不足 {count / 30:.2f} 秒：{clip.name}")
                run_ffmpeg("-ss", min(1, (count - 1) / 60), "-i", target,
                           "-vf", "scale=480:-2", "-frames:v", 1, draft / f"{clip_id}.jpg")
                candidates.append(dict(id=clip_id, model=item.get("label", "原片预览" if source_clip else "导入镜头"),
                                       prompt=item.get("prompt", shot["prompt"]), start=0))
            duration = count / 30
            scenes.append(dict(id=index, title=shot["title"], line=shot.get("line", ""),
                               start=cursor / 30, duration=duration, seconds=min(30, int(-(-count // 30))),
                               prompt=shot["prompt"], note="", candidates=candidates,
                               selected=candidates[0]["id"]))
            cursor += count
        size = f'{video["width"] // 2 * 2}x{video["height"] // 2 * 2}'
        (draft / "project.json").write_text(json.dumps(
            {"title": plan["title"], "size": size, "style": plan.get("style", ""), "scenes": scenes},
            ensure_ascii=False, indent=2))
        draft.rename(assets)


def demo(directory):
    example = Path(__file__).resolve().parent.parent / "examples" / "scene-plan.json"
    with tempfile.TemporaryDirectory() as d:
        source = Path(d) / "demo.mp4"
        run_ffmpeg("-f", "lavfi", "-i", "testsrc2=size=640x480:rate=30:duration=6",
                   "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=6",
                   "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-af", "volume=0.08",
                   "-movflags", "+faststart", source)
        make_project(source, example, directory)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("--original", type=Path)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--subtitle", type=Path)
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--demo", action="store_true")
    args = parser.parse_args()
    for binary in ("ffmpeg", "ffprobe"):
        if not shutil.which(binary):
            parser.error(f"找不到 {binary}，请安装 FFmpeg 并把工具加入 PATH")
    try:
        if args.demo:
            if any((args.original, args.plan, args.subtitle, args.reference)):
                parser.error("--demo 独立使用")
            demo(args.project)
        elif args.original and args.plan:
            make_project(args.original, args.plan, args.project, args.subtitle, args.reference)
        else:
            parser.error("请使用 --demo，或同时提供 --original 与 --plan")
    except (KeyError, ValueError, OSError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"初始化失败：{exc}\n")
    print(f"已初始化：{args.project.resolve()}")


if __name__ == "__main__":
    main()
