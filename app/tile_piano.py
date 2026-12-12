"""Render the notes of a studio-score/v1 directly, without arranging or transposing."""
from __future__ import annotations

import hashlib
import importlib.util
import math
import os
from pathlib import Path
import shutil
import struct
import subprocess
from tempfile import TemporaryDirectory

import numpy as np


RATE = 44100
MAX_SECONDS = 600
RELEASE = round(.45 * RATE)
_SHA256 = "82475b91a76de15cb28a104707d3247ba932e228bada3f47bba63c6b31aaf7a1"


def _soundfont() -> bytes | None:
    """Only the exact TimGM6mb shipped with pretty_midi 0.2.10 has the layout below."""
    paths = []
    folder = os.getenv("SHEETSAGE2_LOCAL_DIR", "").strip()
    if folder:
        venv = Path(__file__).resolve().parents[1] / folder / ".venv"
        paths.append(venv / "Lib/site-packages/pretty_midi/TimGM6mb.sf2")
        paths.extend(venv.glob("lib/python*/site-packages/pretty_midi/TimGM6mb.sf2"))
    spec = importlib.util.find_spec("pretty_midi")
    if spec and spec.origin:
        paths.append(Path(spec.origin).with_name("TimGM6mb.sf2"))
    for path in paths:
        try:
            if path.stat().st_size != 5994284:
                continue
            data = path.read_bytes()
        except OSError:
            continue
        if hashlib.sha256(data).hexdigest() == _SHA256:
            return data
    return None


def _piano_samples(data: bytes) -> dict:
    # Piano 1 (bank 0, program 0). Each zone has an upper key, sample index,
    # overriding root key and fine tuning in cents. The raw shdr root is unused.
    zones = [(38, 47, 63, -15), (44, 46, 68, 38), (51, 45, 73, -28),
             (57, 44, 74, 7), (64, 43, 80, 41), (69, 42, 83, -48),
             (80, 41, 87, 35), (86, 40, 98, 35), (108, 39, 104, 35)]
    samples = {}
    low = 21
    for high, index, root, cents in zones:
        offset = data.index(b"shdr") + 8 + 46 * index + 20
        start, end, left, right, hz = struct.unpack_from("<5I", data, offset)
        pcm = np.frombuffer(data, "<i2", end-start, data.index(b"smpl")+8+start*2)
        pcm = pcm / np.std(pcm[:1000].astype(float))
        for key in range(low, high+1):
            speed = hz * 2 ** ((key-root+cents/100) / 12)
            samples[key] = (pcm, speed, left-start, right-start)
        low = high+1
    return samples


def _tone(samples: dict, key: int, t: np.ndarray) -> np.ndarray:
    if key in samples:
        pcm, speed, left, right = samples[key]
        pos = t * speed
        loop = pos >= right
        pos[loop] = left + (pos[loop]-left) % (right-left)
        tone = np.interp(pos, np.arange(pcm.size), pcm)
        return tone * np.exp(-1.65 * np.maximum(0, t-left/speed))

    # A lightly inharmonic string with faster damping of the high partials.
    freq = 440 * 2 ** ((key-69) / 12)
    tone = np.zeros_like(t)
    for n, gain in enumerate((1, .52, .27, .15, .085, .05, .03, .018), 1):
        partial = freq * n * math.sqrt(1 + .00015 * (n*n-1))
        if partial >= RATE / 2:
            break
        decay = .7 + .0015 * freq + .45 * (n-1)
        tone += gain * np.sin(2 * np.pi * partial * t) * np.exp(-decay * t)
    return tone * (1 - np.exp(-800 * t))


def _mix(score: dict) -> np.ndarray:
    notes = score.get("notes", [])
    bpm = float(score["bpm"])
    if (score.get("schema") != "studio-score/v1" or not notes or len(notes) > 20000
            or not math.isfinite(bpm) or bpm <= 0):
        raise ValueError("没有可播放的原谱音符，或乐谱格式、速度、音符数量有误。")

    def frame(beat):
        seconds = float(beat) * 60 / bpm
        if not 0 <= seconds <= MAX_SECONDS:
            raise ValueError("钢琴试听支持最长 10 分钟的乐谱，请截取较短片段。")
        return round(seconds * RATE)

    total = max((frame(m["end"]) for m in score.get("measures", [])), default=0)
    events = []
    for note in notes:
        key = note["midi"]
        start = frame(note["beat"])
        stop = frame(float(note["beat"]) + float(note["length"]))
        if not isinstance(key, int) or not 0 <= key <= 127 or stop <= start:
            raise ValueError("原谱音高或时值无效。")
        events.append((start, stop, key, .65 if note.get("hand") == 1 else 1.0))
        total = max(total, stop + RELEASE)
    if sum(stop-start for start, stop, _, _ in events) > 12 * MAX_SECONDS * RATE:
        raise ValueError("原谱叠加音符过多，请截取较短片段。")

    bank = _soundfont()
    samples = _piano_samples(bank) if bank else {}
    mix = np.zeros(total, dtype=np.float32)
    for start, stop, key, gain in events:
        # Limit scratch space even for a single sustained note spanning the piece.
        for lo in range(start, stop+RELEASE, 2*RATE):
            hi = min(lo+2*RATE, stop+RELEASE)
            t = np.arange(lo-start, hi-start) / RATE
            env = np.exp(-np.maximum(0, t-(stop-start)/RATE) / .063)
            mix[lo:hi] += gain * env * _tone(samples, key, t)
    peak = max(abs(mix.min()), abs(mix.max()))
    if peak:
        mix *= .8 / peak
    return mix


def render_piano(score: dict, destination: Path) -> None:
    """Write a lossless piano rendition, publishing the file only after encoding succeeds."""
    ffmpeg = shutil.which(os.getenv("FFMPEG_PATH", "").strip() or "ffmpeg")
    if not ffmpeg:
        raise RuntimeError("未找到 FFmpeg，请安装或配置 FFMPEG_PATH。")
    mix = _mix(score)
    with TemporaryDirectory(dir=destination.parent) as tmp:
        output = Path(tmp) / "piano.flac"
        try:
            subprocess.run(
                [ffmpeg, "-nostdin", "-loglevel", "error", "-f", "f32le", "-ar", str(RATE),
                 "-ac", "1", "-i", "pipe:0", "-c:a", "flac", "-sample_fmt", "s16", str(output)],
                input=mix.astype("<f4", copy=False).tobytes(), check=True, timeout=120,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            output.replace(destination)
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError("钢琴音频编码失败，请检查 FFmpeg 和输出目录。") from exc
