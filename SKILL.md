---
name: code2video
description: 在 Windows、Linux 和 macOS 上将知识点或讲义做成节奏紧凑、可编辑、可复现的教学动画。适用于数学推导、算法演示、过程可视化，以及修改已有教学动画。由当前会话完成编导、写代码和关键帧视觉审阅，无需另配 LLM 或 VLM API。
metadata:
  version: "2.0.0"
  changelog: "新增编导台本约束与两道闸门、统一时间轴与离线配音降级、可复用渲染模板"
---

# Code2Video 教学动画

交付可播放的 MP4 和能复现它的场景源码。沿用用户指定的语言、工具、素材和时长。由当前会话依次承担**编导、Coder、Critic** 三个职能：编导嵌入规划阶段并拥有渲染前否决权，不另起独立代理；不要在生成的项目中嵌入模型客户端、调用上游 agent 脚本或要求配置独立的 LLM/VLM 服务。优先使用本地字体、几何图元与用户提供的素材。

## 编导台本（渲染前的强约束）

把学习目标写成一句观众看完能回答的问题。编导在写代码前产出 `storyboard.json`（模板见 `scripts/storyboard_template.json`），每镜必须包含：

| 字段 | 含义 |
|---|---|
| `id` / `name` | 稳定镜头名，便于从错误画面定位到代码 |
| `intent` | 本镜只推进的一个判断（发生了什么 / 为什么 / 如何检验） |
| `gaze` | 观众视线推进顺序，避免信息堆砌 |
| `final_state` | 镜头结束时的预期画面终态 |
| `cues` | `[{phrase, at, visual, dwell_min?, offset?}]`：`phrase` 必须出现在对应口播行；`at` 默认 `start`（短语**起始**触发，禁止用句尾触发导致画面来不及读） |
| `evidence` | `[{claim, source}]`：画面中每个数值、✓/×、统计结论必须有当屏或前屏证据；单一样本不得外推为通过率等统计结论 |
| `review_at` | 该镜信息最密时刻的抽帧秒数，须落在 `start..end` 内 |

`cues` 时间由 `lesson_tools.check` 按字符比例估算，可用 `offset` 微调；每个 cue 到镜头结束的停留默认 ≥1.5 秒，否则校验失败，**不得进入渲染**。改稿先回写台本，再由 Coder 实现。让一个具体例子贯穿推导；算法演示的画面状态（区间、计数、得分）必须由实际计算得出，不得写死成前后矛盾的常量。核对公式、单位与边界条件。

## 紧凑的教学与旁白

开场直接呈现观众能看懂的问题；复用同一个例子，删掉重复开场问句和结尾复述。画面负责展示状态，旁白解释变化原因。比如画面已标出两场会议时间，就直接说「助手只查开始时间，漏掉了中间重叠的半小时」。为陌生术语留一句解释，为复杂图表留辨认时间。

先用目标音色试读一段，按实测语速分配讲稿：中文科普建议 4.0–4.5 字/秒，避免超过 5 字/秒。讲稿用 UTF-8，每镜一行。分段合成后按实测音频长度排时间轴；关键动作跟随对应短语起始，段尾留 0.6–0.8 秒读图或换气。超时先删套话、合并重复镜头，再重合成受影响段落；不要全片加速或截断句尾。

## 跨平台运行与配音

从课程目录运行；Windows 可用 `py -3`，Linux 和 macOS 可用 `python3`，已激活虚拟环境时三者均可用 `python`。用该解释器执行 `-m manim --version` 或 `-c "import PIL"` 确认可用渲染方式，用 `shutil.which` 定位 ffmpeg、ffprobe；缺项时明确指出。

源码用 `pathlib.Path` 相对脚本目录定位素材，用 `subprocess.run([...], check=True)` 分项传参；流式写帧关闭 stdin 并检查退出码；用临时目录存片段且交给 FFmpeg 前关闭写入文件；拼接清单用 UTF-8 和相对数字文件名，兼容空格、中文及盘符路径。

