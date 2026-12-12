"""Optional local music library and search. The studio needs no Gradio service."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
from typing import Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import material_lyrics
from .media_worker import AUDIO_EXTENSIONS, SOURCES

router = APIRouter(prefix="/api/materials")
ROOT = Path(__file__).resolve().parents[1]
WORKER = Path(__file__).with_name("media_worker.py")
WORKERS = threading.BoundedSemaphore(2)


def workspace() -> Path | None:
    value = os.getenv("MUSIC_WORKSPACE", "").strip()
    return (ROOT / value).resolve() if value else None


def library() -> Path:
    root = workspace()
    return (root / "outputs/materials" if root else ROOT / "data/materials").resolve()


def worker_python() -> Path:
    relative = Path("media/.venv") / (
        "Scripts/python.exe" if os.name == "nt" else "bin/python"
    )
    root = workspace()
    if root and (root / relative).is_file():
        return root / relative
    return ROOT / relative


def material_audio(key: str) -> tuple[Path, dict]:
    base = library()
    if not re.fullmatch(r"item_[0-9a-f]{32}", key):
        raise HTTPException(400, "无效的素材编号。")
    folder = (base / key).resolve()
    entry = (folder / "material.json").resolve()
    if folder.parent != base or entry.parent != folder or not entry.is_file():
        raise HTTPException(404, "素材不存在，请刷新素材库。")
    try:
        meta = json.loads(entry.read_text(encoding="utf-8"))
        path = Path(meta["path"]).resolve()
        if (
            path.parent != folder
            or not path.is_file()
            or not path.stat().st_size
            or path.suffix.lower() not in AUDIO_EXTENSIONS
        ):
            raise HTTPException(404, "素材音频不可用。")
        return path, meta
    except (ValueError, OSError, TypeError, KeyError) as exc:
        raise HTTPException(422, "素材信息不完整。") from exc


def summary(key: str) -> dict:
    path, meta = material_audio(key)
    return {
        "key": key,
        "title": meta.get("title") or path.stem,
        "artist": meta.get("artist") or "",
        "source": SOURCES.get(meta.get("source"), meta.get("source", "")),
        "duration": meta.get("duration") or "",
        "lyrics_status": meta.get("lyrics_status", "missing"),
        "format": path.suffix[1:].upper(),
    }


@router.get("")
def listing():
    online = worker_python().is_file() and WORKER.is_file()
    items = []
    for entry in sorted(
        library().glob("item_*/material.json"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    ):
        try:
            items.append(summary(entry.parent.name))
        except HTTPException:
            continue  # Skip unfinished or moved downloads.
    return {"items": items, "sources": SOURCES if online else {}}


def invoke(request: dict) -> dict:
    python = worker_python()
    if not python.is_file() or not WORKER.is_file():
        raise HTTPException(503, "未配置本地素材服务，请使用已下载的素材或上传音频。")
    if not WORKERS.acquire(blocking=False):
        raise HTTPException(429, "素材服务繁忙，请稍后重试。")
    try:
        base = library()
        base.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base, prefix="job_") as tmp:
            job = Path(tmp)
            req, result = job / "request.json", job / "result.json"
            req.write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")
            subprocess.run(
                [str(python), str(WORKER), str(base), str(req), str(result)],
                cwd=job,
                env=dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8"),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=180,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            data = json.loads(result.read_text(encoding="utf-8"))
        if not data.get("ok"):
            raise HTTPException(502, "来源暂时不可用，请重新搜索或更换平台。")
        return data["result"]
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(504, "来源响应超时，请更换平台。") from exc
    except (ValueError, OSError, KeyError) as exc:
        raise HTTPException(
            502, "素材服务未返回有效结果，请检查本地素材环境。"
        ) from exc
    finally:
        WORKERS.release()


class Search(BaseModel):
    keyword: str = Field(min_length=1, max_length=120)
    source: str


class Download(BaseModel):
    catalog: str = Field(pattern=r"^catalog_[0-9a-f]{32}$")
    id: str = Field(pattern=r"^[0-9a-f]{32}$")


@router.post("/search")
def search(req: Search):
    if req.source not in SOURCES or not req.keyword.strip():
        raise HTTPException(400, "请填写歌名或歌手，并选择来源。")
    return invoke(dict(action="search", keyword=req.keyword.strip(), source=req.source))


@router.post("/download")
def download(req: Download):
    catalog = (library() / req.catalog).resolve()
    if catalog.parent != library() or not (catalog / (req.id + ".json")).is_file():
        raise HTTPException(404, "搜索记录已失效，请重新搜索。")
    item = invoke(dict(action="download", catalog=req.catalog, id=req.id))
    return summary(Path(item["path"]).parent.name)


@router.get("/{key}/audio")
def audio(key: str):
    path, _ = material_audio(key)
    return FileResponse(path, filename=path.name, content_disposition_type="inline")


@router.get("/{key}/lyrics")
def lyrics(
    key: str,
    language: Literal["original", "chinese", "both"] = "original",
    structure: Literal["song", "dj", "preserve"] = "song",
):
    path, meta = material_audio(key)
    if meta.get("lyrics_status") == "instrumental":
        return {
            "status": "instrumental",
            "text": "[Instrumental]",
            "message": "来源标注为纯音乐，可直接进行器乐编配。",
        }
    lrc = path.with_suffix(".lrc").resolve()
    raw = (
        lrc.read_text(encoding="utf-8-sig")
        if lrc.parent == path.parent and lrc.is_file()
        else (meta.get("source_metadata") or {}).get("lyric")
    )
    if not isinstance(raw, str) or raw.strip().lower() in {"", "none", "null"}:
        return {
            "status": "missing",
            "text": "",
            "message": "暂无歌词，可补取或直接粘贴。",
        }
    args = (raw, meta.get("title", ""), meta.get("artist", ""), language)
    plan = None
    if structure == "dj":
        saved = path.parent / "dj_arrangement.json"
        if saved.is_file() and not saved.is_symlink():
            try:
                plan = json.loads(saved.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass  # The original lyrics are still usable.
    try:
        clean, report = material_lyrics.clean_singing_lyrics(*args)
        text = material_lyrics.segment_lyrics(clean, structure, plan)
    except (KeyError, TypeError, ValueError) as exc:
        return {"status": "empty", "text": "", "message": str(exc)}
    removed = report["removed_lines"]
    return {
        "status": "available",
        "text": text,
        "message": f"已整理歌词，过滤 {removed} 行译文或其他语言。",
    }


@router.post("/{key}/lyrics")
def fetch_lyrics(key: str):
    material_audio(key)
    result = invoke(dict(action="lyrics", key=key))
    return {"status": result["status"], "message": result.get("error") or ""}
