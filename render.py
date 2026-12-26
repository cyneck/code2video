"""Reusable Pillow + FFmpeg teaching-animation renderer driven by timeline.json + storyboard.json.

Start from this file: replace draw_scene() with the real scene drawings.
Run: python render_template.py --dir <lesson_dir> [--preview START END]
Deps: Pillow, FFmpeg, ffprobe; fonts auto-detected (Chinese family required).
"""
import argparse
import json
import math
import os
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lesson_tools import resolve_cue  # noqa: E402

BG, PANEL, BORDER, TEXT, MUTED = "#0B1424", "#131F34", "#27405F", "#EEF4FC", "#9FB4CF"
CYAN, GREEN, AMBER, RED = "#38BDF8", "#34D399", "#FBBF24", "#F87171"
PURPLE = "#A78BFA"
S = 2  # supersampling factor; draw at 2x then downsample with LANCZOS


def probe_fonts():
    """Detect real local Chinese font files instead of assuming a path."""
    system = sys.platform
    if system == "darwin":
        candidates = ["/System/Library/Fonts/Hiragino Sans GB.ttc",
                      "/System/Library/Fonts/STHeiti Medium.ttc",
                      "/System/Library/Fonts/PingFang.ttc"]
        bold = ["/System/Library/Fonts/STHeiti Medium.ttc",
                "/System/Library/Fonts/Hiragino Sans GB.ttc"]
    elif system == "win32":
        windir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        candidates = [str(windir / "msyh.ttc"), str(windir / "simhei.ttf")]
        bold = candidates
    else:
        try:
            match = subprocess.check_output(
                ["fc-match", "-f", "%{file}", ":lang=zh-cn"], text=True).strip()
        except Exception:
            match = ""
        candidates = [match] if match else []
        bold = candidates
    reg = next((p for p in candidates if Path(p).exists()), None)
    strong = next((p for p in bold if Path(p).exists()), reg)
    if not reg:
        raise RuntimeError("No Chinese font found; install one or set FONT_REG / FONT_BOLD")
    return reg, strong


FONT_REG, FONT_BOLD = probe_fonts()
_FONT_CACHE = {}


def clamp(v, lo=0.0, hi=1.0):
    return max(lo, min(hi, v))


def ease(v):
    v = clamp(v)
    return 1 - (1 - v) ** 3


def smooth(v):
    v = clamp(v)
    return v * v * (3 - 2 * v)


def hexrgb(h):
    if isinstance(h, tuple):
        return h
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def mix(color, alpha, base=BG):
    a = clamp(alpha)
    c1, c2 = hexrgb(color), hexrgb(base)
    return tuple(round(c1[i] * a + c2[i] * (1 - a)) for i in range(3))


def fade(t, at, dur=0.45):
    return ease((t - at) / dur)


def font(size, bold=False):
    key = (size, bold)
    if key not in _FONT_CACHE:
        _FONT_CACHE[key] = ImageFont.truetype(FONT_BOLD if bold else FONT_REG, int(size * S))
    return _FONT_CACHE[key]


class Canvas:
    def __init__(self, w, h):
        self.w, self.h = w, h
        self.img = Image.new("RGB", (w * S, h * S), hexrgb(BG))
        self.d = ImageDraw.Draw(self.img)

    def box(self, x1, y1, x2, y2, fill=None, outline=None, r=12, width=2, a=1.0):
        if a <= 0.001:
            return
        self.d.rounded_rectangle((int(x1 * S), int(y1 * S), int(x2 * S), int(y2 * S)),
                                 radius=int(r * S),
                                 fill=mix(fill, a) if fill else None,
                                 outline=mix(outline, a) if outline else None,
                                 width=max(1, int(width * S)))

    def ghost_box(self, x1, y1, x2, y2, color, alpha, r=6):
        x1, y1, x2, y2 = int(x1 * S), int(y1 * S), int(x2 * S), int(y2 * S)
        layer = Image.new("RGBA", (x2 - x1, y2 - y1), (0, 0, 0, 0))
        ImageDraw.Draw(layer).rounded_rectangle(
            (0, 0, layer.width - 1, layer.height - 1), radius=int(r * S),
            fill=(*hexrgb(color), int(255 * clamp(alpha))),
            outline=(*hexrgb(color), int(255 * clamp(alpha))), width=2 * S)
        region = Image.alpha_composite(self.img.crop((x1, y1, x2, y2)).convert("RGBA"), layer)
        self.img.paste(region.convert("RGB"), (x1, y1))
        self.d = ImageDraw.Draw(self.img)

    def line(self, pts, color, width=2, a=1.0):
        if a <= 0.001:
            return
        self.d.line([(int(x * S), int(y * S)) for x, y in pts],
                    fill=mix(color, a), width=max(1, int(width * S)), joint="curve")

    def circle(self, cx, cy, r, fill=None, outline=None, width=2, a=1.0):
        if a <= 0.001:
            return
        self.d.ellipse((int((cx - r) * S), int((cy - r) * S),
                        int((cx + r) * S), int((cy + r) * S)),
                       fill=mix(fill, a) if fill else None,
                       outline=mix(outline, a) if outline else None,
                       width=max(1, int(width * S)))

    def txt(self, x, y, text, size=22, color=TEXT, bold=False, anchor="lm", a=1.0):
        if a <= 0.001 or not text:
            return
        self.d.text((int(x * S), int(y * S)), text, font=font(size, bold),
                    fill=mix(color, a), anchor=anchor)

    def wrap(self, text, size, max_w, bold=False):
        f = font(size, bold)
        lines, cur = [], ""
        for ch in text:
            if f.getlength(cur + ch) > max_w * S and cur:
                lines.append(cur)
                cur = ch
            else:
                cur += ch
        if cur:
            lines.append(cur)
        return lines

    def finish(self):
        return self.img.resize((self.w, self.h), Image.Resampling.LANCZOS)


