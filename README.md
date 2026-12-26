# code2video

将知识点或讲义做成节奏紧凑、可编辑、可复现的教学动画的 Skill。由当前会话依次承担**编导、Coder、Critic** 三个职能，无需另配 LLM / VLM API；优先使用本地字体、几何图元与用户提供的素材。

完整规范见 [`SKILL.md`](SKILL.md)。

## 目录

| 路径 | 说明 |
|---|---|
| `SKILL.md` | Skill 定义、编导台本约束、配音优先级、两道闸门与审片流程 |
| `scripts/lesson_tools.py` | 配音合成 / 权威时间轴 / 闸门校验 / 抽帧审阅 |
| `scripts/render_template.py` | Pillow 2× 超采样 + FFmpeg 管道渲染模板（中文探测、cue 驱动、同步字幕、防重影转场） |
| `scripts/storyboard_template.json` | 台本模板 |
| `examples/transformer-principle-video/` | 验证样例：Transformer 核心原理中文教学动画（成片 + 台本 + 讲稿 + 时间轴 + 渲染源码 + 音频） |

## 安装

将本仓库放入 WorkBuddy 的用户级技能目录：

```bash
git clone git@github.com:cyneck/code2video.git ~/.workbuddy/skills/code2video
```

或直接复制 `SKILL.md` 与 `scripts/` 到 `~/.workbuddy/skills/code2video/`。

## 工作流概要

1. **编导**：先写 `storyboard.json`（每镜 `intent / gaze / final_state / cues / evidence / review_at`）与 `script.txt`。
2. **配音与时间轴**：优先用户指定 TTS，其次复用讲稿匹配的 WAV，最后离线降级（macOS `say`）。`lesson_tools.py timeline` 输出的 `timeline.json` 是唯一权威时间轴。
3. **闸门 A**：`python lesson_tools.py check storyboard.json timeline.json`，要求 cue 停留 ≥ 1.5 秒、`review_at` 合法、数值有证据。
4. **渲染**：复制 `scripts/render_template.py` 为 `render.py`，替换 `draw_scene()`；低清验证后 `-qh` 或全片出片。
5. **闸门 B**：ffprobe 校验媒体参数，`review --storyboard` 抽帧对照每镜终态与证据。

## 验证样例

`examples/transformer-principle-video/` 是本 Skill 的端到端验证产物：

- 成片 `lesson.mp4`：1280×720 / 30fps / H.264 + AAC，167.107 秒，10 镜
- 贯穿示例「猫追老鼠，它逃走了」，注意力权重与输出概率由示例向量实时计算
- 离线旁白 `say -v Tingting -r 160`，实测约 4.3 字/秒
- 闸门 A（0 错误、0 警告）与闸门 B（20 帧逐镜 + 9 处交界抽帧）均通过

在该目录执行 `python render.py --dir . --out lesson.mp4` 即可复现。
