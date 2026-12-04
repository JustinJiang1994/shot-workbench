import argparse
import base64
from copy import deepcopy
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, unquote
from urllib.request import Request, urlopen
import uuid

PACKAGE = Path(__file__).resolve().parent
WEB = PACKAGE / "web"
HOST = "127.0.0.1"
BASE = "https://dashscope.aliyuncs.com/api/v1"
MODELS = {"hh": ("happyhorse-1.1-r2v", "HappyHorse 1.1"), "wan": ("wan3.0-video", "万相 3.0")}
lock = threading.RLock()
token = uuid.uuid4().hex
threads = set()
session_key = None


def save():
    stage = STATE.with_suffix(".tmp")
    stage.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    stage.replace(STATE)


def key():
    if session_key is not None:
        return session_key
    configured = os.environ.get("DASHSCOPE_API_KEY", "").strip()
    if configured:
        return configured
    raise ValueError("本机未配置百炼 API Key")


def key_ready():
    try:
        return bool(key())
    except (ValueError, OSError, TypeError):
        return False


def api(path, payload=None):
    headers = {"Authorization": "Bearer " + key()}
    body = None
    if payload is not None:
        headers.update({"Content-Type": "application/json", "X-DashScope-Async": "enable"})
        body = json.dumps(payload).encode()
    try:
        with urlopen(Request(BASE + path, body, headers), timeout=40) as response:
            return json.load(response)
    except HTTPError as exc:
        response = json.loads(exc.read())
        raise ValueError(f"百炼 {exc.code} · {response.get('code', '请求失败')}") from None


def shot(number):
    return next((scene for scene in data["scenes"] if scene["id"] == number), None)


def patch(job, **values):
    with lock:
        job.update(values)
        save()


def generate(job, scene):
    try:
        mode = job["model"]
        if not job.get("remote"):
            cast = ASSETS / "cast.jpg"
            prompt = job["prompt"]
            model = MODELS[mode][0]
            if cast.exists():
                picture = "data:image/jpeg;base64," + base64.b64encode(cast.read_bytes()).decode()
                prompt = BASELINE["style"] + prompt
            parameters = {"resolution": "1080P", "ratio": "4:3", "duration": scene["seconds"]}
            if mode == "wan":
                prompt = prompt.replace("[Image 1]", "图1")
                parameters.update(audio=False, prompt_extend=False)
            elif not cast.exists():
                model = "happyhorse-1.1-t2v"
            inputs = {"prompt": prompt}
            if cast.exists():
                inputs["media"] = [{"type": "reference_image", "url": picture}]
            result = api("/services/aigc/video-generation/video-synthesis", {
                "model": model, "input": inputs, "parameters": parameters,
            })
            patch(job, remote=result["output"]["task_id"], status="running")
        deadline = time.monotonic() + 1800
        while time.monotonic() < deadline:
            try:
                result = api("/tasks/" + job["remote"])["output"]
                status = result["task_status"]
                if status == "SUCCEEDED":
                    ident = job["id"]
                    clip = ASSETS / f"{ident}.mp4"
                    partial = clip.with_suffix(".part")
                    if not clip.exists():
                        with urlopen(result["video_url"], timeout=90) as response, partial.open("wb") as target:
                            import shutil
                            shutil.copyfileobj(response, target)
                        partial.replace(clip)
                    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "1", "-i", str(clip),
                                    "-vf", "scale=480:-2", "-frames:v", "1", str(clip.with_suffix(".jpg"))], check=True)
                    with lock:
                        scene["candidates"].append(dict(id=ident, model=MODELS[mode][1], prompt=job["prompt"], start=0))
                        patch(job, status="done")
                    return
                if status not in ("RUNNING", "PENDING"):
                    patch(job, status="failed", error=f"百炼任务 {status} · {result.get('code', '')}")
                    return
            except (URLError, TimeoutError):
                pass
            time.sleep(15)
        patch(job, status="paused", error="百炼仍在处理，可继续查询同一个任务")
    except (URLError, TimeoutError, KeyError):
        patch(job, status="paused" if job.get("remote") else "uncertain",
              error="连接中断。已有任务可继续查询。提交状态不明时请在百炼核对任务记录。")
    except Exception as exc:
        patch(job, status="paused" if job.get("remote") else "failed", error=str(exc))