def subtitle_segments(text, limit=26):
    """Split narration into readable phrase-level subtitle chunks."""
    parts, buf = [], ""
    for ch in text:
        buf += ch
        if (len(buf) >= limit and ch in "，。；：？！") or len(buf) >= limit + 6:
            parts.append(buf)
            buf = ""
    if buf:
        parts.append(buf)
    return parts


def subtitle_at(scene, t):
    """Return the active subtitle chunk, timed proportionally to its speech span."""
    text = scene.get("text", "")
    if not text or not (scene["speech_start"] <= t <= scene["speech_end"]):
        return ""
    parts = subtitle_segments(text)
    offset = 0
    for part in parts:
        pos = text.find(part, offset)
        if pos < 0:
            offset += len(part)
            continue
        frac0 = pos / len(text)
        frac1 = (pos + len(part)) / len(text)
        start = scene["speech_start"] + frac0 * scene["duration"]
        end = scene["speech_start"] + frac1 * scene["duration"]
        if start <= t <= end + 0.12:
            return part
        offset = pos + len(part)
    return parts[-1]


def chrome(c, idx, total, sb, scene, t):
    """Header, progress bar, and phrase-synced subtitle."""
    w = c.w
    c.txt(56, 38, sb.get("title", "教学动画"), 17, MUTED)
    c.txt(w - 56, 38, f"{idx + 1:02d} / {total}", 17, MUTED, anchor="rm")
    seg = (w - 112 - 7 * 8) / total
    for i in range(total):
        x = 56 + i * (seg + 8)
        c.box(x, 64, x + seg, 68, CYAN if i <= idx else "#1B2C44", r=2)
    c.box(56, 622, w - 56, 692, PANEL, BORDER, r=14, width=1.5)
    c.box(56, 622, 62, 692, CYAN, r=3)
    sub = subtitle_at(scene, t)
    if sub:
        lines = c.wrap(sub, 23, w - 180)[:2]
        if len(lines) == 1:
            c.txt(w / 2, 657, lines[0], 23, TEXT, anchor="mm")
        else:
            c.txt(w / 2, 642, lines[0], 22, TEXT, anchor="mm")
            c.txt(w / 2, 672, lines[1], 22, TEXT, anchor="mm")


# ---------------------------------------------------------------------------
# 贯穿示例：「猫 追 老鼠，它 逃走了」——所有数值均由下列向量实时计算得出
# ---------------------------------------------------------------------------
TOKENS = ["猫", "追", "老鼠", "它"]
E_VEC = {
    "猫": [0.8, 0.2, -0.3, 0.5],
    "追": [0.1, 0.9, 0.4, -0.2],
    "老鼠": [0.7, 0.1, 0.6, -0.1],
    "它": [0.4, 0.3, 0.2, 0.3],
}
Q_IT = [0.6, 0.2, 2.0, -0.6]
K1 = {
    "猫": [0.9, 0.6, -0.2, 0.1],
    "追": [0.2, 1.0, 0.1, 0.3],
    "老鼠": [0.6, 0.2, 1.4, -0.3],
    "它": [0.3, 0.1, 0.5, 0.2],
}
V1 = {
    "猫": [0.2, 0.9, 0.1, 0.0],
    "追": [0.1, 0.2, 0.9, 0.1],
    "老鼠": [0.9, 0.1, 0.2, 0.8],
    "它": [0.3, 0.4, 0.1, 0.2],
}
Q2 = {
    "猫": [0.2, 0.1, 2.4, 0.1],
    "追": [2.4, 0.2, 0.1, 0.1],
    "老鼠": [0.2, 2.4, 0.1, 0.1],
    "它": [0.1, 0.1, 0.2, 2.4],
}
K2 = {t: [1.4 if i == j else 0.0 for i in range(4)] for j, t in enumerate(TOKENS)}
PROTOS = {
    "逃走了": [1.0, 0.0, 0.2, 0.9],
    "饿了": [0.1, 1.0, 0.0, 0.0],
    "睡觉": [0.1, 0.1, 0.9, 0.0],
    "其他": [0.0, 0.0, 0.0, 0.0],
}
D_K = 4


def dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def softmax(xs):
    m = max(xs)
    ex = [math.exp(x - m) for x in xs]
    s = sum(ex)
    return [x / s for x in ex]


def attend(q, keys):
    return softmax([dot(q, keys[t]) / math.sqrt(D_K) for t in TOKENS])


DOTS = [dot(Q_IT, K1[t]) for t in TOKENS]
SCALED = [d / math.sqrt(D_K) for d in DOTS]
WEIGHTS = attend(Q_IT, K1)
CONTEXT = [sum(WEIGHTS[j] * V1[TOKENS[j]][i] for j in range(4)) for i in range(4)]
LOGITS = [3.0 * dot(CONTEXT, PROTOS[w]) for w in PROTOS]
PROBS = softmax(LOGITS)
PROB = dict(zip(PROTOS, PROBS))
Q1 = {"猫": [0.9, 0.1, 0.0, 0.2], "追": [0.2, 0.8, 0.1, 0.1],
      "老鼠": [0.1, 0.2, 0.9, 0.2], "它": Q_IT}
HEAD1 = [[round(x, 4) for x in attend(Q1[r], K1)] for r in TOKENS]
HEAD2 = [[round(x, 4) for x in attend(Q2[r], K2)] for r in TOKENS]


def pe(pos, dim, d=4):
    i = dim // 2
    ang = pos / (10000 ** (2 * i / d))
    return math.sin(ang) if dim % 2 == 0 else math.cos(ang)


