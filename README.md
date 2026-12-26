# Transformer 核心原理：从一句话到下一个词

一份可播放、可编辑、可复现的中文教学动画（2 分 47 秒，10 镜）。

**学习目标**：看完后能回答——「它」在「猫追老鼠，它逃走了」中为何指向老鼠，以及自注意力、位置编码与多头机制各自解决什么问题。

## 成片

- `lesson.mp4`：1280×720，30 fps，H.264 (yuv420p) + AAC 44.1 kHz，167.107 秒
- 旁白：macOS 离线语音 `Tingting`（rate 160，实测约 4.3 字/秒），不含云端 TTS 依赖

## 核心示例与数值来源

全片用「猫 追 老鼠 它」四词元贯穿。`render.py` 中的示意向量实时计算：

- S6 缩放点积注意力：`q_它 · k_j / √4` → softmax，老鼠权重 **57.5%**
- S9 输出层：上下文 `o_它` 与候选词原型线性打分 → softmax，「逃走了」**82.1%**
- S4 位置编码：`PE(pos,2i)=sin(pos/10000^(2i/d))`、`PE(pos,2i+1)=cos(...)`
- S7 双头热图：Head 1「它→老鼠」0.57；Head 2「追→猫」0.62

所有画面数值由代码计算，非手工写死的常量；`d=4` 与向量均为教学示意，真实维度以 `d_model=512` 为例。

## 目录

| 文件 | 说明 |
|---|---|
| `storyboard.json` | 编导台本：intent / gaze / final_state / cues / evidence / review_at |
| `script.txt` | 与 10 个镜头一一对应的旁白讲稿（UTF-8） |
| `timeline.json` | 唯一权威时间轴（由 `lesson_tools.py` 按实测音频长度生成） |
| `audio/scene_01.wav` … `scene_10.wav` | 分段旁白音频 |
| `narration.wav` | 按时间轴合成的整轨旁白 |
| `render.py` | Pillow 2× 超采样 + FFmpeg 管道渲染器 |
| `lesson_tools.py` | 配音 / 时间轴 / 闸门校验 / 抽帧工具 |

## 复现

依赖：Python 3.8+、Pillow、FFmpeg、ffprobe；中文字体自动探测（macOS 优先 `Hiragino Sans GB.ttc`）。

```bash
# 1) 重新合成旁白与时间轴（可选，已有音频可跳过）
python lesson_tools.py tts-local script.txt audio --voice Tingting --rate 160 \
  --lead 0.35 --pause 0.45 --tail 1.20 --out timeline.json --mix narration.wav

# 2) 渲染前校验（闸门 A）
python lesson_tools.py check storyboard.json timeline.json

# 3) 渲染成片（自动混入 narration.wav）
python render.py --dir . --out lesson.mp4

# 4) 抽帧审阅（闸门 B）
python lesson_tools.py review --storyboard storyboard.json lesson.mp4 review-frames
```

单镜预览：`python render.py --dir . --preview 83 100`

## 验证记录

- 闸门 A：`check` 0 错误、0 警告，全部 cue 停留 ≥ 1.5 秒
- 闸门 B：ffprobe 时长/分辨率/帧率/音轨与时间轴一致；20 帧逐镜审阅与 9 处镜头交界抽帧通过；旁白无吞字、切音

## 流程来源

由 [Show Lab 的 Code2Video](https://github.com/showlab/Code2Video) 教学动画流程提炼，本地编导、渲染与审片，无需外部模型服务。
