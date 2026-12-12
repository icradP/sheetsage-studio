from __future__ import annotations

import json
import mimetypes
import os
from pathlib import Path
import re
from typing import Any
import urllib.parse
import uuid

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .arranger import STYLE_PRESETS, arrange_lead_sheet, list_styles
from .config import ConfigStore, OrchestrationConfig, load_dotenv_file
from .demos import DEMO_SONGS
from .exporters import (
    export_arranged_abc,
    export_dual_track_midi, export_down_midi,
    export_piano_musicxml,
    export_star_tile_payload,
)
from .models import LeadSheetDoc
from .tile_review import LOCK as tile_gpu_lock, ReviewError, cached_review
from .tile_import import TileInput, TileMode
from .tile_arrangement import Gait
from .tile_pipeline import tile_pipeline_router
from .materials import router as materials_router, material_audio
from .parsers import parse_abc_to_doc, parse_midi_bytes_to_doc, synthesize_abc_from_doc
from .transcriber import EngineManager, transcribe_audio_local_dsp
from .yue2_runner import YuE2Orchestrator

ROOT_DIR = Path(__file__).resolve().parents[1]
load_dotenv_file(ROOT_DIR)
# Windows can associate .js with text/plain, which browsers reject for ES modules.
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")

DATA_DIR = Path(os.environ.get("DATA_DIR", str(ROOT_DIR / "data")))
CACHE_DIR = Path(os.environ.get("CACHE_DIR", str(ROOT_DIR / ".cache")))
JOBS_DIR = DATA_DIR / "jobs"
STATIC_DIR = ROOT_DIR / "static"

JOBS_DIR.mkdir(parents=True, exist_ok=True)
CACHE_DIR.mkdir(parents=True, exist_ok=True)

config_store = ConfigStore(ROOT_DIR, DATA_DIR)
engine_mgr = EngineManager(ROOT_DIR, CACHE_DIR, config_store)
yue2_mgr = YuE2Orchestrator(ROOT_DIR, JOBS_DIR, config_store, engine_mgr)

app = FastAPI(
    title="琴风抄谱屋 · SheetSage2 + YuE2 扒谱与风格编配台",
    version="0.2.0",
    description="本地 SheetSage2 扒谱 + 多风格双手钢琴符号编配 + YuE2 声学风格翻唱统一编排服务",
)
app.include_router(materials_router)

