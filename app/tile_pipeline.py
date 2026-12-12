"""One local GPU job at a time. Keep both transcriptions as regular studio jobs."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
from typing import Literal
import uuid

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

from .arranger import arrange_lead_sheet
from .exporters import export_original_score, export_star_tile_payload
from .materials import material_audio
from .media_worker import AUDIO_EXTENSIONS, MAX_BYTES
from .models import LeadSheetDoc
from .tile_piano import render_piano
from .tile_arrangement import Gait
from .tile_review import LOCK as gpu_lock

PREFIX = "/api/pipeline/tiles"
PIANO_STYLE = "Instrumental, warm solo piano, gentle and lyrical"


def _runtime(base: Path) -> dict:
    def setting(name, default):
        return (base / (os.getenv("YUE2_TILES_" + name) or default)).resolve()

    root = setting("ROOT", os.getenv("TILE_YUE2_ROOT") or "../yue2")
    return dict(root=root,
                python=setting("PYTHON", root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")),
                model=setting("MODEL", root / "models/mot"), vae=setting("VAE", root / "models/vae"))


def _available(runtime: dict) -> bool:
    scripts = runtime["root"] / "skills/yue2-music/instrumental/scripts"
    return all(path.is_file() for path in (
        runtime["python"], scripts / "instrumentalize.py", scripts / "instrumental.py",
        runtime["model"] / "model.safetensors", runtime["vae"] / "model.safetensors",
    ))


def _render(folder, runtime, abc, style, seed, hf_home):
    (folder / "source.abc").write_text(abc, encoding="utf-8")
    request = {**runtime, "style": style, "seed": seed}
    (folder / "request.json").write_text(json.dumps(request, default=str), encoding="utf-8")
    worker = Path(__file__).with_name("tile_instrumental.py").resolve()
    with (folder / "render.log").open("wb") as log:
        proc = subprocess.run(
            [str(runtime["python"]), "-B", "-u", str(worker), str(folder)],
            cwd=runtime["root"], stdout=log, stderr=subprocess.STDOUT, timeout=3600,
            env=dict(os.environ, PYTHONUTF8="1", HF_HUB_OFFLINE="1", HF_HOME=str(hf_home.resolve())),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    audio = folder / "source.flac"
    if proc.returncode or not audio.is_file() or not audio.stat().st_size:
        if proc.returncode == 3:
            raise RuntimeError("原谱无法转换为 YuE2 器乐谱，请调整片段范围或选择原曲直接扒谱。")
        if proc.returncode == 4:
            raise RuntimeError("已达 YuE2 生成长度上限，请截取更短的乐段再试。")
        if proc.returncode == 5:
            raise RuntimeError("YuE2 显存不足，请关闭其他占用显卡的应用后重试。")
        raise RuntimeError("YuE2 器乐改编失败，请查看任务目录下的 render.log。")
    return audio


def _progress(state, folder):
    """Read model heartbeats on demand. Token count is not a completion percentage."""
    rendering = state["stage"] == "render"
    log = folder / ("render.log" if rendering else "sheetsage2_out/run.log")
    try:
        with log.open("rb") as f:
            f.seek(max(0, f.seek(0, 2) - 4096))
            lines = f.read().decode(errors="replace").splitlines()
    except OSError:
        return
    for line in reversed(lines):
        if rendering and line.startswith("[YuE2]"):
            song = re.search(r"Generating song: (\d+) tokens", line)
            steps = re.search(r"Synthesizing audio: (\d+)/(\d+) steps \((\d+)%\)", line)
            if song:
                message = f"YuE2 已生成约 {int(song[1])/25:.1f} 秒音乐序列" if int(song[1]) else "YuE2 正在准备生成音乐序列"
                state.update(progress=35, message=message)
            elif steps:
                state.update(progress=52 + int(steps[3]) * 18 // 100,
                             message=f"YuE2 正在合成音频，已完成 {steps[1]}/{steps[2]} 步")
            elif "Decoding audio:" in line or "Loading audio decoder:" in line:
                state.update(progress=72, message="YuE2 正在输出器乐音频")
            elif "Synthesizing audio:" in line:
                state.update(progress=52, message="YuE2 正在合成音频")
            elif "Loading model:" in line:
                state.update(progress=30, message="YuE2 正在加载模型")
            return
        if not rendering and line.startswith('{"stage":'):
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("windows"):
                state["message"] += f' · 第 {event["window"]}/{event["windows"]} 段'
                if event.get("tokens"):
                    state["message"] += f'，已识别 {event["tokens"]} 个乐谱符号'
            return


def tile_pipeline_router(base, jobs, engine, yue, save_job, local_origins):
    router = APIRouter(prefix=PREFIX)
    jobs = jobs.resolve()
    runtime = _runtime(base)
    active = {}
    state_lock = threading.Lock()
    piano_lock = threading.Lock()

    @router.get("")
    def capabilities():
        status = engine.status()
        sheet = status["deps_installed"] and status["weights_cached"]
        instrumental = _available(runtime)
        busy = gpu_lock.locked() or bool(yue.status()["active_renders"])
        if not sheet:
            detail = "请先配置 SheetSage2 和本地权重。"
        elif not instrumental:
            detail = "可直接扒谱。钢琴改编需配置本地 YuE2 环境、官方器乐脚本和模型。"
        else:
            detail = "SheetSage2 与 YuE2 本地环境已就绪。"
        return dict(ready=sheet and instrumental, sheetsage_ready=sheet, yue2_ready=instrumental,
                    busy=busy, detail=detail, original_score=True, piano_only=True)

    def update(**changes):
        with state_lock:
            active.update(changes)
            folder = jobs / active["id"]
            tmp = folder / "pipeline.tmp"
            tmp.write_text(json.dumps(active, ensure_ascii=False), encoding="utf-8")
            tmp.replace(folder / "pipeline.json")

    def transcribe(audio, title):
        doc = engine.transcribe_sheetsage2(audio, audio.parent, title_hint=title, melody_only=False)
        if not (doc.vocal_notes or doc.inst_notes):
            raise RuntimeError("SheetSage2 未识别到旋律，请使用旋律更清晰的录音。")
        doc.audio_filename = audio.name
        save_job(doc, audio.parent.name)
        return doc

    def run(audio, title, mode, gait, seed, output):
        try:
            task = audio.parent.name
            url = f"{PREFIX}/{task}"
            update(status="running", stage="transcribe", progress=5, message="SheetSage2 正在扒原曲")
            doc = transcribe(audio, title)
            update(source_job_id=task)
            if mode == "instrumental":
                # Never feed synthesized, transposed or tile-adapted ABC to YuE2.
                target = jobs / uuid.uuid4().hex[:12]
                target.mkdir()
                update(stage="render", progress=25, job_id=target.name, message="YuE2 正在按原谱编写钢琴版")
                if doc.source_kind != "sheetsage2" or not all(
                    re.search(rf"(?m)^V:\s*{voice}\b", doc.raw_abc) for voice in ("Vocal", "Ins")
                ):
                    raise RuntimeError("未获取到 SheetSage2 原生 ABC 乐谱。")
                engine.unload_model()
                audio = _render(target, runtime, doc.raw_abc, PIANO_STYLE, seed, engine.hf_home)
                # YuE2 can add strings or humming despite a piano-only prompt.
                # Its waveform is input to the second transcription, never the preview.
                update(stage="retranscribe", progress=76, message="SheetSage2 正在回扒钢琴版")
                doc = transcribe(audio, title + " · 钢琴独奏")
                update(stage="piano", progress=92, message="正在按回扒原谱演奏钢琴独奏")
                render_piano(export_original_score(doc), target / "piano.flac")
            if output == "original":
                # Save the unrounded result beside the final recording. Never use
                # the first transcription in place of a missing instrumental one.
                (audio.parent / "original.json").write_text(
                    json.dumps(export_original_score(doc), ensure_ascii=False, allow_nan=False), encoding="utf-8"
                )
                update(status="done", stage="done", progress=100, job_id=audio.parent.name,
                       audio_url=url + "/audio", result_url=url + "/result", original_url=url + "/original",
                       message="钢琴独奏完成，已保留回扒原谱" if mode == "instrumental" else "原曲扒谱完成，已保留原谱")
                return
            update(stage="adapt", progress=94, job_id=audio.parent.name, audio_url=url + "/audio",
                   message="正在按旋律轮廓适配八音地砖")
            arranged = arrange_lead_sheet(doc, style="star_tile", gait=gait, tile_mode="protect", transpose="auto")
            payload = export_star_tile_payload(doc, arranged)
            if not payload["notes"]:
                raise RuntimeError("没有可导入的音符，请尝试其他片段。")
            (jobs / task / "tiles.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            update(status="done", stage="done", progress=100, tile_url=url + "/result",
                   result_url=url + "/result", original_url=url + "/original", message="八音编配完成")
        except Exception as exc:
            logging.exception("Tile pipeline failed")
            detail = str(exc) if isinstance(exc, RuntimeError) else "请查看本地任务日志。"
            if isinstance(exc, subprocess.TimeoutExpired):
                detail = "模型运行超时，请截取较短片段。"
            update(status="error", error=detail, message="处理失败")
        finally:
            with state_lock:
                active.clear()
            gpu_lock.release()

    @router.post("", status_code=202)
    def submit(request: Request, file: UploadFile | None = File(None), material_key: str = Form(""),
               mode: Literal["instrumental", "direct"] = Form("instrumental"),
               output: Literal["original", "tiles"] | None = Form(None),
               gait: Gait = Form("run"), seed: int = Form(7, ge=0, lt=2**63),
               title: str = Form("", max_length=250)):
        origin = request.headers.get("origin")
        if origin and origin not in local_origins and origin != str(request.base_url).rstrip("/"):
            raise HTTPException(403, "请从本机编辑器启动任务。")
        if bool(file) == bool(material_key):
            raise HTTPException(422, "请上传一份音频或选择一首本地素材。")
        if file:
            path = Path(file.filename or "")
            size = file.size
            if size and size > MAX_BYTES:
                raise HTTPException(413, "上传文件超过 64 MB 上限。")
        else:
            path, meta = material_audio(material_key)
            title = title.strip() or meta.get("title") or ""
            size = path.stat().st_size
        if not size or path.suffix.lower() not in AUDIO_EXTENSIONS:
            raise HTTPException(422, "请选择非空的音频文件。")
        caps = capabilities()
        if not caps["sheetsage_ready"] or (mode == "instrumental" and not caps["ready"]):
            raise HTTPException(503, caps["detail"])
        if caps["busy"] or not gpu_lock.acquire(blocking=False):
            raise HTTPException(409, "本地模型正在处理其他任务，请稍后再试。")
        try:
            task = uuid.uuid4().hex[:12]
            folder = jobs / task
            folder.mkdir(parents=True)
            audio = folder / ("source" + path.suffix.lower())
            if file:
                with audio.open("wb") as out:
                    shutil.copyfileobj(file.file, out)
            else:
                shutil.copyfile(path, audio)
            output = output or ("original" if mode == "instrumental" else "tiles")
            initial = dict(id=task, mode=mode, output=output, status="queued", stage="queued", progress=0,
                           message="已提交", error=None, source_job_id=None, job_id=None, audio_url=None,
                           tile_url=None, result_url=None, original_url=None)
            update(**initial)
            threading.Thread(target=run, daemon=True,
                             args=(audio, title.strip() or path.stem, mode, gait, seed, output)).start()
            return initial
        except Exception:
            with state_lock:
                active.clear()
            gpu_lock.release()
            raise

    @router.get("/{task}")
    def read(task: str):
        if not re.fullmatch("[a-f0-9]{12}", task):
            raise HTTPException(404, "任务不存在。")
        with state_lock:
            if task == active.get("id"):
                state = active.copy()
            else:
                metadata = jobs / task / "pipeline.json"
                if not metadata.is_file():
                    raise HTTPException(404, "任务不存在。")
                state = json.loads(metadata.read_text(encoding="utf-8"))
                if state["status"] in {"queued", "running"}:
                    state.update(status="error", message="任务中断", error="本地服务已重启，请重新提交。")
        if state["status"] == "running" and state["stage"] in {"transcribe", "render", "retranscribe"}:
            _progress(state, jobs / (state["job_id"] or task))
        # Completed jobs created before the output selector always produced tiles.
        state.setdefault("output", "tiles")
        if state.get("mode") == "instrumental":
            state["audio_kind"] = "piano"
            if state["status"] != "done":
                state["audio_url"] = None
        if state["status"] == "done":
            state.setdefault("result_url", f"{PREFIX}/{task}/result")
            state.setdefault("original_url", f"{PREFIX}/{task}/original")
        return state

    @router.get("/{task}/audio")
    def listen(task: str):
        state = read(task)
        if not state["audio_url"]:
            raise HTTPException(409, "试听音频尚未就绪。")
        if state["mode"] == "instrumental":
            folder = final_folder(task, state)
            piano = folder / "piano.flac"
            # Older tasks keep the model recording on disk. Reuse their final
            # notes and generate the piano file once, including for range requests.
            if not piano.is_file():
                with piano_lock:
                    if not piano.is_file():
                        try:
                            render_piano(final_score(folder), piano)
                        except (OSError, ValueError, RuntimeError) as exc:
                            raise HTTPException(422, "钢琴试听生成失败，请检查原谱和 FFmpeg。") from exc
            return FileResponse(piano, media_type="audio/flac")
        folder = jobs / state["job_id"]
        audio = next((p for p in folder.glob("source.*") if p.suffix in AUDIO_EXTENSIONS), None)
        if not audio:
            raise HTTPException(404, "未找到试听音频。")
        return FileResponse(audio)

    def final_folder(task, state):
        if state["status"] != "done":
            raise HTTPException(409, "扒谱尚未完成。")
        job = state.get("job_id") or ""
        if not re.fullmatch("[a-f0-9]{12}", job):
            raise HTTPException(404, "找不到最终扒谱任务。")
        if state.get("mode") == "instrumental":
            if job in (task, state.get("source_job_id")):
                raise HTTPException(409, "缺少器乐版回扒结果。")
        elif state.get("mode") != "direct" or job != task:
            raise HTTPException(409, "无法确认最终扒谱任务。")
        return jobs / job

    def final_score(folder):
        raw = folder / "original.json"
        if raw.is_file():
            return json.loads(raw.read_text(encoding="utf-8"))
        # Legacy jobs have only doc.json in the final transcription directory.
        # Do not fall back to the source job or re-run transcription.
        doc_path = folder / "doc.json"
        if not doc_path.is_file():
            raise HTTPException(404, "找不到最终扒谱文件。")
        try:
            doc = LeadSheetDoc.from_dict(json.loads(doc_path.read_text(encoding="utf-8")))
        except (OSError, KeyError, TypeError, ValueError) as exc:
            raise HTTPException(422, "无法读取已有的扒谱文件。") from exc
        if doc.source_kind != "sheetsage2" or not (doc.vocal_notes or doc.inst_notes):
            raise HTTPException(422, "没有可用的 SheetSage2 原谱。")
        return export_original_score(doc)

    @router.get("/{task}/original")
    def original(task: str):
        return final_score(final_folder(task, read(task)))

    @router.get("/{task}/result")
    def result(task: str):
        state = read(task)
        if state["status"] != "done":
            raise HTTPException(409, "编配尚未完成。")
        if state["output"] == "original":
            return original(task)
        return FileResponse(jobs / task / "tiles.json", media_type="application/json")

    return router
