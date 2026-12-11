from __future__ import annotations

import base64
import gc
import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import threading
import time
from typing import Any
import uuid

import httpx

from .config import ConfigStore, DEFAULT_YUE2_CMD_TEMPLATE
from .transcriber import EngineManager


class YuE2Orchestrator:
    """
    Orchestrates local YuE2 audio style-transfer / piano cover generation after SheetSage2 transcription.

    Supports 3 integration backends so users with an existing Windows RTX 5070 Ti YuE2 setup can plug in cleanly:
      1. `cli_command`: Spawns the user's isolated YuE2 Python venv & bridge/inference script (zero dependency conflict).
      2. `python_api` : Imports `yue2.YuE2Pipeline` directly inside the current Python process.
      3. `http_api`   : Forwards JSON `{abc, lyrics, style, cot, seed}` to a running local YuE2 HTTP service.
    """

    def __init__(self, root_dir: Path, jobs_dir: Path, config_store: ConfigStore, engine_mgr: EngineManager):
        self.root_dir = root_dir
        self.jobs_dir = jobs_dir
        self.config_store = config_store
        self.engine_mgr = engine_mgr
        self._lock = threading.Lock()
        self._renders: dict[str, dict[str, Any]] = {}

    def status(self) -> dict[str, Any]:
        cfg = self.config_store.get()
        backend = cfg.yue2_backend
        ready = False
        detail = ""

        if backend == "cli_command":
            py_path = cfg.yue2_python.strip()
            if py_path and Path(py_path).is_file():
                ready = True
                detail = f"独立环境就绪：{py_path}"
            elif py_path:
                detail = f"未找到指定的 YuE2 Python：{py_path}"
            else:
                detail = "待填写本地 YuE2 虚拟环境的 python.exe 路径（或在 .env 中设置 YUE2_PYTHON）"
        elif backend == "python_api":
            has_pkg = importlib.util.find_spec("yue2") is not None
            has_repo = bool(cfg.yue2_repo_dir and Path(cfg.yue2_repo_dir).is_dir())
            ready = has_pkg or has_repo
            detail = "已检测到 yue2 Python 模块" if ready else "当前环境未安装 yue2 包，请填 YUE2_REPO_DIR 或改用 cli_command 模式"
        elif backend == "http_api":
            url = cfg.yue2_api_url.strip()
            ready = url.startswith(("http://", "https://"))
            detail = f"HTTP 转发目标：{url}" if ready else "请配置有效的 YUE2_API_URL"
        else:
            detail = f"未知后端模式：{backend}"

        active_count = sum(1 for r in self._renders.values() if r["status"] in ("queued", "freeing_vram", "running"))
        return {
            "backend": backend,
            "ready": ready,
            "detail": detail,
            "model_path": cfg.yue2_model_path,
            "auto_unload_between_stages": cfg.auto_unload_between_stages,
            "active_renders": active_count,
        }

    def list_renders(self, job_id: str) -> list[dict[str, Any]]:
        yue2_root = self.jobs_dir / job_id / "yue2"
        items: dict[str, dict[str, Any]] = {}
        if yue2_root.exists():
            for meta_file in sorted(yue2_root.glob("*/render.json")):
                try:
                    data = json.loads(meta_file.read_text(encoding="utf-8"))
                    items[data["render_id"]] = data
                except Exception:
                    pass
        with self._lock:
            for rid, state in self._renders.items():
                if state["job_id"] == job_id:
                    items[rid] = dict(state)
        return sorted(items.values(), key=lambda x: x.get("created_at", 0), reverse=True)

    def get_render(self, job_id: str, render_id: str) -> dict[str, Any] | None:
        with self._lock:
            if render_id in self._renders and self._renders[render_id]["job_id"] == job_id:
                return dict(self._renders[render_id])
        meta_file = self.jobs_dir / job_id / "yue2" / render_id / "render.json"
        if meta_file.exists():
            try:
                return json.loads(meta_file.read_text(encoding="utf-8"))
            except Exception:
                return None
        return None

    def get_audio_path(self, job_id: str, render_id: str) -> Path | None:
        info = self.get_render(job_id, render_id)
        if not info or not info.get("output_filename"):
            return None
        p = self.jobs_dir / job_id / "yue2" / render_id / info["output_filename"]
        return p if p.is_file() else None

    def _persist(self, render_dir: Path, state: dict[str, Any]) -> None:
        (render_dir / "render.json").write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

    def enqueue_render(
        self,
        job_id: str,
        abc_text: str,
        style_prompt: str,
        lyrics_text: str = "",
        cot_mode: str = "melody",
        seed: int = 42,
        output_ext: str = "flac",
    ) -> dict[str, Any]:
        render_id = uuid.uuid4().hex[:10]
        render_dir = self.jobs_dir / job_id / "yue2" / render_id
        render_dir.mkdir(parents=True, exist_ok=True)

        ext = "wav" if output_ext.lower() == "wav" else "flac"
        abc_file = render_dir / "input.abc"
        lyrics_file = render_dir / "lyrics.txt"
        out_file = render_dir / f"cover_output.{ext}"

        abc_file.write_text(abc_text, encoding="utf-8")
        lyrics_file.write_text(lyrics_text or "[Instrumental]\n", encoding="utf-8")

        cfg = self.config_store.get()
        state: dict[str, Any] = {
            "render_id": render_id,
            "job_id": job_id,
            "backend": cfg.yue2_backend,
            "status": "queued",
            "style_prompt": style_prompt,
            "cot_mode": cot_mode,
            "seed": int(seed),
            "created_at": time.time(),
            "finished_at": None,
            "elapsed_sec": 0.0,
            "output_filename": None,
            "error": None,
            "logs": [f"[{time.strftime('%H:%M:%S')}] 已创建 YuE2 风格渲染任务 ({cfg.yue2_backend})"],
        }
        with self._lock:
            self._renders[render_id] = state
        self._persist(render_dir, state)

        t = threading.Thread(
            target=self._run_worker,
            args=(render_id, render_dir, abc_file, lyrics_file, out_file, abc_text, lyrics_text, style_prompt, cot_mode, seed),
            daemon=True,
        )
        t.start()
        return dict(state)

    def _log(self, render_id: str, render_dir: Path, msg: str, status: str | None = None) -> None:
        with self._lock:
            st = self._renders[render_id]
            st["logs"].append(f"[{time.strftime('%H:%M:%S')}] {msg}")
            if len(st["logs"]) > 120:
                st["logs"] = st["logs"][-120:]
            if status:
                st["status"] = status
            st["elapsed_sec"] = round(time.time() - st["created_at"], 1)
            snap = dict(st)
        self._persist(render_dir, snap)

    def _run_worker(
        self,
        render_id: str,
        render_dir: Path,
        abc_file: Path,
        lyrics_file: Path,
        out_file: Path,
        abc_text: str,
        lyrics_text: str,
        style_prompt: str,
        cot_mode: str,
        seed: int,
    ) -> None:
        cfg = self.config_store.get()
        try:
            # Stage handoff: unload SheetSage2 before launching YuE2 to preserve full 16GB VRAM on RTX 5070 Ti
            if cfg.auto_unload_between_stages:
                self._log(render_id, render_dir, "显存接力：正在卸载常驻 SheetSage2 并清理 GPU 显存...", status="freeing_vram")
                self.engine_mgr.unload_model()

            self._log(render_id, render_dir, f"启动 YuE2 渲染（模式={cfg.yue2_backend}, cot={cot_mode}）...", status="running")

            if cfg.yue2_backend == "cli_command":
                produced = self._execute_cli_backend(render_id, render_dir, cfg, abc_file, lyrics_file, out_file, style_prompt, cot_mode, seed)
            elif cfg.yue2_backend == "python_api":
                produced = self._execute_python_backend(render_id, render_dir, cfg, abc_text, lyrics_text, out_file, style_prompt, cot_mode, seed)
            elif cfg.yue2_backend == "http_api":
                produced = self._execute_http_backend(render_id, render_dir, cfg, abc_text, lyrics_text, out_file, style_prompt, cot_mode, seed)
            else:
                raise RuntimeError(f"不支持的 YuE2 后端模式：{cfg.yue2_backend}")

            if not produced.is_file() or produced.stat().st_size == 0:
                raise RuntimeError(f"YuE2 执行结束但未生成有效音频文件：{produced}")

            with self._lock:
                st = self._renders[render_id]
                st["status"] = "done"
                st["output_filename"] = produced.name
                st["finished_at"] = time.time()
                st["elapsed_sec"] = round(st["finished_at"] - st["created_at"], 1)
                st["logs"].append(f"[{time.strftime('%H:%M:%S')}] 渲染完成 -> {produced.name} ({produced.stat().st_size // 1024} KB)")
                snap = dict(st)
            self._persist(render_dir, snap)
        except Exception as exc:
            with self._lock:
                st = self._renders[render_id]
                st["status"] = "failed"
                st["error"] = str(exc)
                st["finished_at"] = time.time()
                st["elapsed_sec"] = round(st["finished_at"] - st["created_at"], 1)
                st["logs"].append(f"[{time.strftime('%H:%M:%S')}] 渲染失败：{exc}")
                snap = dict(st)
            self._persist(render_dir, snap)

    def _execute_cli_backend(
        self,
        render_id: str,
        render_dir: Path,
        cfg,
        abc_file: Path,
        lyrics_file: Path,
        out_file: Path,
        style_prompt: str,
        cot_mode: str,
        seed: int,
    ) -> Path:
        py_bin = cfg.yue2_python.strip() or sys.executable
        if not Path(py_bin).is_file():
            raise RuntimeError(f"找不到 YuE2 Python 可执行文件：{py_bin}。请在编排设置中填入你本机 YuE2 虚拟环境的 python.exe 路径。")

        bridge_script = self.root_dir / "scripts" / "yue2_cover_bridge.py"
        template = cfg.yue2_cmd_template.strip() or DEFAULT_YUE2_CMD_TEMPLATE
        safe_style = style_prompt.replace('"', "'").replace("\n", " ").strip()

        cmd_str = template.format(
            python=py_bin,
            bridge_script=str(bridge_script),
            model_path=cfg.yue2_model_path,
            repo_dir=cfg.yue2_repo_dir,
            abc_file=str(abc_file),
            lyrics_file=str(lyrics_file),
            style=safe_style,
            cot=cot_mode,
            seed=int(seed),
            output_file=str(out_file),
        )
        cwd = Path(cfg.yue2_workdir).resolve() if (cfg.yue2_workdir and Path(cfg.yue2_workdir).is_dir()) else self.root_dir
        self._log(render_id, render_dir, f"执行命令：{cmd_str}")

        args = shlex.split(cmd_str, posix=(sys.platform != "win32"))
        if sys.platform == "win32":
            args = [a.strip('"') for a in args]

        env = dict(os.environ, PYTHONUTF8="1", PYTHONUNBUFFERED="1")
        with subprocess.Popen(
            args,
            cwd=str(cwd),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        ) as proc:
            assert proc.stdout is not None
            for line in proc.stdout:
                clean = line.rstrip()
                if clean:
                    self._log(render_id, render_dir, clean)
            rc = proc.wait()
        if rc != 0:
            raise RuntimeError(f"YuE2 进程退出码 {rc}，请查看上方日志")
        return out_file

    def _execute_python_backend(
        self,
        render_id: str,
        render_dir: Path,
        cfg,
        abc_text: str,
        lyrics_text: str,
        out_file: Path,
        style_prompt: str,
        cot_mode: str,
        seed: int,
    ) -> Path:
        if cfg.yue2_repo_dir and Path(cfg.yue2_repo_dir).is_dir():
            rp = str(Path(cfg.yue2_repo_dir).resolve())
            if rp not in sys.path:
                sys.path.insert(0, rp)

        try:
            import torch
            from yue2 import YuE2Pipeline  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError("当前 Python 环境未安装 yue2 模块。若你的 YuE2 在独立虚拟环境中，请切换后端模式为 cli_command。") from exc

        device = "cuda" if torch.cuda.is_available() else "cpu"
        self._log(render_id, render_dir, f"同进程加载 YuE2Pipeline ({cfg.yue2_model_path}) -> {device}")
        pipe = YuE2Pipeline.from_pretrained(cfg.yue2_model_path, device=device)
        try:
            song = pipe(
                style=style_prompt,
                lyrics=lyrics_text or "[Instrumental]\n",
                abc=abc_text,
                cot=cot_mode,
                seed=int(seed),
            )
            song.save(str(out_file))
        finally:
            if cfg.auto_unload_between_stages:
                del pipe
                gc.collect()
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
        return out_file

    def _execute_http_backend(
        self,
        render_id: str,
        render_dir: Path,
        cfg,
        abc_text: str,
        lyrics_text: str,
        out_file: Path,
        style_prompt: str,
        cot_mode: str,
        seed: int,
    ) -> Path:
        url = cfg.yue2_api_url.strip()
        if not url.startswith(("http://", "https://")):
            raise RuntimeError(f"无效的 YUE2_API_URL：{url}")

        payload = {
            "abc": abc_text,
            "lyrics": lyrics_text or "[Instrumental]\n",
            "style": style_prompt,
            "cot": cot_mode,
            "seed": int(seed),
            "output_format": out_file.suffix.lstrip("."),
        }
        self._log(render_id, render_dir, f"POST {url} (timeout={cfg.yue2_api_timeout}s)")
        with httpx.Client(timeout=float(cfg.yue2_api_timeout)) as client:
            resp = client.post(url, json=payload)
            if resp.status_code >= 400:
                raise RuntimeError(f"YuE2 HTTP 接口返回 {resp.status_code}: {resp.text[:300]}")

            ctype = resp.headers.get("content-type", "").lower()
            if "json" in ctype:
                body = resp.json()
                if body.get("audio_base64"):
                    out_file.write_bytes(base64.b64decode(body["audio_base64"]))
                    return out_file
                if body.get("audio_path") and Path(body["audio_path"]).is_file():
                    src = Path(body["audio_path"])
                    target = out_file.with_suffix(src.suffix or out_file.suffix)
                    shutil.copy2(src, target)
                    return target
                raise RuntimeError("YuE2 HTTP 接口返回 JSON 中缺少 audio_base64 或有效 audio_path")

            out_file.write_bytes(resp.content)
            return out_file