# 允许本地音乐地砖编排编辑器及开发端口跨域调用
LOCAL_ORIGINS = [
    "http://127.0.0.1:4173",
    "http://localhost:4173",
    "http://127.0.0.1:4174",
    "http://localhost:4174",
    "http://127.0.0.1:4176",
    "http://localhost:4176",
    "http://127.0.0.1:9000",
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=LOCAL_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(ReviewError)
async def review_error(request, exc):
    return JSONResponse(status_code=409, content={"detail": str(exc)})


def run_review(*args, **kwargs):
    return cached_review(*args, **kwargs, run=True, busy=bool(yue2_mgr.status()["active_renders"]))


@app.post("/api/tiles/transpose")
def transpose_tiles(req: TileInput):
    try:
        doc = req.document()
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    arranged = arrange_lead_sheet(doc, style="star_tile", gait=req.gait, tile_mode=req.tile_mode,
                                  transpose="auto" if req.transpose is None else ("keep" if req.transpose==0 else req.transpose),
                                  reviewer=run_review)
    return export_star_tile_payload(doc, arranged)


class ArrangeRequest(BaseModel):
    tile_mode: TileMode = "protect"
    style: str = "pop_ballad"
    gait: Gait = "run"
    melody_source: str = "auto"
    start_bar: int = 1
    end_bar: int | None = None
    transpose: int | str = 0
    bpm: float | None = None


class AbcImportRequest(BaseModel):
    abc: str
    gait: Gait = "run"
    title: str = ""
    style: str = "pop_ballad"


class EngineSetupRequest(BaseModel):
    download_weights: bool = True


class YuE2GenerateRequest(BaseModel):
    style_prompt: str = ""
    lyrics: str = ""
    cot_mode: str = "melody"  # "melody" | "full"
    seed: int = 42
    output_ext: str = "flac"  # "flac" | "wav"
    use_current_slice: bool = False
    abc_override: str | None = None


class ConfigPatchRequest(BaseModel):
    sheetsage2_model_path: str | None = None
    sheetsage2_device: str | None = None
    sheetsage2_dtype: str | None = None
    auto_unload_between_stages: bool | None = None
    yue2_backend: str | None = None
    yue2_python: str | None = None
    yue2_workdir: str | None = None
    yue2_cmd_template: str | None = None
    yue2_model_path: str | None = None
    yue2_repo_dir: str | None = None
    yue2_api_url: str | None = None
    yue2_api_timeout: int | None = None
    ffmpeg_path: str | None = None


def _safe_job_dir(job_id: str) -> Path:
    if not re.match(r"^[a-zA-Z0-9_-]{6,48}$", job_id):
        raise HTTPException(status_code=400, detail="无效的任务 ID")
    jdir = JOBS_DIR / job_id
    if not (jdir / "doc.json").exists():
        raise HTTPException(status_code=404, detail="找不到对应的扒谱任务")
    return jdir


def _save_job(doc: LeadSheetDoc, job_id: str | None = None) -> tuple[str, Path]:
    jid = job_id or uuid.uuid4().hex[:12]
    jdir = JOBS_DIR / jid
    jdir.mkdir(parents=True, exist_ok=True)
    (jdir / "doc.json").write_text(json.dumps(doc.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    if doc.raw_abc:
        (jdir / "score.abc").write_text(doc.raw_abc, encoding="utf-8")
    return jid, jdir


app.include_router(tile_pipeline_router(ROOT_DIR, JOBS_DIR, engine_mgr, yue2_mgr, _save_job, LOCAL_ORIGINS))


def _load_job_doc(job_id: str) -> tuple[LeadSheetDoc, Path]:
    jdir = _safe_job_dir(job_id)
    raw = json.loads((jdir / "doc.json").read_text(encoding="utf-8"))
    return LeadSheetDoc.from_dict(raw), jdir


def _build_job_bundle(job_id: str, doc: LeadSheetDoc, req: ArrangeRequest | None = None,
                      *, allow_review=False) -> dict[str, Any]:
    r = req or ArrangeRequest()
    arranged = arrange_lead_sheet(
        doc,
        style=r.style,
        gait=r.gait,
        tile_mode=r.tile_mode,
        reviewer=run_review if allow_review else cached_review,
        melody_source=r.melody_source,
        start_bar=r.start_bar,
        end_bar=r.end_bar,
        transpose=r.transpose,
        bpm_override=r.bpm,
    )
    tile_payload = export_star_tile_payload(doc, arranged)
    return {
        "job_id": job_id,
        "lead_sheet": doc.to_dict(),
        "arranged": arranged.to_dict(),
        "settings": r.model_dump(),
        "tile_bridge": tile_payload,
        "has_audio": doc.audio_filename is not None,
        "yue2_renders": yue2_mgr.list_renders(job_id),
        "export_urls": {
            "mid": f"/api/jobs/{job_id}/export/mid",
            "musicxml": f"/api/jobs/{job_id}/export/musicxml",
            "abc": f"/api/jobs/{job_id}/export/abc",
            "tile_json": f"/api/jobs/{job_id}/export/tile.json",
            "tile_payload": f"/api/jobs/{job_id}/tile-payload",
        },
    }


def _transcribe_audio_file(audio_path: Path, job_dir: Path, title_hint: str, engine: str, melody_only: bool) -> LeadSheetDoc:
    st = engine_mgr.status()
    use_ss2 = engine == "sheetsage2" or (engine == "auto" and st["deps_installed"] and st["weights_cached"])
    if use_ss2:
        if not tile_gpu_lock.acquire(blocking=False):
            raise HTTPException(409, "正在处理音乐地砖任务，请稍后再扒谱。")
        try:
            return engine_mgr.transcribe_sheetsage2(
                audio_path,
                job_dir,
                title_hint=title_hint,
                melody_only=melody_only,
            )
        finally:
            tile_gpu_lock.release()
    doc = transcribe_audio_local_dsp(
        audio_path,
        title_hint=title_hint,
        ffmpeg_override=config_store.get().ffmpeg_path,
    )
    if engine == "auto" and not (st["deps_installed"] and st["weights_cached"]):
        doc.warnings.insert(
            0,
            "SheetSage2 本地模型尚未就绪，本次使用本地 FFmpeg+DSP 预检；部署到 Windows 5070 Ti 后将自动调用 SheetSage2 CUDA bf16。",
        )
    return doc


# --- Health, Meta & Orchestration Config ---

@app.get("/healthz")
def healthz():
    st = engine_mgr.status()
    y2 = yue2_mgr.status()
    return {
        "ok": True,
        "service": "sheetsage-studio",
        "sheetsage2_ready": st["deps_installed"] and st["weights_cached"],
        "yue2_ready": y2["ready"],
        "yue2_backend": y2["backend"],
        "device": st["device"],
    }


@app.get("/api/meta")
def get_meta():
    return {
        "engine": engine_mgr.status(),
        "yue2": yue2_mgr.status(),
        "config": config_store.get().model_dump(),
        "styles": list_styles(),
        "demos": [{"id": d["id"], "title": d["title"], "badge": d["badge"]} for d in DEMO_SONGS],
    }


@app.get("/api/orchestration/status")
def get_orchestration_status():
    return {
        "sheetsage2": engine_mgr.status(),
        "yue2": yue2_mgr.status(),
    }


@app.get("/api/orchestration/config")
def get_orchestration_config() -> OrchestrationConfig:
    return config_store.get()


@app.post("/api/orchestration/config")
def update_orchestration_config(req: ConfigPatchRequest):
    updated = config_store.update(req.model_dump(exclude_none=True))
    return {
        "config": updated.model_dump(),
        "sheetsage2": engine_mgr.status(),
        "yue2": yue2_mgr.status(),
    }


@app.get("/api/engine/status")
def get_engine_status():
    return engine_mgr.status()


@app.post("/api/engine/setup")
def setup_engine(req: EngineSetupRequest):
    return engine_mgr.start_background_setup(download_weights=req.download_weights)


@app.post("/api/engine/unload")
def unload_engine():
    return engine_mgr.unload_model()


# --- Demo, Import & Transcription ---

@app.post("/api/demos/{demo_id}")
def load_demo_song(demo_id: str, style: str = "pop_ballad", gait: Gait = "run"):
    demo = next((d for d in DEMO_SONGS if d["id"] == demo_id), None)
    if not demo:
        raise HTTPException(status_code=404, detail="未找到指定的示例曲目")
    doc = parse_abc_to_doc(
        demo["abc"],
        title_hint=demo["title"],
        source_kind="demo",
        engine_used="内置多声部主奏谱示例",
    )
    job_id, _ = _save_job(doc)
    return _build_job_bundle(job_id, doc, ArrangeRequest(style=style, gait=gait))


@app.post("/api/import-abc")
def import_abc_score(req: AbcImportRequest):
    if not req.abc.strip():
        raise HTTPException(status_code=400, detail="ABC 曲谱内容不能为空")
    try:
        doc = parse_abc_to_doc(req.abc, title_hint=req.title)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"ABC 解析失败：{exc}") from exc
    job_id, _ = _save_job(doc)
    return _build_job_bundle(job_id, doc, ArrangeRequest(style=req.style, gait=req.gait))


@app.post("/api/transcribe")
async def transcribe_upload(
    file: UploadFile = File(...),
    engine: str = Form("auto"),
    style: str = Form("pop_ballad"),
    melody_only: bool = Form(False),
    gait: Gait = Form("run"),
):
    filename = Path(file.filename or "upload.bin").name
    ext = Path(filename).suffix.lower()
    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="上传文件为空")
    if len(raw_bytes) > 64 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="文件超过 64 MB 上限")

    title_hint = Path(filename).stem
    job_id = uuid.uuid4().hex[:12]
    job_dir = JOBS_DIR / job_id
    job_dir.mkdir(parents=True, exist_ok=True)

    try:
        if ext in (".abc", ".txt"):
            doc = parse_abc_to_doc(raw_bytes.decode("utf-8", errors="replace"), title_hint=title_hint)
        elif ext in (".mid", ".midi"):
            doc = parse_midi_bytes_to_doc(raw_bytes, title_hint=title_hint)
        elif ext in (".mp3", ".wav", ".flac", ".m4a", ".ogg", ".aac", ".mp4", ".webm"):
            safe_audio_name = f"source{ext}"
            audio_path = job_dir / safe_audio_name
            audio_path.write_bytes(raw_bytes)
            doc = _transcribe_audio_file(audio_path, job_dir, title_hint, engine, melody_only)
            doc.audio_filename = safe_audio_name
        else:
            raise HTTPException(
                status_code=400,
                detail=f"不支持的文件后缀 {ext}（支持音频 .mp3/.wav/.flac/.m4a/.ogg 或曲谱 .abc/.mid）",
            )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"解析失败：{exc}") from exc

    _save_job(doc, job_id=job_id)
    return _build_job_bundle(job_id, doc, ArrangeRequest(style=style, gait=gait))


