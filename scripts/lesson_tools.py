"""Portable helpers for narration, timing, storyboard validation, and frame review (Python 3.8+).

Subcommands:
  tts        Synthesize one WAV per script line through an OpenAI-compatible speech endpoint
  tts-local  Synthesize one WAV per script line via local macOS `say` (offline fallback)
  timeline   Measure ordered clips and emit the canonical scene timeline (optionally mixed WAV)
  check      Validate storyboard.json against the timeline and script (Gate A / Gate B contract)
  review     Extract PNG frames from the rendered MP4 at storyboard or explicit timestamps
"""
import argparse
import hashlib
import json
import math
import os
import platform
import subprocess
import sys
import wave
from array import array
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.request import Request, urlopen

SAMPLE_RATE = 44100


def duration(path):
    result = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries",
                                      "format=duration", "-of", "csv=p=0", str(path)])
    seconds = float(result)
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError(f"Invalid duration: {path}")
    return seconds


def load_pcm16(path, sample_rate=SAMPLE_RATE):
    """Read any decodable audio as 16-bit mono PCM at the target rate."""
    with TemporaryDirectory() as tmp:
        wav = Path(tmp) / "clip.wav"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(path),
                        "-ac", "1", "-ar", str(sample_rate), "-c:a", "pcm_s16le",
                        str(wav)], check=True)
        with wave.open(str(wav), "rb") as f:
            return array("h", f.readframes(f.getnframes()))


def build_timeline(clips, lead=0.35, pause=0.35, tail=1.20):
    """Single authoritative timeline: lead before first speech, pause between, tail after last."""
    if not clips:
        raise ValueError("Supply ordered audio clips or a manifest")
    if min(lead, pause, tail) < 0 or not all(math.isfinite(x) for x in (lead, pause, tail)):
        raise ValueError("lead / pause / tail must be finite and nonnegative")
    scenes, cursor = [], 0.0
    for index, path in enumerate(clips):
        clip = Path(path)
        start = cursor
        speech_start = start + (lead if index == 0 else 0.0)
        dur = duration(clip)
        speech_end = speech_start + dur
        end = speech_end + (pause if index + 1 < len(clips) else tail)
        scenes.append(dict(index=index + 1, clip=clip.as_posix(),
                           start=round(start, 3), speech_start=round(speech_start, 3),
                           speech_end=round(speech_end, 3), end=round(end, 3),
                           duration=round(dur, 3)))
        cursor = end
    return dict(seconds=round(cursor, 3), lead=lead, pause=pause, tail=tail, scenes=scenes)


def write_mix(timeline, out, sample_rate=SAMPLE_RATE):
    """Assemble all clips into one narration WAV aligned to the timeline."""
    total_samples = int(round(timeline["seconds"] * sample_rate))
    mix = array("h", [0]) * total_samples
    for scene in timeline["scenes"]:
        pcm = load_pcm16(scene["clip"], sample_rate)
        offset = int(round(scene["speech_start"] * sample_rate))
        end = min(total_samples, offset + len(pcm))
        mix[offset:end] = pcm[:end - offset]
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(sample_rate)
        f.writeframes(mix.tobytes())


def resolve_cue(scene, phrase, at="start", offset=0.0):
    """Estimate phrase timing proportionally within its scene's speech span."""
    if at not in ("start", "end"):
        raise ValueError(f"Invalid cue position: {at}")
    text = scene.get("text", "")
    pos = text.find(phrase)
    if pos < 0:
        return scene["speech_start"] + offset
    frac = (pos + (len(phrase) if at == "end" else 0)) / max(1, len(text))
    return round(scene["speech_start"] + frac * scene["duration"] + offset, 3)


def clips_from_args(args):
    if args.manifest:
        if args.clips:
            raise ValueError("Supply a manifest or ordered clip paths, not both")
        return json.loads(args.manifest.read_text(encoding="utf-8-sig"))
    return args.clips


