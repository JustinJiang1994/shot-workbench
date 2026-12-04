# Shot Workbench · 分镜工作台

本地 AI 视频分镜工作台。按时间段预览候选、直接选用镜头，或用阿里云百炼的 HappyHorse、万相重抽单段。导出时可混用不同模型的镜头，并复制原 AAC 音轨。

## 快速开始

需要 Python 3.11+，以及在 PATH 中可用的 FFmpeg 和 ffprobe。FFmpeg 须支持 libx264。以下命令在仓库根目录运行。

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m shot_workbench.prepare projects/demo --demo
python -m shot_workbench.server projects/demo
```

打开 [本地工作台](http://127.0.0.1:8767/)。演示素材由 FFmpeg 现场生成，不包含第三方视频。可以在未配置 Key 时预览、选镜和导出。

## 导入自己的项目

复制并编辑 [示例分镜计划](examples/scene-plan.json)。每段填写标题、原声摘要、时长和生成提示词。可选的 `candidates` 支持按段添加已有镜头。

```sh
python -m shot_workbench.prepare projects/my-video \
  --original /path/to/original.mp4 \
  --plan /path/to/scene-plan.json \
  --subtitle /path/to/subtitle.srt \
  --reference /path/to/character.jpg
python -m shot_workbench.server projects/my-video
```

字幕和角色参考图可以省略。原片需包含从 0 秒开始的 AAC 音轨，且分镜时长之和须与原声相差不超过一帧。使用字幕时，macOS 默认使用系统中文字体，其他环境可在启动命令中加入 `--font /path/to/font.ttf`。详见[项目格式与数据流](docs/project-format.md)。

## 选镜、重抽和导出

1. 在时间轴选择片段，点击候选缩略图播放。
2. 满意时点击「用这个镜头」。每段独立保存，可以组合不同模型的候选。
3. 需要新镜头时，展开「重抽当前段」，选模型并调整提示词。首次重抽会提示输入百炼 API Key，也可预先设置环境变量 `DASHSCOPE_API_KEY`。
4. 点击「组合并导出 MP4」，确认各段顺序后开始拼接。成片会出现在项目的 `exports/`，也可在页面下载。

生成请求需在界面确认，百炼按模型和生成时长计费。API Key 须能调用对应模型，服务当前使用百炼中国内地接口。页面输入的 Key 仅存于本次本地服务的内存，重启后需重新输入。无参考图时走纯文生视频模式。

## 代码结构

```text
shot_workbench/
  prepare.py      导入源视频、分镜计划、已有候选及可选字幕
  server.py       本地 HTTP 服务、百炼异步任务、选镜与导出编排
  assemble.py     FFmpeg 均一化、拼接、字幕烧录与原声音轨校验
  web/            原生 HTML、CSS 和 JavaScript
examples/         可复制的分镜计划
docs/             项目格式和运行说明
```

工作台只监听回环地址，按单机、单用户使用设计。重抽时向百炼发送文字提示词及可选的角色参考图。原声、原视频、选镜记录和导出文件存放在本地项目目录。