@app.post("/api/materials/{key}/arrange")
def arrange_material(key: str, engine: str = "auto", style: str = "pop_ballad", melody_only: bool = False,
                     gait: Gait = "run"):
    """Use the server-side file directly, without a browser download/re-upload."""
    import shutil
    path, meta = material_audio(key)
    if engine not in {"auto", "sheetsage2", "dsp"} or style not in STYLE_PRESETS:
        raise HTTPException(400, "请选择有效的扒谱引擎和编配风格。")
    job_id = uuid.uuid4().hex[:12]
    job_dir = JOBS_DIR / job_id
    job_dir.mkdir(parents=True)
    audio = job_dir / ("source" + path.suffix.lower())
    try:
        shutil.copyfile(path, audio)
        doc = _transcribe_audio_file(audio, job_dir, meta.get("title") or path.stem, engine, melody_only)
        doc.audio_filename = audio.name
        _save_job(doc, job_id)
        return _build_job_bundle(job_id, doc, ArrangeRequest(style=style, gait=gait))
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(400, f"素材扒谱失败：{exc}") from exc


@app.post("/api/pipeline/audio-to-piano")
async def one_stop_audio_to_piano(
    file: UploadFile = File(...),
    engine: str = Form("auto"),
    style: str = Form("pop_ballad"),
    melody_source: str = Form("auto"),
    start_bar: int = Form(1),
    end_bar: int | None = Form(None),
    transpose: str = Form("0"),
    gait: Gait = Form("run"),
    trigger_yue2: bool = Form(False),
    yue2_style_prompt: str = Form(""),
    yue2_cot: str = Form("melody"),
    yue2_seed: int = Form(42),
):
    """One-stop orchestration endpoint: Audio -> SheetSage2 -> Symbolic Piano Arrangement (+ optional YuE2 render)."""
    bundle = await transcribe_upload(file=file, engine=engine, style=style, melody_only=(yue2_cot == "melody"), gait=gait)
    job_id = bundle["job_id"]
    tr_val: int | str = transpose if transpose in ("auto_white", "auto") else int(transpose or 0)
    arr_req = ArrangeRequest(
        style=style,
        gait=gait,
        melody_source=melody_source,
        start_bar=start_bar,
        end_bar=end_bar,
        transpose=tr_val,
    )
    bundle = arrange_job(job_id, arr_req)
    if trigger_yue2:
        prompt = yue2_style_prompt.strip() or bundle["tile_bridge"]["yue2_cover_pack"]["style_prompt"]
        render = generate_yue2_cover(
            job_id,
            YuE2GenerateRequest(style_prompt=prompt, cot_mode=yue2_cot, seed=yue2_seed),
        )
        bundle["yue2_render"] = render
    return bundle