def arrow(c, x1, y1, x2, y2, color=CYAN, width=2.5, a=1.0, head=9):
    if a <= 0.001:
        return
    c.line([(x1, y1), (x2, y2)], color, width, a)
    ang = math.atan2(y2 - y1, x2 - x1)
    for delta in (2.55, -2.55):
        px = x2 + head * math.cos(ang + delta)
        py = y2 + head * math.sin(ang + delta)
        c.line([(x2, y2), (px, py)], color, width, a)


def pill(c, x, y, w, h, text, color=CYAN, a=1.0, size=20, bold=True, fill=PANEL):
    c.box(x, y, x + w, y + h, fill, color, r=10, width=1.8, a=a)
    c.txt(x + w / 2, y + h / 2, text, size, TEXT if color != AMBER else AMBER, bold, anchor="mm", a=a)


def head(c, sb, tag="示例：猫 追 老鼠，它 逃走了"):
    c.txt(56, 106, f"{sb['id']} · {sb['name']}", 30, TEXT, bold=True)
    c.txt(1224, 106, tag, 16, MUTED, anchor="rm")
    c.line([(56, 154), (1224, 154)], BORDER, 1.2)


def cue_alphas(cues, t, dur=0.55):
    return {cu["phrase"]: fade(t, cu["time"], dur) for cu in cues}


def vec_bars(c, cx, y, values, scale=62, a=1.0, color=CYAN, label=None):
    """Diverging 4-dim bar chart around cx; values in [-1, 2.5]."""
    for i, v in enumerate(values):
        yy = y + i * 26
        c.line([(cx, yy), (cx + scale * clamp(v / 2.2, -1, 1), yy)],
               color if v >= 0 else AMBER, 7, a)
        c.circle(cx, yy, 2.5, MUTED, a=a)
        c.txt(cx + 12 + scale, yy, f"{v:+.1f}", 14, MUTED, anchor="lm", a=a)
    if label:
        c.txt(cx, y - 22, label, 15, MUTED, anchor="mm", a=a)


def heatmap(c, x, y, mat, a=1.0, accent=None, title="", sub=""):
    cols = ["Q\\K"] + TOKENS
    cw, ch = 74, 52
    c.txt(x, y - 40, title, 21, TEXT, bold=True, a=a)
    c.txt(x + 390, y - 40, sub, 15, MUTED, a=a)
    for j, lab in enumerate(cols):
        c.txt(x + 78 + j * cw, y + 16, lab, 16, MUTED, anchor="mm", a=a)
    for i, row in enumerate(mat):
        yy = y + 44 + i * ch
        c.txt(x + 18, yy + ch / 2, TOKENS[i], 17, TEXT, bold=True, anchor="mm", a=a)
        for j, val in enumerate(row):
            xx = x + 78 + j * cw
            inten = clamp(val / 0.65)
            fill = mix(CYAN, 0.10 + 0.72 * inten)
            edge = AMBER if accent == (i, j) else BORDER
            c.box(xx - cw / 2 + 3, yy + 2, xx + cw / 2 - 3, yy + ch - 3,
                  fill, edge, r=7, width=2.5 if accent == (i, j) else 1, a=a)
            c.txt(xx, yy + ch / 2, f"{val:.2f}", 15, TEXT, anchor="mm", a=a)


def draw_s1(c, sb, t, cues):
    head(c, sb, "贯穿全片的一个例子")
    A = cue_alphas(cues, t)
    c.txt(640, 190, "核心问题：模型如何确定「它」指的是谁？", 27, TEXT, bold=True, anchor="mm")
    xs = [130, 320, 510, 700, 830, 1020]
    toks = ["猫", "追", "老鼠", "，", "它", "逃走了"]
    cols = [CYAN, CYAN, GREEN, MUTED, AMBER, GREEN]
    for i, (x, tk, col) in enumerate(zip(xs, toks, cols)):
        w = 130 if tk in ("老鼠", "逃走了") else 100
        c.box(x - w / 2, 250, x + w / 2, 330, PANEL, col, r=12, width=2)
        c.txt(x, 290, tk, 32 if tk != "，" else 26, col if tk in ("它", "老鼠", "逃走了") else TEXT,
              bold=True, anchor="mm")
    a = A["它指谁"]
    arrow(c, 830, 245, 830, 222, AMBER, 2.5, a, head=7)
    c.box(770, 370, 890, 424, mix(AMBER, 0.14), AMBER, r=10, a=a)
    c.txt(830, 397, "它 → ?", 24, AMBER, bold=True, anchor="mm", a=a)
    c.txt(830, 452, "仅靠词序无法回答，需要上下文相关性", 17, MUTED, anchor="mm", a=a)
    b = A["按相关性分配权重"]
    for x, w, col in [(130, 2, CYAN), (320, 2, CYAN), (510, 5, GREEN)]:
        arrow(c, 830, 428, x, 336, col, w, b, head=10)
    c.txt(510, 445, "高权重", 16, GREEN, anchor="mm", a=b)
    chips = [("自注意力", "按相关性汇聚上下文", CYAN),
             ("位置编码", "注入顺序与距离", PURPLE),
             ("多头机制", "并行学习多种关系", GREEN)]
    for i, (name, desc, col) in enumerate(chips):
        x = 80 + i * 385
        c.box(x, 500, x + 355, 588, PANEL, col, r=12, a=b)
        c.txt(x + 22, 530, name, 21, col, bold=True, a=b)
        c.txt(x + 22, 562, desc, 16, MUTED, a=b)