def synthesize(args):
    lines = [line.strip() for line in args.script.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    if not lines:
        raise ValueError("Empty narration script")
    args.output.mkdir(parents=True, exist_ok=True)
    clips = []
    for line in lines:
        body = json.dumps(dict(input=line, voice=args.voice, language="Chinese",
                               instructions=args.style, response_format="wav")).encode()
        key = hashlib.sha256(args.endpoint.encode() + b"\0" + body).hexdigest()
        clip = args.output / (key + ".wav")
        if not clip.exists():
            headers = {"Content-Type": "application/json"}
            if os.environ.get("TTS_TOKEN"):
                headers["Authorization"] = "Bearer " + os.environ["TTS_TOKEN"]
            request = Request(args.endpoint, data=body, headers=headers)
            try:
                with urlopen(request, timeout=300) as response:
                    data = response.read()
            except Exception as exc:
                raise RuntimeError(f"TTS request failed for {line[:24]!r}: {exc}") from exc
            with NamedTemporaryFile(dir=args.output, suffix=".wav", delete=False) as file:
                temp = Path(file.name)
            try:
                temp.write_bytes(data)
                subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-i", str(temp),
                                "-map", "0:a:0", "-f", "null", "-"], check=True)
                if duration(temp) <= 0:
                    raise ValueError("Empty WAV")
                temp.replace(clip)
            finally:
                if temp.exists():
                    temp.unlink()
        clips.append(str(clip.resolve()))
    manifest = json.dumps(clips, indent=2)
    if args.manifest_out:
        args.manifest_out.write_text(manifest, encoding="utf-8")
    else:
        print(manifest)


def synthesize_local(args):
    """Offline macOS fallback: `say` -> WAV clips -> canonical timeline."""
    if platform.system() != "Darwin":
        raise RuntimeError("tts-local requires macOS `say`; use `tts` with a speech endpoint instead")
    lines = [line.strip() for line in args.script.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    if not lines:
        raise ValueError("Empty narration script")
    args.output.mkdir(parents=True, exist_ok=True)
    clips = []
    for idx, line in enumerate(lines):
        wav = args.output / f"scene_{idx + 1:02d}.wav"
        if not wav.exists():
            txt = args.output / f"scene_{idx + 1:02d}.txt"
            aiff = args.output / f"scene_{idx + 1:02d}.aiff"
            txt.write_text(line, encoding="utf-8")
            subprocess.run(["say", "-v", args.voice, "-r", str(args.rate),
                            "-o", str(aiff), "-f", str(txt)], check=True)
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(aiff),
                            "-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le",
                            str(wav)], check=True)
            aiff.unlink()
            txt.unlink()
        clips.append(wav)
    return finish_timeline(clips, args)


def finish_timeline(clips, args):
    result = build_timeline(clips, args.lead, args.pause, args.tail)
    script = getattr(args, "script", None)
    if script and script.exists():
        lines = [ln.strip() for ln in script.read_text(encoding="utf-8-sig").splitlines() if ln.strip()]
        for scene, line in zip(result["scenes"], lines):
            scene["text"] = line
    if args.manifest_out:
        args.manifest_out.write_text(json.dumps([s["clip"] for s in result["scenes"]],
                                                indent=2), encoding="utf-8")
    if args.out:
        args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.mix:
        write_mix(result, args.mix)
    return result


def timeline(args):
    clips = clips_from_args(args)
    result = finish_timeline(clips, args)
    print(json.dumps(result, ensure_ascii=False, indent=2))


def check(args):
    """Gate A/B: verify storyboard contract against timeline and script."""
    sb = json.loads(args.storyboard.read_text(encoding="utf-8-sig"))
    tl = json.loads(args.timeline.read_text(encoding="utf-8-sig"))
    script_path = args.script or (args.storyboard.parent / "script.txt")
    lines = ([ln.strip() for ln in script_path.read_text(encoding="utf-8-sig").splitlines()
              if ln.strip()] if script_path.exists() else [])

    errors, warnings, cues = [], [], []
    if not lines:
        errors.append(f"narration script not found at {script_path}; pass --script explicitly")
    sb_scenes = sb.get("scenes", [])
    tl_scenes = tl["scenes"]
    if len(sb_scenes) != len(tl_scenes):
        errors.append(f"scene count mismatch: storyboard {len(sb_scenes)} vs timeline {len(tl_scenes)}")
    for i, ss in enumerate(sb_scenes):
        sid = ss.get("id", f"S{i + 1}")
        if i >= len(tl_scenes):
            break
        ts = tl_scenes[i]
        ts["text"] = lines[i] if i < len(lines) else ""
        for field in ("name", "intent", "final_state", "cues"):
            if not ss.get(field):
                errors.append(f"{sid}: missing required field '{field}'")
        for j, cue in enumerate(ss.get("cues", [])):
            phrase = cue.get("phrase", "")
            at = cue.get("at", "start")
            dwell_min = cue.get("dwell_min", sb.get("dwell_min", 1.5))
            if at not in ("start", "end"):
                errors.append(f"{sid} cue {j}: at must be 'start' or 'end'")
                continue
            if ts["text"] and phrase and phrase not in ts["text"]:
                errors.append(f"{sid} cue {j}: phrase {phrase!r} not in narration")
            t = resolve_cue(ts, phrase, at, cue.get("offset", 0.0))
            dwell = round(ts["end"] - t, 3)
            cues.append(dict(scene=sid, phrase=phrase, at=at, time=t, dwell=dwell))
            if dwell < dwell_min:
                errors.append(f"{sid} cue {j} ({phrase}): dwell {dwell}s < {dwell_min}s")
        for ts_mark in ss.get("review_at", []):
            if not (ts["start"] <= ts_mark <= ts["end"]):
                errors.append(f"{sid}: review_at {ts_mark}s outside scene [{ts['start']}, {ts['end']}]")
        if ss.get("evidence") is None and any(ch.isdigit() or "通过" in ts["text"] for ch in ts["text"]):
            warnings.append(f"{sid}: quantitative narration without explicit evidence entries")

    report = dict(ok=not errors, errors=errors, warnings=warnings, cues=cues)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if errors:
        sys.exit(1)