# --- Job Arrangement, ABC Edit & Audio ---

@app.get("/api/jobs/{job_id}")
def get_job(job_id: str, style: str = "pop_ballad", restore: bool = False):
    doc, jdir = _load_job_doc(job_id)
    if restore:
        saved = _saved_settings(jdir)
        if saved:
            try:
                return _build_job_bundle(job_id, doc, ArrangeRequest(**saved))
            except ReviewError as exc:
                if saved["tile_mode"] not in ("yue2", "yue2_down","interval"):
                    raise
                saved["tile_mode"] = "protect"
                doc.warnings.append(f"{exc} 当前预览为程序版。")
                return _build_job_bundle(job_id, doc, ArrangeRequest(**saved))
    return _build_job_bundle(job_id, doc, ArrangeRequest(style=style))


@app.post("/api/jobs/{job_id}/arrange")
def arrange_job(job_id: str, req: ArrangeRequest):
    doc, jdir = _load_job_doc(job_id)
    result = _build_job_bundle(job_id, doc, req, allow_review=True)
    (jdir / "last_arrange.json").write_text(req.model_dump_json(indent=2), encoding="utf-8")
    return result


@app.post("/api/jobs/{job_id}/update-abc")
def update_job_abc(job_id: str, req: AbcImportRequest):
    old_doc, _ = _load_job_doc(job_id)
    try:
        new_doc = parse_abc_to_doc(
            req.abc,
            title_hint=req.title or old_doc.title,
            source_kind=old_doc.source_kind,
            engine_used=old_doc.engine_used + " (ABC 已微调)",
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"ABC 解析错误：{exc}") from exc
    new_doc.audio_filename = old_doc.audio_filename
    _save_job(new_doc, job_id=job_id)
    return _build_job_bundle(job_id, new_doc, ArrangeRequest(style=req.style, gait=req.gait))