配音优先级：① 用户指定的 TTS 接口与音色（`TTS_TOKEN` 仅运行时传入，不写入源码）；② 已有匹配讲稿的 WAV 直接复用；③ 无端点时走本地离线降级（macOS `say`，Windows/Linux 可用系统语音或 espeak），交付时说明音色差异。确认音频可解码再记录时长；重渲染无需再次访问 TTS，不要把地址绑定到特定机器或把令牌写入源码。无需旁白的任务按字幕阅读时间排镜头。

## 随包脚本

使用 `scripts/lesson_tools.py`（Python 3.8+、FFmpeg、ffprobe）。在课程目录执行，将下方 `lesson_tools.py` 换成脚本实际路径（含空格加引号）：

```text
python lesson_tools.py tts script.txt audio --endpoint "服务完整地址/v1/audio/speech" --voice vivian --manifest clips.json
python lesson_tools.py tts-local script.txt audio --voice Tingting --rate 180 --lead 0.35 --pause 0.35 --tail 1.2 --out timeline.json --mix narration.wav
python lesson_tools.py timeline --manifest clips.json --lead 0.35 --pause 0.35 --tail 1.2 --out timeline.json --mix narration.wav
python lesson_tools.py check storyboard.json timeline.json
python lesson_tools.py review --storyboard storyboard.json lesson.mp4 review-frames
```

`timeline` 是**唯一权威时间轴**：输出 `start / speech_start / speech_end / end / duration`，`--mix` 按同一基准合成整轨 `narration.wav`，渲染器只读 `timeline.json`，不得另建时间基准。`review` 也可用显式秒数：`python lesson_tools.py review lesson.mp4 review-frames 3.5 28 57.2`；使用 `--storyboard` 时要放在位置参数之前。

## 用代码渲染

优先使用项目已有的 Manim Community 环境，先 `-ql` 低清验证再 `-qh` 出片。中文使用本地支持中文的字体和 Text；使用 MathTex 前确认 LaTeX 工具链可用；保留生成参数与运行命令。

若本地无 Manim 且用户未指定必须使用它，直接复制 `scripts/render_template.py` 为 `render.py` 并替换 `draw_scene()`：模板已实现 Pillow 2× 超采样、本地中文字体实测探测、cue 驱动元素入场、按分句同步字幕、避免双重文字重影的转场，以及偶数宽高 + libx264 + yuv420p + faststart 的 FFmpeg 管道输出。

```text
python render.py --dir .                 # 全片，自动混入 narration.wav
python render.py --dir . --preview 7.5 8.3
```

中文字体优先项目提供，否则实测探测：Windows 从 `%WINDIR%/Fonts` 找微软雅黑，Linux 用 `fc-match :lang=zh-cn`，macOS 优先 `Hiragino Sans GB.ttc` / `STHeiti Medium.ttc`（先确认文件存在，不要假定苹方路径）。Pillow 用字体文件路径，Manim Text 用已注册字体族名。先用实际标题、数字和符号渲染一帧；缺字时换字体或用几何图元绘制符号，并把字体选择方式写入源码。

## 两道闸门与审片

- **闸门 A（渲染前）**：`lesson_tools.py check storyboard.json timeline.json` 无错误，确认 cue 停留达标、`review_at` 合法、数值与结论有证据来源。
- **闸门 B（交付前）**：ffprobe 校验实际时长、分辨率、帧率与音轨；用 `review --storyboard` 抽帧后，编导对照 `intent / final_state / evidence` 逐镜核验：字幕能否读完、中文是否缺字、标注是否遮挡、数值变化和运动方向是否与讲解相符、画面断言是否有当屏证据、相邻镜头交界有无突兀或重影。有歧义时加密抽帧；不通过则按时间戳与对象名定点修对应场景并重渲复查。若会话无法看图，保留审阅帧并明确未完成的检查。有旁白时检查开头、信息最密处及交界有无吞字、长空白或切音。

交付时链接视频与可复现源码（含 `storyboard.json`、`script.txt`、`timeline.json`、分段音频），说明实际验证范围与配音来源。此流程提炼自 [Show Lab 的 Code2Video](https://github.com/showlab/Code2Video)。
