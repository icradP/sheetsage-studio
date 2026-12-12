from __future__ import annotations

import gc
import importlib.util
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
from typing import Any

import numpy as np

from .config import ConfigStore
from .models import ChordSpan, LeadSheetDoc, SymbolicNote
from .parsers import merge_sheetsage2_result, synthesize_abc_from_doc
from .theory import (
    FLAT_PREF_TONICS,
    QUALITY_DISPLAY,
    QUALITY_INTERVALS,
    build_bars,
    estimate_key_from_notes,
    infer_default_sections,
    pc_name,
)


def find_ffmpeg(override: str = "") -> str | None:
    candidates: list[str | None] = [override.strip() if override else None]
    if sys.platform == "win32":
        candidates.extend([shutil.which("ffmpeg.exe"), shutil.which("ffmpeg")])
    else:
        candidates.extend(["/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg", shutil.which("ffmpeg")])
    for cand in candidates:
        if cand and os.path.isfile(cand) and (sys.platform == "win32" or os.access(cand, os.X_OK)):
            return cand
    return None


class EngineManager:
    """Manages SheetSage2 model lifecycle across Windows CUDA (RTX 5070 Ti), Apple MPS, and CPU."""

    def __init__(self, root_dir: Path, cache_dir: Path, config_store: ConfigStore):
        self.root_dir = root_dir
        self.cache_dir = cache_dir
        self.config_store = config_store
        self.hf_home = Path(os.environ.get("HF_HOME", str(cache_dir / "huggingface")))
        self._lock = threading.Lock()
        self._model = None
        self._device: str | None = None
        self._loaded_model_path: str | None = None
        self._setup_thread: threading.Thread | None = None
        self._setup_state: dict[str, Any] = {
            "running": False,
            "step": "idle",
            "logs": [],
            "error": None,
            "finished_at": None,
        }

    def _has_pkg(self, name: str) -> bool:
        return importlib.util.find_spec(name) is not None

    def _model_path(self) -> str:
        return (os.getenv("TILE_SHEET_DIR", "").strip()
                or self.config_store.get().sheetsage2_model_path.strip() or "m-a-p/SheetSage2")

    def _local_runner(self) -> tuple[Path, Path] | None:
        """Use an explicitly configured, isolated CUDA environment with local MERT weights."""
        folder = os.getenv("SHEETSAGE2_LOCAL_DIR", "").strip()
        cfg = self.config_store.get()
        if not folder or cfg.sheetsage2_device not in ("auto", "cuda") or cfg.sheetsage2_dtype not in ("auto", "bf16"):
            return None
        root = (self.root_dir / folder).resolve()
        sheet = Path(os.getenv("TILE_SHEET_DIR") or root / "models/sheet").resolve()
        mert = Path(os.getenv("TILE_MERT_DIR") or root / "models/mert").resolve()
        if (self.root_dir / self._model_path()).resolve() != sheet:
            return None
        python = root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        script = root / "run_transcribe.py"
        if all(p.is_file() for p in (python, script, sheet / "model.safetensors",
                                     mert / "model.safetensors")):
            return python, script
        return None

    def weights_cached(self) -> bool:
        mp = self._model_path()
        local_p = Path(mp)
        if local_p.exists() and local_p.is_dir():
            return any(local_p.rglob("*.safetensors")) or (local_p / "config.json").exists()
        repo_slug = "models--" + mp.replace("/", "--")
        hub_dir = self.hf_home / "hub" / repo_slug / "snapshots"
        if not hub_dir.exists():
            return False
        return any(p.is_file() for p in hub_dir.rglob("*.safetensors"))

    def hardware_info(self) -> dict[str, Any]:
        info: dict[str, Any] = {
            "platform": sys.platform,
            "device": "cpu",
            "gpu_name": None,
            "vram_gb": None,
        }
        if not self._has_pkg("torch"):
            info["device"] = "cuda (待安装 PyTorch)" if sys.platform == "win32" else ("mps (待安装 PyTorch)" if sys.platform == "darwin" else "cpu")
            return info
        try:
            import torch

            if torch.cuda.is_available():
                props = torch.cuda.get_device_properties(0)
                info["device"] = "cuda"
                info["gpu_name"] = props.name
                info["vram_gb"] = round(props.total_memory / (1024**3), 1)
                return info
            if hasattr(torch.backends, "mps") and torch.backends.mps.is_available():
                info["device"] = "mps"
                info["gpu_name"] = "Apple Silicon MPS"
                return info
        except Exception:
            pass
        return info

    def status(self) -> dict[str, Any]:
        cfg = self.config_store.get()
        isolated = self._local_runner() is not None
        deps_ready = isolated or all(self._has_pkg(p) for p in ("torch", "transformers", "torchaudio", "huggingface_hub"))
        cached = isolated or self.weights_cached()
        ffmpeg_bin = find_ffmpeg(cfg.ffmpeg_path)
        hw = self.hardware_info()
        return {
            "model_id": self._model_path(),
            "deps_installed": deps_ready,
            "weights_cached": cached,
            "model_loaded": self._model is not None,
            "device": "cuda · 独立环境" if isolated else self._device or hw["device"],
            "isolated": isolated,
            "gpu_name": hw["gpu_name"],
            "vram_gb": hw["vram_gb"],
            "platform": hw["platform"],
            "dtype_setting": cfg.sheetsage2_dtype,
            "auto_unload_between_stages": cfg.auto_unload_between_stages,
            "ffmpeg_available": ffmpeg_bin is not None,
            "ffmpeg_path": ffmpeg_bin,
            "hf_home": str(self.hf_home),
            "setup": {
                "running": self._setup_state["running"],
                "step": self._setup_state["step"],
                "logs": self._setup_state["logs"][-40:],
                "error": self._setup_state["error"],
                "finished_at": self._setup_state["finished_at"],
            },
        }

    def start_background_setup(self, download_weights: bool = True) -> dict[str, Any]:
        if self._setup_state["running"]:
            return self.status()

        def worker():
            self._setup_state["running"] = True
            self._setup_state["error"] = None
            self._setup_state["logs"] = ["开始检查并安装 SheetSage2 推理依赖..."]
            self._setup_state["step"] = "installing_deps"
            try:
                if sys.platform == "win32":
                    cmd = [
                        "powershell",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        str(self.root_dir / "scripts" / "win_setup.ps1"),
                        "-WithSheetSage2",
                    ]
                    if download_weights:
                        cmd.append("-DownloadModel")
                else:
                    cmd = [str(self.root_dir / "scripts" / "local.sh"), "setup-ai"]
                    if download_weights:
                        cmd.append("--download")

                proc = subprocess.Popen(
                    cmd,
                    cwd=self.root_dir,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                )
                assert proc.stdout is not None
                for line in proc.stdout:
                    clean = line.rstrip()
                    if clean:
                        self._setup_state["logs"].append(clean)
                        if "预下载" in clean or "Download" in clean:
                            self._setup_state["step"] = "downloading_weights"
                code = proc.wait()
                if code != 0:
                    raise RuntimeError(f"安装脚本退出码 {code}")
                self._setup_state["step"] = "done"
                self._setup_state["logs"].append("SheetSage2 推理环境已准备就绪。")
            except Exception as exc:
                self._setup_state["step"] = "failed"
                self._setup_state["error"] = str(exc)
                self._setup_state["logs"].append(f"错误：{exc}")
            finally:
                self._setup_state["running"] = False
                self._setup_state["finished_at"] = time.strftime("%H:%M:%S")

        self._setup_thread = threading.Thread(target=worker, daemon=True)
        self._setup_thread.start()
        return self.status()

    def _resolve_device_and_dtype(self, force_device: str | None = None) -> tuple[str, str]:
        import torch

        cfg = self.config_store.get()
        req_dev = (force_device or cfg.sheetsage2_device or "auto").lower()
        if req_dev == "auto":
            if torch.cuda.is_available():
                device = "cuda"
            elif hasattr(torch.backends, "mps") and torch.backends.mps.is_available():
                device = "mps"
            else:
                device = "cpu"
        else:
            device = req_dev

        req_dtype = (cfg.sheetsage2_dtype or "auto").lower()
        if req_dtype == "auto":
            dtype = "bf16" if device == "cuda" else "fp32"
        else:
            dtype = req_dtype
        return device, dtype

    def load_model(self, force_device: str | None = None):
        with self._lock:
            target_path = self._model_path()
            if (
                self._model is not None
                and self._loaded_model_path == target_path
                and (force_device is None or self._device == force_device)
            ):
                return self._model, self._device

            if not all(self._has_pkg(p) for p in ("torch", "transformers")):
                raise RuntimeError(
                    "尚未安装 SheetSage2 推理依赖。Windows 5070 Ti 请运行 scripts\\win_setup.ps1 -WithSheetSage2 -DownloadModel，"
                    "或先切换为「本地快速 DSP 预检」体验。"
                )

            os.environ["HF_HOME"] = str(self.hf_home)
            ff = find_ffmpeg(self.config_store.get().ffmpeg_path)
            if ff:
                ff_dir = str(Path(ff).parent)
                sep = ";" if sys.platform == "win32" else ":"
                if ff_dir not in os.environ.get("PATH", ""):
                    os.environ["PATH"] = f"{ff_dir}{sep}{os.environ.get('PATH', '')}"

            from transformers import AutoModel

            device, _ = self._resolve_device_and_dtype(force_device)
            model = AutoModel.from_pretrained(target_path, trust_remote_code=True).eval()
            model = model.to(device)
            self._model = model
            self._device = device
            self._loaded_model_path = target_path
            return self._model, self._device

    def unload_model(self) -> dict[str, Any]:
        with self._lock:
            self._model = None
            self._device = None
            self._loaded_model_path = None
            gc.collect()
            if self._has_pkg("torch"):
                try:
                    import torch

                    if torch.cuda.is_available():
                        torch.cuda.empty_cache()
                        if hasattr(torch.cuda, "ipc_collect"):
                            torch.cuda.ipc_collect()
                    if hasattr(torch, "mps") and hasattr(torch.mps, "empty_cache"):
                        torch.mps.empty_cache()
                except Exception:
                    pass
        return self.status()

    def transcribe_sheetsage2(
        self,
        audio_path: Path,
        job_dir: Path,
        title_hint: str = "",
        melody_only: bool = False,
    ) -> LeadSheetDoc:
        out_dir = job_dir / "sheetsage2_out"
        out_dir.mkdir(parents=True, exist_ok=True)
        runner = self._local_runner()
        if runner:
            python, script = runner
            cmd = [str(python), str(script), str(audio_path.resolve()), str(out_dir.resolve())]
            if melody_only:
                cmd.append("--melody-only")
            with self._lock, (out_dir / "run.log").open("wb") as log:
                proc = subprocess.run(
                    cmd, cwd=script.parent, env=dict(os.environ, PYTHONUTF8="1", HF_HUB_OFFLINE="1",
                                                     HF_HOME=str(self.hf_home.resolve())),
                    stdout=log, stderr=subprocess.STDOUT, timeout=600,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            if proc.returncode:
                raise RuntimeError("本地 SheetSage2 运行失败，详见任务目录下的 sheetsage2_out/run.log")
            doc = merge_sheetsage2_result({}, out_dir, title_hint=title_hint)
            doc.engine_used = "SheetSage2 (CUDA/bf16)"
            return doc
        model, device = self.load_model()
        _, dtype = self._resolve_device_and_dtype(device)

        try:
            result = model.transcribe(
                str(audio_path),
                output_dir=str(out_dir),
                dtype=dtype,
                melody_only=melody_only,
            )
        except Exception as exc:
            if device == "mps":
                self.unload_model()
                model, device = self.load_model(force_device="cpu")
                result = model.transcribe(
                    str(audio_path),
                    output_dir=str(out_dir),
                    dtype="fp32",
                    melody_only=melody_only,
                )
            else:
                raise exc

        doc = merge_sheetsage2_result(result, out_dir, title_hint=title_hint)
        doc.engine_used = f"SheetSage2 ({device.upper()}/{dtype})"
        return doc


# --- Lightweight Local FFmpeg + NumPy Polyphonic Chroma & Melody DSP Analyzer ---

def decode_audio_ffmpeg(audio_path: Path, sample_rate: int = 22050, max_seconds: float = 300.0, ffmpeg_override: str = "") -> np.ndarray:
    ffmpeg_bin = find_ffmpeg(ffmpeg_override)
    if not ffmpeg_bin:
        raise RuntimeError("未检测到 ffmpeg，请安装或在配置中指定 ffmpeg 路径")
    cmd = [
        ffmpeg_bin,
        "-v",
        "error",
        "-i",
        str(audio_path),
        "-t",
        str(max_seconds),
        "-ac",
        "1",
        "-ar",
        str(sample_rate),
        "-f",
        "f32le",
        "pipe:1",
    ]
    raw = subprocess.check_output(cmd)
    samples = np.frombuffer(raw, dtype=np.float32).copy()
    if samples.size < sample_rate // 4:
        raise ValueError("音频过短或未能解码出有效波形")
    peak = float(np.max(np.abs(samples)))
    if peak > 1e-6:
        samples /= peak
    return samples


def transcribe_audio_local_dsp(audio_path: Path, title_hint: str = "", ffmpeg_override: str = "") -> LeadSheetDoc:
    """Zero-model-download local DSP lead-sheet extractor (BPM + harmonic chroma chords + HPS melody)."""
    sr = 22050
    samples = decode_audio_ffmpeg(audio_path, sample_rate=sr, ffmpeg_override=ffmpeg_override)
    duration_sec = float(samples.size) / sr

    n_fft = 2048
    hop = 512
    frame_sec = hop / sr
    n_frames = max(1, 1 + (samples.size - n_fft) // hop)
    if samples.size < n_fft:
        samples = np.pad(samples, (0, n_fft - samples.size))
        n_frames = 1

    window = np.hanning(n_fft).astype(np.float32)
    strides = (samples.strides[0] * hop, samples.strides[0])
    framed = np.lib.stride_tricks.as_strided(samples, shape=(n_frames, n_fft), strides=strides) * window
    mag = np.abs(np.fft.rfft(framed, axis=1)).astype(np.float32)
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / sr)

    log_mag = np.log1p(mag * 18.0)
    diff = np.maximum(0.0, log_mag[1:] - log_mag[:-1])
    onset_env = np.concatenate([[0.0], np.mean(diff, axis=1)])
    if onset_env.size > 8:
        env_norm = onset_env - np.mean(onset_env)
        ac = np.correlate(env_norm, env_norm, mode="full")[env_norm.size - 1 :]
        best_bpm = 112.0
        best_score = -1.0
        for cand_bpm in range(72, 162):
            lag = int(round((60.0 / cand_bpm) / frame_sec))
            if 2 <= lag < ac.size:
                prior = math.exp(-0.5 * ((cand_bpm - 112.0) / 38.0) ** 2)
                sc = float(ac[lag]) * prior
                if lag * 2 < ac.size:
                    sc += 0.35 * float(ac[lag * 2]) * prior
                if sc > best_score:
                    best_score = sc
                    best_bpm = float(cand_bpm)
        bpm = best_bpm
    else:
        bpm = 108.0

    beat_sec = 60.0 / bpm
    total_beats_raw = max(4.0, duration_sec / beat_sec)
    total_beats = math.ceil(total_beats_raw / 4.0) * 4.0
    bars = build_bars(total_beats, 4, 4)

    chroma = np.zeros((n_frames, 12), dtype=np.float32)
    valid_bins = np.where((freqs >= 65.0) & (freqs <= 1100.0))[0]
    bin_midis = np.round(69.0 + 12.0 * np.log2(freqs[valid_bins] / 440.0)).astype(int)
    bin_pcs = bin_midis % 12
    for pc in range(12):
        cols = valid_bins[bin_pcs == pc]
        if cols.size:
            chroma[:, pc] = np.sum(mag[:, cols], axis=1)

    mel_min_f, mel_max_f = 164.0, 1320.0
    mel_bins = np.where((freqs >= mel_min_f) & (freqs <= mel_max_f))[0]
    rms = np.sqrt(np.mean(framed**2, axis=1))
    rms_gate = max(1e-4, float(np.percentile(rms, 30)) * 0.85)

    hps = mag[:, mel_bins].copy()
    for harm in (2, 3):
        h_bins = np.minimum(mag.shape[1] - 1, mel_bins * harm)
        hps *= np.power(mag[:, h_bins] + 1e-6, 0.55)

    best_idx = np.argmax(hps, axis=1)
    frame_freqs = freqs[mel_bins[best_idx]]
    frame_midis = np.round(69.0 + 12.0 * np.log2(np.maximum(1.0, frame_freqs) / 440.0)).astype(int)
    frame_midis = np.where(rms >= rms_gate, frame_midis, -1)

    smoothed = frame_midis.copy()
    for i in range(2, n_frames - 2):
        win = [m for m in frame_midis[i - 2 : i + 3] if m > 0]
        smoothed[i] = int(np.median(win)) if len(win) >= 3 else -1

    slot_beats = 0.25
    n_slots = int(round(total_beats / slot_beats))
    slot_pitches: list[int] = []
    for s in range(n_slots):
        t0 = s * slot_beats * beat_sec
        t1 = (s + 1) * slot_beats * beat_sec
        f0 = max(0, min(n_frames, int(t0 / frame_sec)))
        f1 = max(f0 + 1, min(n_frames, int(math.ceil(t1 / frame_sec))))
        voiced = [int(m) for m in smoothed[f0:f1] if 48 <= m <= 88]
        if len(voiced) >= max(1, (f1 - f0) // 2):
            vals, counts = np.unique(voiced, return_counts=True)
            slot_pitches.append(int(vals[int(np.argmax(counts))]))
        else:
            slot_pitches.append(-1)

    vocal_notes: list[SymbolicNote] = []
    cur_midi = -1
    cur_start = 0
    for s, mp in enumerate(slot_pitches):
        if mp != cur_midi:
            if cur_midi > 0:
                vocal_notes.append(
                    SymbolicNote(
                        midi=cur_midi,
                        beat=cur_start * slot_beats,
                        duration=(s - cur_start) * slot_beats,
                        velocity=86,
                        track="vocal",
                    )
                )
            cur_midi = mp
            cur_start = s
    if cur_midi > 0:
        vocal_notes.append(
            SymbolicNote(
                midi=cur_midi,
                beat=cur_start * slot_beats,
                duration=(n_slots - cur_start) * slot_beats,
                velocity=86,
                track="vocal",
            )
        )

    key_str, key_tonic_pc, key_mode = estimate_key_from_notes(vocal_notes)
    prefer_flat = key_tonic_pc in FLAT_PREF_TONICS
    diatonic_pcs = (
        {(key_tonic_pc + iv) % 12 for iv in (0, 2, 4, 5, 7, 9, 11)}
        if key_mode == "major"
        else {(key_tonic_pc + iv) % 12 for iv in (0, 2, 3, 5, 7, 8, 10)}
    )

    chords: list[ChordSpan] = []
    for bar in bars:
        f0 = max(0, min(n_frames - 1, int((bar.start_beat * beat_sec) / frame_sec)))
        f1 = max(f0 + 1, min(n_frames, int((bar.end_beat * beat_sec) / frame_sec)))
        bar_c = np.mean(chroma[f0:f1], axis=0)
        norm = float(np.linalg.norm(bar_c))
        if norm > 1e-6:
            bar_c = bar_c / norm

        best_root = key_tonic_pc
        best_qual = "m" if key_mode == "minor" else "maj"
        best_sc = -1e9
        for root in range(12):
            for qual in ("maj", "m", "7", "m7", "maj7"):
                tones = [(root + iv) % 12 for iv in QUALITY_INTERVALS[qual]]
                tmpl = np.zeros(12, dtype=np.float32)
                for idx_t, t in enumerate(tones):
                    tmpl[t] = 1.15 if idx_t == 0 else (0.95 if idx_t < 3 else 0.72)
                tmpl /= float(np.linalg.norm(tmpl))
                sc = float(np.dot(bar_c, tmpl))
                if root in diatonic_pcs:
                    sc += 0.05
                if qual in ("7", "m7", "maj7"):
                    sc -= 0.035
                if sc > best_sc:
                    best_sc = sc
                    best_root = root
                    best_qual = qual

        tones = [(best_root + iv) % 12 for iv in QUALITY_INTERVALS[best_qual]]
        sym = pc_name(best_root, prefer_flat) + QUALITY_DISPLAY[best_qual]
        if chords and chords[-1].symbol == sym:
            chords[-1].duration += bar.end_beat - bar.start_beat
        else:
            chords.append(
                ChordSpan(
                    symbol=sym,
                    root_pc=best_root,
                    quality=best_qual,
                    tones=tones,
                    bass_pc=best_root,
                    beat=bar.start_beat,
                    duration=bar.end_beat - bar.start_beat,
                )
            )

    sections = infer_default_sections(bars, vocal_notes, [])
    doc = LeadSheetDoc(
        title=title_hint.strip() or audio_path.stem,
        source_kind="dsp_fallback",
        engine_used="本地 FFmpeg + DSP 快速预检",
        bpm=round(bpm, 1),
        beats_per_bar=4,
        beat_unit=4,
        key=key_str,
        key_tonic_pc=key_tonic_pc,
        key_mode=key_mode,
        total_beats=total_beats,
        bars=bars,
        sections=sections,
        vocal_notes=vocal_notes,
        inst_notes=[],
        chords=chords,
        raw_abc="",
        warnings=[
            "当前结果由免模型下载的本地 DSP 引擎生成；复杂混音在 Windows 5070 Ti 上使用 SheetSage2 效果更佳。"
        ],
    )
    doc.raw_abc = synthesize_abc_from_doc(doc)
    return doc