@app.get("/api/jobs/{job_id}/audio")
def get_job_audio(job_id: str):
    doc, jdir = _load_job_doc(job_id)
    if not doc.audio_filename:
        raise HTTPException(status_code=404, detail="该任务不包含原始音频文件")
    audio_path = jdir / doc.audio_filename
    if not audio_path.exists():
        raise HTTPException(status_code=404, detail="原始音频文件不存在")
    mime, _ = mimetypes.guess_type(str(audio_path))
    return FileResponse(audio_path, media_type=mime or "application/octet-stream")


# --- YuE2 Style Transfer / Piano Cover Orchestration ---

@app.post("/api/jobs/{job_id}/yue2/generate")
def generate_yue2_cover(job_id: str, req: YuE2GenerateRequest):
    if tile_gpu_lock.locked():
        raise HTTPException(409, "正在处理音乐地砖任务，请稍后再渲染。")
    doc, jdir = _load_job_doc(job_id)
    if req.abc_override and req.abc_override.strip():
        abc_text = req.abc_override.strip()
    elif req.use_current_slice:
        _, arranged = _resolve_export_arrangement(job_id, None, None, None, None, None, None)
        abc_text = export_arranged_abc(doc, arranged)
    else:
        abc_text = synthesize_abc_from_doc(doc, melody_only=(req.cot_mode == "melody"))

    prompt = req.style_prompt.strip()
    if not prompt:
        saved_style = "pop_ballad"
        if (jdir / "last_arrange.json").exists():
            try:
                saved_style = json.loads((jdir / "last_arrange.json").read_text(encoding="utf-8")).get("style", "pop_ballad")
            except Exception:
                pass
        preset = STYLE_PRESETS.get(saved_style, STYLE_PRESETS["pop_ballad"])
        prompt = f"{preset['yue2_prompt']}, {int(round(doc.bpm))} BPM"

    return yue2_mgr.enqueue_render(
        job_id=job_id,
        abc_text=abc_text,
        style_prompt=prompt,
        lyrics_text=req.lyrics,
        cot_mode=req.cot_mode,
        seed=req.seed,
        output_ext=req.output_ext,
    )