def draw_s2(c, sb, t, cues):
    head(c, sb)
    A = cue_alphas(cues, t)
    stages = [(70, 215, "① 词元输入", "猫 追 老鼠 它", CYAN),
              (245, 445, "② 嵌入 + 位置编码", "E + PE → X", PURPLE),
              (475, 790, "③ N× 编码器块", "多头自注意力 + 前馈网络", GREEN),
              (820, 1040, "④ 线性输出", "logits → softmax", CYAN),
              (1070, 1210, "⑤ 下一词", "概率分布", AMBER)]
    for i, (x1, x2, name, desc, col) in enumerate(stages):
        hi = 1.0
        if i <= 1:
            hi = A["词元先变向量"]
        elif i == 2:
            hi = A["多层模块"]
        elif i >= 3:
            hi = A["下一个词的概率"]
        c.box(x1, 200, x2, 310, PANEL, col, r=12, width=2, a=hi)
        c.txt((x1 + x2) / 2, 232, name, 18, col, bold=True, anchor="mm", a=hi)
        c.txt((x1 + x2) / 2, 275, desc, 15, MUTED, anchor="mm", a=hi)
        if i < 4:
            arrow(c, x2 + 4, 255, stages[i + 1][0] - 6, 255, MUTED, 2, hi)
    b = A["多层模块"]
    c.box(475, 340, 790, 590, PANEL, BORDER, r=12, a=b)
    c.txt(632, 364, "单层内部（重复 N 次）", 18, TEXT, bold=True, anchor="mm", a=b)
    inner = [(510, 390, 750, 440, "多头自注意力", CYAN),
             (510, 462, 750, 512, "Add & LayerNorm", PURPLE),
             (510, 534, 750, 576, "前馈网络 FFN", GREEN)]
    for x1, y1, x2, y2, name, col in inner:
        c.box(x1, y1, x2, y2, mix(col, 0.12), col, r=8, a=b)
        c.txt((x1 + x2) / 2, (y1 + y2) / 2, name, 17, TEXT, bold=True, anchor="mm", a=b)
    p = A["下一个词的概率"]
    c.box(820, 340, 1210, 590, PANEL, BORDER, r=12, a=p)
    c.txt(1015, 364, "输出层示意（数值见 S9）", 18, TEXT, bold=True, anchor="mm", a=p)
    names = ["逃走了", "饿了", "睡觉", "其他"]
    for i, nm in enumerate(names):
        y = 404 + i * 44
        c.txt(850, y, nm, 17, TEXT, a=p)
        c.box(930, y - 10, 930 + 240 * PROB[nm], y + 10, GREEN if i == 0 else CYAN,
              r=5, a=p)
        c.txt(1190, y, f"{PROB[nm] * 100:.1f}%", 15, MUTED, anchor="rm", a=p)
    c.txt(70, 380, "编码器堆叠", 20, TEXT, bold=True, a=b)
    for i in range(3):
        y = 420 + i * 56
        c.box(70, y, 430, y + 42, PANEL, GREEN, r=8, a=b)
        c.txt(250, y + 21, f"第 {i + 1} 层", 17, MUTED, anchor="mm", a=b)
    c.txt(250, 596, "… 共 N 层", 17, MUTED, anchor="mm", a=b)


def draw_s3(c, sb, t, cues):
    head(c, sb, "d = 4 为示意，实际取 d_model = 512")
    A = cue_alphas(cues, t)
    xs = [80, 370, 660, 950]
    for i, (x, tok) in enumerate(zip(xs, TOKENS)):
        a = fade(t, cues[0]["time"] + i * 0.35, 0.4)
        c.box(x, 190, x + 250, 268, PANEL, CYAN, r=12, a=a)
        c.txt(x + 34, 229, tok, 30, TEXT, bold=True, anchor="mm", a=a)
        c.txt(x + 150, 229, f"token {i + 1}", 16, MUTED, anchor="mm", a=a)
    b = A["每个词元映射为 d 维向量"]
    b2 = A["四维示意"]
    c.txt(80, 308, "词嵌入 E：每个词元 → 4 维向量（示意数值）", 19, TEXT, bold=True, a=b)
    for x, tok in zip(xs, TOKENS):
        c.box(x, 330, x + 250, 492, PANEL, BORDER, r=10, a=b)
        for d_i, v in enumerate(E_VEC[tok]):
            yy = 354 + d_i * 33
            c.txt(x + 18, yy, f"d{d_i + 1}", 14, MUTED, anchor="lm", a=b)
            bar_c = CYAN if v >= 0 else AMBER
            c.line([(x + 72, yy), (x + 72 + 108 * clamp(v / 1.0, -1, 1), yy)], bar_c, 9, b)
            c.txt(x + 232, yy, f"{v:+.1f}", 14, MUTED, anchor="rm", a=b)
    d = A["五千一百二维"] * b2
    c.box(80, 516, 1200, 592, mix(PURPLE, 0.10), PURPLE, r=12, a=d)
    c.txt(104, 540, "维度对照", 19, PURPLE, bold=True, a=d)
    c.txt(104, 572, "画面用 d = 4 便于观察；实际以 d_model = 512 为例，向量由训练得到，语义相近的词在空间中更接近。",
          17, TEXT, a=d)