def render(job, selections):
    try:
        EXPORT.mkdir(exist_ok=True)
        plan = ROOT / f"{job['id']}.json"
        plan.write_text(json.dumps(selections))
        name = f"shot-workbench-{datetime.now():%Y%m%d-%H%M%S}-{job['id'][:6]}.mp4"
        try:
            command = [
                sys.executable, str(PACKAGE / "assemble.py"), str(ASSETS / "original.mp4"),
                str(plan), str(EXPORT / name), "--size", BASELINE["size"],
            ]
            if (ASSETS / "subtitle.srt").stat().st_size:
                if not FONT:
                    raise ValueError("烧录字幕需要字体。启动时用 --font 指定字体文件。")
                command.extend(["--subtitle", str(ASSETS / "subtitle.srt"), "--font", str(FONT)])
            subprocess.run(command, check=True, capture_output=True, text=True)
        finally:
            plan.unlink(missing_ok=True)
        with lock:
            data["exports"].insert(0, name)
            patch(job, status="done")
    except subprocess.CalledProcessError as exc:
        patch(job, status="failed", error=(exc.stderr or "导出失败").strip().splitlines()[-1])
    except Exception as exc:
        patch(job, status="failed", error=str(exc))


def launch(job, fn, arg):
    def work():
        try:
            fn(job, arg)
        finally:
            with lock:
                threads.discard(job["id"])
    threads.add(job["id"])
    threading.Thread(target=work, daemon=True).start()


def recover():
    for job in data["jobs"]:
        if job["status"] not in ("running", "submitting"):
            continue
        if job.get("remote"):
            if key_ready():
                launch(job, generate, shot(job["scene"]))
            else:
                patch(job, status="paused", error="配置百炼 Key 后可继续查询")
        elif job["kind"] == "render":
            patch(job, status="failed", error="导出曾中断，可重新导出")
        else:
            patch(job, status="uncertain", error="提交时工作台已关闭，请在百炼核对任务记录")