@app.get("/api/jobs/{job_id}/yue2/renders")
def list_yue2_renders(job_id: str):
    _safe_job_dir(job_id)
    return {"job_id": job_id, "renders": yue2_mgr.list_renders(job_id)}


@app.get("/api/jobs/{job_id}/yue2/status/{render_id}")
def get_yue2_render_status(job_id: str, render_id: str):
    _safe_job_dir(job_id)
    info = yue2_mgr.get_render(job_id, render_id)
    if not info:
        raise HTTPException(status_code=404, detail="找不到对应的 YuE2 渲染任务")
    return info


@app.get("/api/jobs/{job_id}/yue2/audio/{render_id}")
def get_yue2_render_audio(job_id: str, render_id: str):
    _safe_job_dir(job_id)
    audio_path = yue2_mgr.get_audio_path(job_id, render_id)
    if not audio_path:
        raise HTTPException(status_code=404, detail="渲染音频尚未就绪或不存在")
    mime, _ = mimetypes.guess_type(str(audio_path))
    return FileResponse(audio_path, media_type=mime or "audio/flac", filename=audio_path.name)


@app.post("/api/jobs/{job_id}/yue2/retranscribe/{render_id}")
def retranscribe_yue2_render(job_id: str, render_id: str, engine: str = "auto", style: str = "pop_ballad",
                            gait: Gait = "run"):
    """Feed a YuE2-generated piano/style cover audio back through SheetSage2/DSP as a new job."""
    parent_doc, _ = _load_job_doc(job_id)
    audio_path = yue2_mgr.get_audio_path(job_id, render_id)
    if not audio_path:
        raise HTTPException(status_code=404, detail="找不到已生成的 YuE2 音频文件")

    new_job_id = uuid.uuid4().hex[:12]
    new_job_dir = JOBS_DIR / new_job_id
    new_job_dir.mkdir(parents=True, exist_ok=True)
    copied = new_job_dir / f"source{audio_path.suffix}"
    copied.write_bytes(audio_path.read_bytes())

    new_doc = _transcribe_audio_file(
        copied,
        new_job_dir,
        title_hint=f"{parent_doc.title} · YuE2 改编回扒",
        engine=engine,
        melody_only=False,
    )
    new_doc.audio_filename = copied.name
    _save_job(new_doc, job_id=new_job_id)
    return _build_job_bundle(new_job_id, new_doc, ArrangeRequest(style=style, gait=gait))


# --- Exporters & Star Tile Bridge ---

def _saved_settings(jdir: Path) -> dict[str, Any]:
    try:
        saved = ArrangeRequest.model_validate_json((jdir / "last_arrange.json").read_text(encoding="utf-8"))
        if saved.style == "star_tile" and "tile_mode" not in saved.model_fields_set:
            saved.tile_mode = "classic"
        return saved.model_dump()
    except (OSError, ValueError):
        return {}