def draw_s4(c, sb, t, cues):
    head(c, sb, "正弦余弦位置编码 · d = 4")
    A = cue_alphas(cues, t)
    a = A["不区分词序"]
    c.box(70, 190, 430, 590, PANEL, RED, r=12, a=a)
    c.txt(250, 224, "为什么需要位置？", 21, RED, bold=True, anchor="mm", a=a)
    c.txt(250, 262, "注意力本身是置换不变的", 17, TEXT, anchor="mm", a=a)
    c.box(105, 300, 395, 360, mix(CYAN, 0.10), CYAN, r=8, a=a)
    c.txt(250, 330, "猫   追   老鼠", 24, TEXT, anchor="mm", a=a)
    c.txt(250, 392, "≠ ?  打乱后打分不变", 17, RED, bold=True, anchor="mm", a=a)
    c.box(105, 420, 395, 480, mix(AMBER, 0.10), AMBER, r=8, a=a)
    c.txt(250, 450, "老鼠   追   猫", 24, TEXT, anchor="mm", a=a)
    c.txt(250, 530, "所以必须显式注入位置信息", 17, MUTED, anchor="mm", a=a)
    b = A["正弦余弦编码"]
    c.box(460, 190, 1210, 590, PANEL, BORDER, r=12, a=b)
    c.txt(486, 222, "PE(pos, 2i) = sin( pos / 10000^(2i/d) )", 21, CYAN, bold=True, a=b)
    c.txt(486, 254, "PE(pos, 2i+1) = cos( pos / 10000^(2i/d) )", 21, PURPLE, bold=True, a=b)
    c.txt(486, 296, "位置", 16, MUTED, a=b)
    for d_i in range(4):
        c.txt(620 + d_i * 136, 296, f"dim {d_i + 1}", 16, MUTED, anchor="mm", a=b)
    for pos in range(4):
        yy = 320 + pos * 40
        c.txt(486, yy + 15, f"pos {pos}", 17, TEXT, bold=True, a=b)
        for d_i in range(4):
            val = pe(pos, d_i)
            xx = 620 + d_i * 136
            c.box(xx - 56, yy, xx + 56, yy + 32, mix(CYAN, 0.12) if val >= 0 else mix(AMBER, 0.12),
                  BORDER, r=6, a=b)
            c.txt(xx, yy + 16, f"{val:+.2f}", 16, TEXT, anchor="mm", a=b)
    d = A["逐元素相加"]
    c.box(486, 498, 1184, 570, mix(GREEN, 0.10), GREEN, r=10, a=d)
    c.txt(510, 534, "E(pos)  +  PE(pos)  =  X(pos)", 22, TEXT, bold=True, a=d)
    c.txt(1160, 534, "逐元素相加", 16, GREEN, anchor="rm", a=d)


def draw_s5(c, sb, t, cues):
    head(c, sb, "线性投影 · 示意向量")
    A = cue_alphas(cues, t)
    a = A["查询 Q、键 K、值 V"]
    c.box(70, 250, 300, 440, PANEL, CYAN, r=12, a=1.0)
    c.txt(185, 282, "词向量 X", 21, CYAN, bold=True, anchor="mm")
    c.txt(185, 316, "「它」", 32, TEXT, bold=True, anchor="mm")
    vec_bars(c, 185, 352, E_VEC["它"], scale=52, a=1.0)
    rows = [(190, "W_Q", "Q  查询", "q_它 = [0.6, 0.2, 2.0, -0.6]", CYAN),
            (330, "W_K", "K  键", "k_j 对应每个候选词", PURPLE),
            (470, "W_V", "V  值", "v_j 承载被汇聚的内容", GREEN)]
    for y, wm, name, desc, col in rows:
        arrow(c, 302, 345, 420, y + 48, col, 2.5, a)
        c.txt(360, y + 26, wm, 16, col, anchor="mm", a=a)
        c.box(420, y, 680, y + 96, PANEL, col, r=10, a=a)
        c.txt(442, y + 30, name, 20, col, bold=True, a=a)
        c.txt(442, y + 66, desc, 15, TEXT, a=a)
    b = A["值是被汇聚的信息"]
    roles = [(720, "Q · 查询", ["我在找什么", "相关性？"], CYAN, 1.0),
             (888, "K · 键", ["我能提供什么", "匹配线索？"], PURPLE, 1.0),
             (1056, "V · 值", ["真正被汇总的", "信息内容"], GREEN, b)]
    for x, title, lines, col, al in roles:
        c.box(x, 190, x + 152, 500, mix(col, 0.08), col, r=12, a=al)
        c.txt(x + 76, 232, title, 19, col, bold=True, anchor="mm", a=al)
        for k, ln in enumerate(lines):
            c.txt(x + 76, 290 + k * 30, ln, 16, TEXT, anchor="mm", a=al)
    c.box(720, 522, 1208, 590, PANEL, BORDER, r=10, a=a)
    c.txt(740, 556, "同一个词同时拥有 Q、K、V 三个身份；三组权重由训练学得。", 17, MUTED, a=a)