def review(args):
    times = args.times
    if not times and args.storyboard:
        sb = json.loads(args.storyboard.read_text(encoding="utf-8-sig"))
        times = sorted(t for s in sb.get("scenes", []) for t in s.get("review_at", []))
    if not times:
        raise ValueError("Supply timestamps or --storyboard with review_at")
    end = duration(args.video)
    args.output.mkdir(parents=True, exist_ok=True)
    for index, ts in enumerate(times):
        if not 0 <= ts < end:
            raise ValueError(f"Timestamp outside video: {ts}")
        path = args.output / f"frame-{index:03}-{ts:.3f}.png"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(ts), "-i", str(args.video),
                        "-frames:v", "1", "-update", "1", str(path)], check=True)
        if not path.exists() or not path.stat().st_size:
            raise ValueError(f"No video frame at {ts}")
        print(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    def timing_options(p, with_script=False):
        p.add_argument("--lead", type=float, default=0.35)
        p.add_argument("--pause", type=float, default=0.35)
        p.add_argument("--tail", type=float, default=1.20)
        p.add_argument("--manifest-out", type=Path)
        p.add_argument("--out", type=Path, help="Write canonical timeline JSON")
        p.add_argument("--mix", type=Path, help="Write one aligned narration WAV")
        if with_script:
            p.add_argument("script", type=Path)

    tts = commands.add_parser("tts", help="Synthesize via OpenAI-compatible speech endpoint")
    tts.add_argument("script", type=Path)
    tts.add_argument("output", type=Path)
    tts.add_argument("--manifest", dest="manifest_out", type=Path)
    tts.add_argument("--endpoint", required=True)
    tts.add_argument("--voice", default="vivian")
    tts.add_argument("--style", default="自然亲切的中文科普讲解，短句清晰，语速适中。")
    tts.set_defaults(run=synthesize)

    local = commands.add_parser("tts-local", help="Offline macOS `say` fallback")
    local.add_argument("script", type=Path)
    local.add_argument("output", type=Path)
    local.add_argument("--voice", default="Tingting")
    local.add_argument("--rate", type=int, default=180)
    timing_options(local)
    local.set_defaults(run=lambda a: print(json.dumps(synthesize_local(a), ensure_ascii=False, indent=2)))

    timing = commands.add_parser("timeline", help="Measure ordered clips in playback order")
    timing.add_argument("clips", nargs="*")
    timing.add_argument("--manifest", type=Path)
    timing_options(timing)
    timing.set_defaults(run=timeline)

    validator = commands.add_parser("check", help="Validate storyboard against timeline")
    validator.add_argument("storyboard", type=Path)
    validator.add_argument("timeline", type=Path)
    validator.add_argument("--script", type=Path)
    validator.set_defaults(run=check)

    frames = commands.add_parser("review", help="Extract actual video frames at seconds")
    frames.add_argument("video", type=Path)
    frames.add_argument("output", type=Path)
    frames.add_argument("times", type=float, nargs="*")
    frames.add_argument("--storyboard", type=Path)
    frames.set_defaults(run=review)

    args = parser.parse_args()
    args.run(args)


if __name__ == "__main__":
    main()