def _resolve_export_arrangement(
    job_id: str,
    style: str | None,
    melody_source: str | None,
    start_bar: int | None,
    end_bar: int | None,
    transpose: str | None,
    bpm: float | None,
    gait: Gait | None = None,
    tile_mode: TileMode | None = None,
):
    doc, jdir = _load_job_doc(job_id)
    saved = _saved_settings(jdir)

    tr_val: int | str = transpose if transpose is not None else saved.get("transpose", 0)
    if isinstance(tr_val, str) and tr_val not in ("auto_white", "auto", "keep"):
        try:
            tr_val = int(tr_val)
        except ValueError:
            tr_val = 0

    arranged = arrange_lead_sheet(
        doc,
        style=style or saved.get("style", "pop_ballad"),
        gait=gait or saved.get("gait", "run"),
        tile_mode=tile_mode or saved.get("tile_mode", "protect"),
        melody_source=melody_source or saved.get("melody_source", "auto"),
        start_bar=start_bar if start_bar is not None else int(saved.get("start_bar", 1)),
        end_bar=end_bar if end_bar is not None else saved.get("end_bar"),
        transpose=tr_val,
        bpm_override=bpm if bpm is not None else saved.get("bpm"),
    )
    return doc, arranged


@app.get("/api/jobs/{job_id}/tile-payload")
def get_tile_payload(
    job_id: str,
    style: str | None = None,
    melody_source: str | None = None,
    start_bar: int | None = None,
    end_bar: int | None = None,
    transpose: str | None = None,
    bpm: float | None = None,
    gait: Gait | None = None,
    tile_mode: TileMode | None = None,
):
    doc, arranged = _resolve_export_arrangement(job_id, style, melody_source, start_bar, end_bar, transpose, bpm, gait, tile_mode)
    return export_star_tile_payload(doc, arranged)


@app.get("/api/jobs/{job_id}/export/{fmt}")
def export_file(
    job_id: str,
    fmt: str,
    style: str | None = None,
    melody_source: str | None = None,
    start_bar: int | None = None,
    end_bar: int | None = None,
    transpose: str | None = None,
    bpm: float | None = None,
    gait: Gait | None = None,
    tile_mode: TileMode | None = None,
):
    doc, arranged = _resolve_export_arrangement(job_id, style, melody_source, start_bar, end_bar, transpose, bpm, gait, tile_mode)
    safe_title = re.sub(r'[\\/:*?"<>|]+', "_", arranged.title).strip() or "score"
    bar_tag = f"_bars{arranged.start_bar}-{arranged.end_bar}"
    base_name = f"{safe_title}_{arranged.style}{bar_tag}"

    def content_disp(ext: str) -> dict[str, str]:
        quoted = urllib.parse.quote(f"{base_name}.{ext}")
        return {"Content-Disposition": f"attachment; filename=\"score.{ext}\"; filename*=UTF-8''{quoted}"}

    low_fmt = fmt.lower()
    if low_fmt in ("strict.mid","uniform.mid"):
        if low_fmt.split(".")[0] not in (arranged.tile_info or {}).get("protection",{}):
            raise HTTPException(400,"当前模式没有该版本的主旋律。")
        return Response(content=export_down_midi(arranged,low_fmt.split(".")[0]),
                        media_type="audio/midi",headers=content_disp(low_fmt))
    if low_fmt in ("mid", "midi"):
        data = export_dual_track_midi(arranged)
        return Response(content=data, media_type="audio/midi", headers=content_disp("mid"))
    if low_fmt in ("musicxml", "xml"):
        xml_str = export_piano_musicxml(arranged)
        return Response(
            content=xml_str.encode("utf-8"),
            media_type="application/vnd.recordare.musicxml+xml; charset=utf-8",
            headers=content_disp("musicxml"),
        )
    if low_fmt == "abc":
        abc_str = export_arranged_abc(doc, arranged)
        return Response(content=abc_str.encode("utf-8"), media_type="text/vnd.abc; charset=utf-8", headers=content_disp("abc"))
    if low_fmt in ("tile.json", "json", "tile"):
        payload = export_star_tile_payload(doc, arranged)
        body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        return Response(content=body, media_type="application/json; charset=utf-8", headers=content_disp("tile.json"))

    raise HTTPException(status_code=400, detail=f"不支持的导出格式：{fmt}")


if STATIC_DIR.exists():
    app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
