"""Run searches and downloads in the optional media environment, away from Torch."""

from __future__ import annotations

import json
from pathlib import Path
import re
import sys
import tempfile
from urllib.parse import urlsplit
import uuid

if __package__:
    from . import material_lyrics
else:
    import material_lyrics

SOURCES = {
    "KuwoMusicClient": "酷我",
    "NeteaseMusicClient": "网易云",
    "QQMusicClient": "QQ 音乐",
    "MiguMusicClient": "咪咕音乐",
    "QianqianMusicClient": "千千音乐",
    "JamendoMusicClient": "Jamendo",
    "OpenGameArtMusicClient": "OpenGameArt",
    "WikimediaCommonsMusicClient": "维基共享资源",
    "CCMixterMusicClient": "ccMixter",
}
AUDIO_EXTENSIONS = {
    ".mp3",
    ".flac",
    ".wav",
    ".m4a",
    ".ogg",
    ".aac",
    ".webm",
    ".mp4",
    ".opus",
}
MAX_BYTES = 64 * 1024 * 1024


def client(source: str):
    from musicdl import musicdl

    if source not in SOURCES:
        raise ValueError("无效的音乐平台")
    # The process runs inside a temporary job folder. Only the selected catalog
    # fields below should survive this call, never the provider's raw log.
    return musicdl.MusicClient(
        music_sources=[source],
        init_music_clients_cfg={
            source: dict(
                search_size_per_source=10,
                max_retries=1,
                work_dir="cache",
                disable_print=True,
            )
        },
        requests_overrides={source: {"timeout": (5, 15)}},
    )


def media_url(url: str) -> str:
    if not isinstance(url, str):
        return ""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return ""
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        return ""
    return parsed._replace(scheme="https").geturl()


def track(song: dict) -> dict | None:
    raw = song.get("raw_data")
    if not isinstance(raw, dict):
        raw = {}
    search = raw.get("search") if isinstance(raw.get("search"), dict) else {}
    download = raw.get("download") if isinstance(raw.get("download"), dict) else {}
    url, ext = song.get("download_url"), song.get("ext") or ""
    # Some archives offer the same recording in multiple encodings.
    for file in download.get("files") or []:
        if (
            isinstance(file, dict)
            and file.get("ext") == ".mp3"
            and file.get("url")
            and not file.get("is_transcoded_preview")
        ):
            url, ext = file["url"], "mp3"
            break
    ext = "." + str(ext).lower().lstrip(".")
    url = media_url(url)
    if (
        not url
        or ext not in AUDIO_EXTENSIONS
        or (song.get("protocol") or "HTTP").upper() != "HTTP"
    ):
        return None
    return dict(
        download_url=url,
        ext=ext,
        lyric=song.get("lyric"),
        origin=search.get("page_url"),
        license=download.get("licenses"),
    )


def search(base: Path, keyword: str, source: str) -> dict:
    songs = client(source).search(keyword=keyword).get(source, [])
    catalog = base / ("catalog_" + uuid.uuid4().hex)
    catalog.mkdir()
    rows = []
    for song in songs[:10]:
        data = song.todict()
        entry = track(data)
        if not entry:
            continue
        row = dict(
            id=uuid.uuid4().hex,
            title=str(data.get("song_name") or ""),
            artist=str(data.get("singers") or ""),
            album=str(data.get("album") or ""),
            duration=str(data.get("duration") or ""),
            source=source,
        )
        (catalog / (row["id"] + ".json")).write_text(
            json.dumps(entry, ensure_ascii=False), encoding="utf-8"
        )
        rows.append(row)
    (catalog / "index.json").write_text(
        json.dumps(rows, ensure_ascii=False), encoding="utf-8"
    )
    return dict(catalog=catalog.name, rows=rows)


def read_json(folder: Path, name: str) -> dict | list:
    file = (folder / name).resolve()
    if file.parent != folder:
        raise ValueError("素材路径无效")
    return json.loads(file.read_text(encoding="utf-8"))


def download(base: Path, catalog: str, id: str) -> dict:
    import requests

    folder = (base / catalog).resolve()
    if (
        folder.parent != base
        or not re.fullmatch("catalog_[0-9a-f]{32}", catalog)
        or not re.fullmatch("[0-9a-f]{32}", id)
    ):
        raise ValueError("无效素材索引")
    row = next(item for item in read_json(folder, "index.json") if item["id"] == id)
    entry = read_json(folder, id + ".json")
    # Existing shared catalogs used musicdl's full record rather than a shortlist.
    if "raw_data" in entry:
        entry = track(entry)
    if (
        not entry
        or entry.get("ext") not in AUDIO_EXTENSIONS
        or not media_url(entry.get("download_url"))
    ):
        raise ValueError("没有可用的音频")
    source = row["source"]
    provider = client(source).music_clients[source]
    headers = provider.default_download_headers or provider.default_headers or {}
    target = base / ("item_" + uuid.uuid4().hex)
    name = "audio" + entry["ext"]
    with tempfile.TemporaryDirectory(dir=base, prefix="incoming_") as tmp:
        audio = Path(tmp) / name
        with requests.get(
            media_url(entry["download_url"]),
            headers=headers,
            stream=True,
            timeout=(5, 20),
        ) as response:
            response.raise_for_status()
            if (
                response.headers.get("Content-Type", "")
                .lower()
                .startswith(("text/", "application/json"))
                or int(response.headers.get("Content-Length") or 0) > MAX_BYTES
            ):
                raise ValueError("音频格式无效或超过大小限制")
            with audio.open("xb") as stream:
                for chunk in response.iter_content(65536):
                    if stream.tell() + len(chunk) > MAX_BYTES:
                        raise ValueError("音频超过大小限制")
                    stream.write(chunk)
                if not stream.tell():
                    raise ValueError("来源返回空文件")
        metadata = dict(
            row,
            path=str(target / name),
            origin=entry.get("origin"),
            license=entry.get("license"),
        )
        target.mkdir()
        audio.replace(target / name)
    lyric = entry.get("lyric")
    if isinstance(lyric, str) and lyric.strip() not in material_lyrics.EMPTY:
        (target / name).with_suffix(".lrc").write_text(lyric, encoding="utf-8")
    material_lyrics.save_lyrics(metadata)
    material_lyrics.write_metadata(target / "material.json", metadata)
    return {"path": metadata["path"]}


def fetch_lyrics(base: Path, key: str) -> dict:
    folder = (base / key).resolve()
    if folder.parent != base or not re.fullmatch("item_[0-9a-f]{32}", key):
        raise ValueError("无效素材")
    metadata = read_json(folder, "material.json")
    audio = Path(metadata["path"]).resolve()
    if audio.parent != folder or not audio.is_file():
        raise ValueError("素材路径无效")
    result = material_lyrics.save_lyrics(metadata, fetch=True)
    material_lyrics.write_metadata(folder / "material.json", metadata)
    return result


def run(base: Path, req: dict) -> dict:
    if req["action"] == "search":
        return search(base, req["keyword"], req["source"])
    if req["action"] == "download":
        return download(base, req["catalog"], req["id"])
    if req["action"] == "lyrics":
        return fetch_lyrics(base, req["key"])
    raise ValueError("未知操作")


if __name__ == "__main__":
    base, request, result = map(Path, sys.argv[1:4])
    try:
        value = run(base.resolve(), json.loads(request.read_text(encoding="utf-8")))
        result.write_text(
            json.dumps({"ok": True, "result": value}, ensure_ascii=False),
            encoding="utf-8",
        )
    except Exception:
        result.write_text('{"ok":false}', encoding="utf-8")
        raise