def draw_s6(c, sb, t, cues):
    head(c, sb, "d_k = 4 的精确计算示例")
    A = cue_alphas(cues, t)
    c.box(70, 176, 1210, 236, PANEL, CYAN, r=10, a=1.0)
    c.txt(96, 206, "Attention(Q,K,V) = softmax( QK^T / √d_k ) · V", 24, TEXT, bold=True)
    c.txt(1184, 206, "d_k = 4 → √d_k = 2", 17, CYAN, anchor="rm")
    b = A["除以根号 d_k"]
    c.box(70, 250, 690, 590, PANEL, BORDER, r=12, a=1.0)
    c.txt(92, 278, "查询 q_它 与四个键的打分", 19, TEXT, bold=True)
    for j, lab in enumerate(["词元", "q·k", "÷√4", "softmax 权重"]):
        x = [120, 250, 370, 545][j]
        c.txt(x, 312, lab, 15, MUTED, anchor="mm")
    w = A["约百分之五十七点五"]
    for i, tok in enumerate(TOKENS):
        yy = 338 + i * 60
        hi = (WEIGHTS[i] if tok == "老鼠" else 0.0) * (0.35 + 0.65 * w)
        col = GREEN if tok == "老鼠" else CYAN
        c.box(88, yy, 672, yy + 50, mix(col, 0.04 + 0.16 * hi), col if tok == "老鼠" else BORDER,
              r=8, width=2 if tok == "老鼠" else 1)
        c.txt(120, yy + 25, tok, 19, TEXT, bold=True, anchor="mm")
        c.txt(250, yy + 25, f"{DOTS[i]:+.2f}", 17, MUTED, anchor="mm")
        c.txt(370, yy + 25, f"{SCALED[i]:+.2f}", 17, TEXT, bold=True, anchor="mm")
        c.box(440, yy + 14, 440 + 150 * WEIGHTS[i], yy + 36, col, r=5)
        c.txt(650, yy + 25, f"{WEIGHTS[i] * 100:.1f}%", 17, col if tok == "老鼠" else TEXT,
              bold=(tok == "老鼠"), anchor="rm")
    c.txt(92, 576, "点积方差随 d_k 增长 → 除以 √d_k 防止 softmax 饱和、梯度消失", 15, MUTED, a=b)
    c.box(710, 250, 1210, 590, PANEL, GREEN, r=12, a=b)
    c.txt(734, 282, "加权汇聚：o_它 = Σ w_j · v_j", 19, GREEN, bold=True, a=w)
    for i, tok in enumerate(TOKENS):
        yy = 322 + i * 46
        c.txt(736, yy, f"{WEIGHTS[i]:.3f} · v_{tok}", 16, TEXT, a=w)
        c.box(900, yy - 9, 900 + 210 * WEIGHTS[i], yy + 9, GREEN if tok == "老鼠" else CYAN, r=4, a=w)
    arrow(c, 960, 505, 960, 528, GREEN, 2.5, w)
    c.box(734, 534, 1186, 578, mix(GREEN, 0.12), GREEN, r=8, a=w)
    c.txt(960, 556, "o_它 = [" + ", ".join(f"{x:.3f}" for x in CONTEXT) + "]", 17, TEXT, anchor="mm", a=w)


def draw_s7(c, sb, t, cues):
    head(c, sb, "h = 2 示意，实际常为 8 或更多")
    A = cue_alphas(cues, t)
    a = A["若干子空间并行计算"]
    lim = A["单头容易只看一种关系"] * (1 - a)
    c.box(340, 340, 940, 460, mix(AMBER, 0.10), AMBER, r=12, a=lim)
    c.txt(640, 382, "单头的局限：一组 Q/K/V 只能偏好一种关系", 21, TEXT, bold=True, anchor="mm", a=lim)
    c.txt(640, 426, "解决：拆成多个子空间，并行计算后再拼接", 17, MUTED, anchor="mm", a=lim)
    heatmap(c, 70, 230, HEAD1, a=a, accent=(3, 2),
            title="Head 1 · 指代关系", sub="「它」→「老鼠」= 0.57")
    heatmap(c, 660, 230, HEAD2, a=a, accent=(1, 0),
            title="Head 2 · 动作与主体", sub="「追」→「猫」= 0.62")
    b = A["一头学指代"]
    c.box(70, 498, 600, 586, mix(AMBER, 0.10), AMBER, r=10, a=b)
    c.txt(92, 526, "指代头：把「它」的查询对齐到「老鼠」的键", 17, TEXT, a=b)
    c.txt(92, 560, "同一套输入，不同投影子空间 → 不同的关系偏好", 15, MUTED, a=b)
    d = A["拼接并线性投影"]
    arrow(c, 335, 470, 335, 505, CYAN, 2.5, d)
    arrow(c, 925, 470, 925, 505, CYAN, 2.5, d)
    c.box(660, 498, 1210, 586, mix(GREEN, 0.10), GREEN, r=10, a=d)
    c.txt(682, 526, "Concat(head1, head2) · W_O → 多头输出", 18, TEXT, bold=True, a=d)
    c.txt(682, 560, "各头维度 d_k = d_model / h，总计算量与单头相近", 15, MUTED, a=d)


def draw_s8(c, sb, t, cues):
    head(c, sb, "编码器单层 · 重复 N 次")
    A = cue_alphas(cues, t)
    c.box(70, 180, 560, 592, PANEL, BORDER, r=12)
    c.txt(315, 208, "信息流（放大单层）", 19, TEXT, bold=True, anchor="mm")
    c.box(165, 226, 465, 274, mix(CYAN, 0.12), CYAN, r=8)
    c.txt(315, 250, "多头自注意力 MHA", 18, TEXT, bold=True, anchor="mm")
    a_norm = A["层归一化稳住数值分布"]
    c.box(165, 306, 465, 354, mix(PURPLE, 0.12 + 0.18 * a_norm), PURPLE, r=8, width=2.5 if a_norm > 0.5 else 1)
    c.txt(315, 330, "Add & LayerNorm", 18, TEXT, bold=True, anchor="mm")
    f = A["逐位置做非线性变换"]
    c.box(165, 386, 465, 434, mix(GREEN, 0.12 + 0.18 * f), GREEN, r=8, width=2.5 if f > 0.5 else 1)
    c.txt(315, 410, "前馈网络 FFN（逐位置）", 18, TEXT, bold=True, anchor="mm")
    c.box(165, 466, 465, 514, mix(PURPLE, 0.12 + 0.18 * a_norm), PURPLE, r=8, width=2.5 if a_norm > 0.5 else 1)
    c.txt(315, 490, "Add & LayerNorm", 18, TEXT, bold=True, anchor="mm")
    c.box(165, 536, 465, 576, PANEL, BORDER, r=8)
    c.txt(315, 556, "输出至下一层", 17, MUTED, anchor="mm")
    for y1, y2 in [(274, 306), (354, 386), (434, 466), (514, 536)]:
        arrow(c, 315, y1 + 2, 315, y2 - 2, MUTED, 2)
    r = A["残差连接保留原始信息"]
    c.line([(165, 300), (120, 300), (120, 340), (165, 340)], AMBER, 2.5, r)
    c.line([(465, 300), (510, 300), (510, 340), (465, 340)], AMBER, 2.5, r)
    c.line([(165, 460), (120, 460), (120, 500), (165, 500)], AMBER, 2.5, r)
    c.line([(465, 460), (510, 460), (510, 500), (465, 500)], AMBER, 2.5, r)
    c.txt(78, 320, "+", 20, AMBER, bold=True, anchor="mm", a=r)
    c.txt(552, 320, "+", 20, AMBER, bold=True, anchor="mm", a=r)
    c.txt(78, 480, "+", 20, AMBER, bold=True, anchor="mm", a=r)
    c.txt(552, 480, "+", 20, AMBER, bold=True, anchor="mm", a=r)
    cards = [(600, "多头自注意力", "让每个位置汇聚全句信息", CYAN, 1.0),
             (600, "前馈网络 FFN", "每个位置独立做非线性变换", GREEN, f),
             (600, "残差连接", "x + F(x)，保留恒等通路、缓解退化", AMBER, r),
             (600, "层归一化", "稳定分布，支撑几十层堆叠", PURPLE, a_norm)]
    for i, (x, title, desc, col, al) in enumerate(cards):
        y = 180 + i * 105
        c.box(x, y, 1210, y + 90, mix(col, 0.08), col, r=10, a=al)
        c.txt(x + 24, y + 30, title, 20, col, bold=True, a=al)
        c.txt(x + 24, y + 64, desc, 16, TEXT, a=al)


