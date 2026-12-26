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


def draw_scene(c, sb_scene, scene, t, cues):
    """Override with real scene drawings. Cues is a list of {phrase, at, time, visual}."""
    c.txt(56, 116, f"{sb_scene['id']} · {sb_scene['name']}", 38, TEXT, bold=True)
    c.txt(56, 158, sb_scene.get("intent", ""), 19, MUTED)
    for i, cue in enumerate(cues):
        a = fade(t, cue["time"], 0.4)
        y = 230 + i * 64
        c.box(80, y, 1180, y + 52, PANEL, CYAN, r=10, a=a)
        c.txt(104, y + 26, f"{cue['phrase']}  →  {cue.get('visual', '')}", 21, TEXT, a=a)
        c.txt(1156, y + 26, f"{cue['time']:.2f}s", 16, MUTED, anchor="rm", a=a)
    c.txt(80, 560, "替换 draw_scene() 可实现具体分镜；字幕与转场已由模板处理。", 18, MUTED)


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