class Handler(BaseHTTPRequestHandler):
    def reply(self, payload, code=200):
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def valid_host(self):
        return self.headers.get("Host") == f"{HOST}:{PORT}"

    def do_GET(self):
        if not self.valid_host():
            return self.send_error(403)
        route = unquote(urlsplit(self.path).path)
        if route == "/api/state":
            with lock:
                return self.reply({**deepcopy(data), "title": BASELINE["title"], "size": BASELINE["size"],
                                    "has_subtitles": bool((ASSETS / "subtitle.srt").stat().st_size),
                                    "token": token, "key_ready": key_ready()})
        path = {"/": WEB / "index.html", "/app.js": WEB / "app.js", "/style.css": WEB / "style.css"}.get(route)
        if route.startswith("/media/"):
            name = route.removeprefix("/media/")
            if re.fullmatch(r"(?:[a-z0-9-]+\.(?:mp4|jpg)|original\.m4a|subtitle\.srt)", name):
                path = ASSETS / name
        if route.startswith("/exports/"):
            name = route.removeprefix("/exports/")
            with lock:
                if name in data["exports"]:
                    path = EXPORT / name
        if path is None or not path.is_file():
            return self.send_error(404)
        self.serve_file(path)

    def serve_file(self, path):
        size = path.stat().st_size
        first, last = 0, size - 1
        header = self.headers.get("Range")
        if header:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", header)
            if not match or not any(match.groups()):
                return self.send_error(416)
            start, end = match.groups()
            if start:
                first = int(start)
                last = min(last, int(end)) if end else last
            else:
                first = max(0, size - int(end))
            if first > last:
                return self.send_error(416)
        kinds = {".mp4": "video/mp4", ".m4a": "audio/mp4", ".jpg": "image/jpeg",
                 ".js": "text/javascript", ".css": "text/css", ".html": "text/html"}
        self.send_response(206 if header else 200)
        self.send_header("Content-Type", kinds.get(path.suffix, "text/plain") + ("; charset=utf-8" if path.suffix not in (".mp4", ".m4a", ".jpg") else ""))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(last - first + 1))
        if header:
            self.send_header("Content-Range", f"bytes {first}-{last}/{size}")
        self.end_headers()
        try:
            with path.open("rb") as source:
                source.seek(first)
                remaining = last - first + 1
                while remaining:
                    block = source.read(min(remaining, 1024 * 256))
                    if not block:
                        break
                    self.wfile.write(block)
                    remaining -= len(block)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self):
        if (not self.valid_host() or self.headers.get("Origin") != f"http://{HOST}:{PORT}"
                or self.headers.get("X-Storyboard-Token") != token):
            return self.send_error(403)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 20000:
                raise ValueError("请求长度无效")
            body = json.loads(self.rfile.read(length))
            with lock:
                self.action(urlsplit(self.path).path, body)
            self.reply({"ok": True})
        except (ValueError, TypeError, KeyError) as exc:
            self.reply({"error": str(exc)}, 400)

    def action(self, route, body):
        global session_key
        scene = shot(body.get("scene"))
        if route == "/api/key":
            value = body.get("key")
            if not isinstance(value, str) or not re.fullmatch(r"sk-[A-Za-z0-9_-]{10,240}", value.strip()):
                raise ValueError("请输入有效格式的百炼 API Key")
            if any(j["kind"] == "generation" and j["id"] in threads for j in data["jobs"]):
                raise ValueError("有镜头正在生成，请在任务结束后更换 Key")
            session_key = value.strip()
        elif route == "/api/save" and scene:
            item = body.get("selected")
            if item is not None:
                if not any(c["id"] == item for c in scene["candidates"]):
                    raise ValueError("未找到该镜头")
                scene["selected"] = item
            if "note" in body:
                scene["note"] = str(body["note"])[:1000]
            save()
        elif route == "/api/generate" and scene:
            mode, prompt = body.get("model"), str(body.get("prompt", "")).strip()
            if mode not in MODELS or not 1 <= len(prompt) <= 2000:
                raise ValueError("请选择模型并填写有效提示词")
            if any(j["kind"] == "generation" and j["scene"] == scene["id"] and j["status"] in ("running", "submitting", "paused", "uncertain") for j in data["jobs"]):
                raise ValueError("这一段还有待处理的任务")
            key()
            job = dict(id=uuid.uuid4().hex[:16], kind="generation", scene=scene["id"], model=mode, prompt=prompt, status="submitting")
            data["jobs"].insert(0, job)
            save()
            launch(job, generate, scene)
        elif route == "/api/resume":
            job = next((j for j in data["jobs"] if j["id"] == body.get("id")), None)
            if not job or not job.get("remote") or job["status"] != "paused" or job["id"] in threads:
                raise ValueError("没有可继续查询的任务")
            key()
            patch(job, status="running", error="")
            launch(job, generate, shot(job["scene"]))
        elif route == "/api/render":
            if any(j["kind"] == "render" and j["status"] == "running" for j in data["jobs"]):
                raise ValueError("已有导出任务进行中")
            selected = [
                {"path": f"assets/{candidate['id']}.mp4", "start": candidate["start"], "duration": s["duration"]}
                for s in data["scenes"] for candidate in s["candidates"] if candidate["id"] == s["selected"]
            ]
            job = dict(id=uuid.uuid4().hex[:16], kind="render", status="running")
            data["jobs"].insert(0, job)
            save()
            launch(job, render, selected)
        else:
            raise ValueError("未找到操作")


def main():
    global ROOT, ASSETS, STATE, EXPORT, PORT, BASELINE, data, FONT
    parser = argparse.ArgumentParser(description="运行本地分镜工作台")
    parser.add_argument("project", type=Path, help="已初始化的本地项目目录")
    parser.add_argument("--port", type=int, default=8767)
    parser.add_argument("--font", type=Path, default=os.getenv("SHOT_WORKBENCH_FONT"))
    args = parser.parse_args()
    ROOT = args.project.resolve()
    ASSETS, STATE, EXPORT = ROOT / "assets", ROOT / "state.json", ROOT / "exports"
    if not (ASSETS / "project.json").is_file():
        parser.error("请先用 python -m shot_workbench.prepare 初始化项目")
    PORT = args.port
    FONT = args.font
    if not FONT:
        mac = Path("/System/Library/Fonts/STHeiti Medium.ttc")
        if mac.exists():
            FONT = mac
    if FONT and not FONT.is_file():
        parser.error("指定的字体文件不存在")
    BASELINE = json.loads((ASSETS / "project.json").read_text())
    data = json.loads(STATE.read_text()) if STATE.exists() else {
        "scenes": BASELINE["scenes"], "jobs": [], "exports": []
    }
    with ThreadingHTTPServer((HOST, PORT), Handler) as server:
        recover()
        print(f"http://{HOST}:{PORT}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