def draw_s9(c, sb, t, cues):
    head(c, sb, "因果掩码 · 自回归生成")
    A = cue_alphas(cues, t)
    a = A["下三角掩码"]
    c.box(70, 180, 510, 592, PANEL, BORDER, r=12)
    c.txt(290, 202, "下三角因果掩码", 21, TEXT, bold=True, anchor="mm", a=a)
    cell, x0, y0 = 80, 128, 250
    for j, tok in enumerate(TOKENS):
        c.txt(x0 + j * cell + cell / 2, y0 - 16, tok, 16, MUTED, anchor="mm", a=a)
    z = A["softmax 后权重为零"]
    for i, tok in enumerate(TOKENS):
        c.txt(96, y0 + i * cell + cell / 2, tok, 17, TEXT, bold=True, anchor="mm", a=a)
        for j in range(4):
            allow = j <= i
            col = GREEN if allow else RED
            xx = x0 + j * cell
            yy = y0 + i * cell
            c.box(xx + 3, yy + 3, xx + cell - 3, yy + cell - 3,
                  mix(col, 0.14 if allow else 0.10), col, r=6, a=a)
            c.txt(xx + cell / 2, yy + cell / 2, "允许" if allow else "-∞",
                  16, col, bold=True, anchor="mm", a=z if not allow else a)
    c.txt(290, 572, "允许 = 可关注    -∞ → softmax 权重 0（禁止偷看未来）", 15, MUTED, anchor="mm", a=z)
    b = A["softmax 后权重为零"]
    c.box(550, 180, 1210, 350, PANEL, CYAN, r=12, a=b)
    c.txt(578, 212, "逐词生成：位置 i 只能看到 0 … i", 19, CYAN, bold=True, a=b)
    seq = ["猫", "追", "老鼠", "它", "?"]
    for i, tk in enumerate(seq):
        x = 590 + i * 122
        col = AMBER if tk == "?" else (GREEN if tk == "老鼠" else CYAN)
        c.box(x, 250, x + 92, 316, PANEL, col, r=10, a=b)
        c.txt(x + 46, 283, tk, 26, col if tk == "?" else TEXT, bold=True, anchor="mm", a=b)
        if i < 4:
            arrow(c, x + 94, 283, x + 118, 283, MUTED, 2, b)
    p = A["「逃走了」的概率最高"]
    c.box(550, 376, 1210, 592, PANEL, GREEN, r=12, a=p)
    c.txt(578, 408, "输出层：上下文 o_它 → 候选词概率（示意小模型）", 18, TEXT, bold=True, a=p)
    for i, (nm, pr) in enumerate(zip(PROTOS, PROBS)):
        yy = 452 + i * 34
        c.txt(592, yy, nm, 17, TEXT, bold=(i == 0), a=p)
        c.box(690, yy - 10, 690 + 390 * pr, yy + 10, GREEN if i == 0 else CYAN, r=5, a=p)
        c.txt(1180, yy, f"{pr * 100:.1f}%", 16, GREEN if i == 0 else MUTED, anchor="rm", a=p)


def draw_s10(c, sb, t, cues):
    head(c, sb, "回扣开场 · 机制与代价")
    A = cue_alphas(cues, t)
    a = A["高权重把它的值汇聚进来"]
    c.box(70, 180, 1210, 390, PANEL, BORDER, r=12)
    c.txt(96, 212, "「它」的指代闭环（数值来自 S6 / S9）", 20, TEXT, bold=True, a=a)
    nodes = [(110, 260, 240, 336, "q_它 查询", CYAN),
             (320, 260, 450, 336, "k_老鼠 键", GREEN),
             (530, 260, 660, 336, "w = 57.5%", AMBER),
             (740, 260, 870, 336, "v_老鼠 值", GREEN),
             (950, 260, 1170, 336, "预测「逃走了」", GREEN)]
    for i, (x1, y1, x2, y2, lab, col) in enumerate(nodes):
        al = 1.0 if i < 2 else a
        c.box(x1, y1, x2, y2, mix(col, 0.12), col, r=10, a=al)
        c.txt((x1 + x2) / 2, (y1 + y2) / 2, lab, 19, TEXT, bold=True, anchor="mm", a=al)
        if i < 4:
            arrow(c, x2 + 4, 298, nodes[i + 1][0] - 6, 298, col, 2.5, a if i >= 1 else 1.0)
    c.txt(640, 364, "查询与键匹配 → 高权重汇聚值向量 → 输出层给出下一个词", 16, MUTED,
          anchor="mm", a=a)
    s = A["平方增长"]
    c.box(70, 416, 620, 592, PANEL, AMBER, r=12, a=s)
    c.txt(96, 446, "代价：两两打分矩阵为 n × n", 19, AMBER, bold=True, a=s)
    c.line([(130, 560), (550, 560)], MUTED, 1.5, s)
    c.line([(130, 560), (130, 474)], MUTED, 1.5, s)
    pts = [(140 + i * 34, 556 - 0.62 * i * i) for i in range(12)]
    c.line([(140, 556), (514, 520)], MUTED, 1.5, s)
    c.line(pts, AMBER, 3, s)
    c.txt(570, 566, "n", 16, MUTED, a=s)
    c.txt(120, 478, "算力", 15, MUTED, a=s)
    c.txt(380, 478, "O(n²d)", 20, AMBER, bold=True, a=s)
    c.box(650, 416, 1210, 592, PANEL, CYAN, r=12, a=s)
    c.txt(676, 446, "优势与长文本方案", 19, CYAN, bold=True, a=s)
    c.txt(676, 484, "优势：全序列并行计算，无需逐步循环", 17, TEXT, a=s)
    c.txt(676, 520, "长文本：稀疏注意力、线性注意力、分块计算", 17, TEXT, a=s)
    c.txt(676, 556, "核心结论：注意力 = 可学习的内容寻址", 17, GREEN, bold=True, a=s)


def draw_scene(c, sb_scene, scene, t, cues):
    DRAWERS = {
        "S1": draw_s1, "S2": draw_s2, "S3": draw_s3, "S4": draw_s4, "S5": draw_s5,
        "S6": draw_s6, "S7": draw_s7, "S8": draw_s8, "S9": draw_s9, "S10": draw_s10,
    }
    DRAWERS[sb_scene["id"]](c, sb_scene, t, cues)


def build_cues(sb_scene, scene):
    return [dict(phrase=cu["phrase"], at=cu.get("at", "start"),
                 time=resolve_cue(scene, cu["phrase"], cu.get("at", "start"), cu.get("offset", 0.0)),
                 visual=cu.get("visual", ""), dwell_min=cu.get("dwell_min", sb_scene.get("dwell_min", 1.5)))
            for cu in sb_scene.get("cues", [])]


class Lesson:
    def __init__(self, directory):
        self.dir = Path(directory)
        self.sb = json.loads((self.dir / "storyboard.json").read_text(encoding="utf-8"))
        self.tl = json.loads((self.dir / "timeline.json").read_text(encoding="utf-8"))
        script = self.dir / "script.txt"
        lines = ([ln.strip() for ln in script.read_text(encoding="utf-8-sig").splitlines()
                  if ln.strip()] if script.exists() else [])
        for i, scene in enumerate(self.tl["scenes"]):
            scene["text"] = lines[i] if i < len(lines) else ""
        self.w = self.sb.get("width", 1280)
        self.h = self.sb.get("height", 720)
        self.fps = self.sb.get("fps", 30)
        self.crossfade = self.sb.get("crossfade", 0.25)
        self.cues = [build_cues(ss, ts) for ss, ts in zip(self.sb["scenes"], self.tl["scenes"])]

    def scene_at(self, t):
        for i, s in enumerate(self.tl["scenes"]):
            if t < s["end"] or i == len(self.tl["scenes"]) - 1:
                return i
        return len(self.tl["scenes"]) - 1

    def render_scene(self, idx, t):
        c = Canvas(self.w, self.h)
        draw_scene(c, self.sb["scenes"][idx], self.tl["scenes"][idx], t, self.cues[idx])
        chrome(c, idx, len(self.tl["scenes"]), self.sb, self.tl["scenes"][idx], t)
        return c.finish()

    def render_frame(self, t):
        idx = self.scene_at(t)
        cur = self.render_scene(idx, t)
        s = self.tl["scenes"][idx]
        dt = t - s["start"]
        if idx > 0 and self.crossfade > 0 and dt < self.crossfade:
            # Dip through background: avoids double-text ghosting between text-heavy scenes
            bg = Image.new("RGB", (self.w, self.h), hexrgb(BG))
            half = self.crossfade / 2
            if dt < half:
                prev = self.render_scene(idx - 1, s["start"] - 1.0 / self.fps)
                return Image.blend(prev, bg, smooth(dt / half))
            return Image.blend(bg, cur, smooth((dt - half) / half))
        return cur


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dir", type=Path, default=Path.cwd())
    ap.add_argument("--out", default="lesson.mp4")
    ap.add_argument("--preview", nargs=2, type=float, metavar=("START", "END"))
    args = ap.parse_args()

    lesson = Lesson(args.dir)
    start, end = args.preview if args.preview else (0.0, lesson.tl["seconds"])
    out = args.dir / (f"preview_{start:.0f}_{end:.0f}.mp4" if args.preview else args.out)
    nframes = int(round((end - start) * lesson.fps))
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{lesson.w}x{lesson.h}", "-r", str(lesson.fps), "-i", "-"]
    narration = args.dir / "narration.wav"
    if not args.preview and narration.exists():
        cmd += ["-i", str(narration), "-map", "0:v:0", "-map", "1:a:0", "-c:a", "aac", "-b:a", "192k"]
    cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", "-t", f"{end - start:.3f}", str(out)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    assert proc.stdin is not None
    try:
        for i in range(nframes):
            proc.stdin.write(lesson.render_frame(start + i / lesson.fps).tobytes())
    finally:
        proc.stdin.close()
    code = proc.wait()
    if code != 0:
        raise RuntimeError(f"ffmpeg failed with exit code {code}")
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
