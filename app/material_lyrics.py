"""Persist provider lyrics independently of audio downloads and UI sessions."""

import re
import json
import uuid
import hashlib
from pathlib import Path

EMPTY = {"", "null", "none", "NULL", "None"}


def clean_singing_lyrics(raw, title="", artist="", language="original"):
    if language not in {"original", "chinese", "both"}:
        raise ValueError("请选择原文、中文或双语。")
    credits = re.compile(
        r"^(?:音乐制作|音乐总监|演唱|歌手|弦乐监制|弦乐演奏|弦乐录音|弦乐编写|人声录音|人声编辑|配唱制作|录音棚|录音室|音乐发行|音乐出品|制作统筹|艺人统筹|特别鸣谢|作词|作曲|词曲|编曲|制作人|出品人|录音|录音师|混音|混音师|母带|监制|和声|吉他|贝斯|鼓|钢琴|发行|出品|版权|词|曲|Lyrics\s+by|Composed\s+by|Arranged\s+by|Producer|Copyright)\s*[:：]",
        re.I,
    )
    lines = []
    begun = False
    for original in raw.replace("\r\n", "\n").splitlines():
        line = re.sub(r"\[\d{1,3}:\d{2}(?:[.:]\d+)?\]", "", original).strip()
        line = re.sub(r"<\d{1,3}:\d{2}(?:[.:]\d+)?>", "", line).strip()
        if (
            not line
            or re.match(r"^\[[A-Za-z][\w-]*:[^\]]*\]$", line)
            or credits.match(line)
        ):
            continue
        tag = bool(
            re.fullmatch(
                r"\[(?:Verse|Chorus|Bridge|Intro|Outro|Interlude|Instrumental|Pre-Chorus|主歌|副歌|桥段|前奏|间奏|尾奏|器乐)(?:\s*\d+)?\]",
                line,
                re.I,
            )
        )
        if not begun and not tag:
            if line in {title, artist, f"{artist} - {title}"} or (
                title and re.match(re.escape(title) + r"\s*[-–—]\s*", line)
            ):
                continue
            if re.search(r"\s[-–—]\s.*(?:/|乐团|STUDIO|HOYO-MiX)", line, re.I):
                continue
        if not tag:
            begun = True
        lines.append((line, tag))

    def script(line):
        chinese = len(re.findall(r"[\u4e00-\u9fff]", line))
        latin = len(re.findall(r"[A-Za-z]", line))
        return (
            "zh"
            if chinese >= 2 and chinese >= latin
            else "en"
            if latin >= 2 and not chinese
            else "other"
        )

    words = [(i, script(line)) for i, (line, tag) in enumerate(lines) if not tag]
    # Alternating whole lines strongly suggest parallel translation, not isolated code switching.
    primary = next((s for _, s in words if s in {"en", "zh"}), "other")
    secondary = "zh" if primary == "en" else "en"
    pairs = []
    n = 0
    while n + 1 < len(words):
        if words[n][1] == primary and words[n + 1][1] == secondary:
            pairs.append((words[n][0], words[n + 1][0]))
            n += 2
        else:
            n += 1
    recognized = sum(s in {"en", "zh"} for _, s in words)
    parallel = len(pairs) >= 4 and len(pairs) * 2 / max(1, recognized) >= 0.65
    removed = set()
    if language == "original" and parallel:
        removed = {second for _, second in pairs}
    elif language == "chinese":
        removed = {i for i, s in words if s == "en"}
    result = []
    for i, (line, tag) in enumerate(lines):
        if i in removed:
            continue
        result.append((line, tag))
    return "\n".join(line for line, _ in result), dict(
        translation_detected=parallel, removed_lines=len(removed), language=language
    )


SECTION_NAMES = {
    "intro",
    "verse",
    "pre-chorus",
    "chorus",
    "bridge",
    "interlude",
    "outro",
    "instrumental",
}


def lyric_lines(text):
    return [
        line.strip()
        for line in text.splitlines()
        if line.strip()
        and not re.fullmatch(
            r"\[(?:intro|verse|pre-chorus|chorus|bridge|interlude|outro|instrumental|主歌|副歌|桥段|前奏|间奏|尾奏|器乐)(?:\s*\d+)?\]",
            line.strip(),
            re.I,
        )
    ]


def lyric_fingerprint(lines):
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def repetitions(lines, minimum):
    """Longest non-overlapping repeated sequence at each line, capped at eight."""
    normalized = [re.sub(r"[\W_]+", "", line).casefold() for line in lines]
    matches = {}
    for size in range(minimum, min(8, len(lines) // 2) + 1):
        positions = {}
        for i in range(len(lines) - size + 1):
            phrase = tuple(normalized[i : i + size])
            if all(phrase):
                positions.setdefault(phrase, []).append(i)
        for indexes in positions.values():
            for i in indexes:
                if i - indexes[0] >= size or indexes[-1] - i >= size:
                    matches[i] = size
    return matches


def arrange_sections(text, structure="dj", plan=None):
    """Propose full arrangements, keeping every lyric line in its original order."""
    lines = lyric_lines(text)
    if not lines:
        raise ValueError("没有可用于编排的歌词。")
    sections = []

    def add(label, start, end):
        sections.append(dict(tag=label, start=start, end=end))

    if isinstance(plan, dict) and plan.get("lyrics_sha256") == lyric_fingerprint(lines):
        sections = plan["sections"]
    else:
        hooks = repetitions(lines, minimum=4)
        add("intro", 0, 0)
        i = 0
        chorus_count = 0
        while i < len(lines):
            if i in hooks:
                end = i + hooks[i]
                add("chorus", i, end)
                i = end
                chorus_count += 1
                if structure == "dj":
                    add("instrumental", i, i)
                if i < len(lines) and i not in hooks:
                    add("interlude", i, i)
            else:
                end = i + 1
                while end < len(lines) and end not in hooks:
                    end += 1
                if end < len(lines):
                    build = max(i, end - min(2, end - i))
                    if build > i:
                        add("verse", i, build)
                    add("pre-chorus", build, end)
                elif chorus_count and end - i >= 4:
                    split = i + (end - i) // 2
                    add("bridge", i, split)
                    add("pre-chorus", split, end)
                    if structure == "dj":
                        add("instrumental", end, end)
                else:
                    add("verse" if not chorus_count else "bridge", i, end)
                i = end
        add("outro", len(lines), len(lines))
    cursor = 0
    rendered = []
    for section in sections:
        label = section["tag"]
        start = section["start"]
        end = section["end"]
        if (
            label not in SECTION_NAMES
            or not isinstance(start, int)
            or not isinstance(end, int)
            or start != cursor
            or not start <= end <= len(lines)
        ):
            raise ValueError("段落编排不连续，不能遗漏或重排歌词。")
        rendered.append(
            "["
            + label
            + "]"
            + ("\n" + "\n".join(lines[start:end]) if end > start else "")
        )
        cursor = end
    if cursor != len(lines):
        raise ValueError("段落编排遗漏了歌词。")
    output = "\n\n".join(rendered)
    if lyric_lines(output) != lines:
        raise ValueError("编排改变了歌词。")
    return output


def segment_lyrics(raw, structure="song", plan=None):
    """Group the cleaned lyrics, keeping the original order of all sung lines."""
    if structure not in {"song", "dj", "preserve"}:
        raise ValueError("请选择完整歌曲、DJ 或保留原标签。")
    if structure == "dj":
        return arrange_sections(raw, "dj", plan)
    aliases = {
        "主歌": "Verse",
        "副歌": "Chorus",
        "桥段": "Bridge",
        "前奏": "Intro",
        "间奏": "Interlude",
        "尾奏": "Outro",
        "器乐": "Instrumental",
    }
    cleaned = []
    for line in raw.splitlines():
        match = re.fullmatch(
            r"\[\s*(Verse|Chorus|Bridge|Intro|Outro|Interlude|Instrumental|Pre-Chorus|主歌|副歌|桥段|前奏|间奏|尾奏|器乐)(?:\s*\d+)?\s*\]",
            line,
            re.I,
        )
        if match:
            name = match.group(1)
            cleaned.append("[" + aliases.get(name, name.title()) + "]")
        else:
            cleaned.append(line)
    if not cleaned:
        raise ValueError("去掉时间标签和署名后没有可用歌词。")
    known_tags = {f"[{tag.title()}]" for tag in SECTION_NAMES}
    if any(line in known_tags for line in cleaned):
        # Honor existing labels rather than replacing the user's intended structure.
        out = []
        if not cleaned[0].startswith("["):
            out.append("[Verse]")
        for line in cleaned:
            if line.startswith("[") and out:
                out.append("")
            out.append(line)
        return "\n".join(out).strip()
    if structure == "song":
        return arrange_sections(raw, "song")
    repeats = repetitions(cleaned, minimum=2)
    sections = []
    i = 0
    while i < len(cleaned):
        if i in repeats:
            size = repeats[i]
            label = "Chorus"
        else:
            size = 1
            while size < 4 and i + size < len(cleaned) and i + size not in repeats:
                size += 1
            label = "Verse"
        sections.append("[" + label + "]\n" + "\n".join(cleaned[i : i + size]))
        i += size
    return "\n\n".join(sections)


def write_metadata(path, metadata):
    path = Path(path)
    if path.is_file() and json.loads(path.read_text(encoding="utf-8")) == metadata:
        return
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    temp.write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    temp.replace(path)


def plain_lyrics(raw):
    lines = []
    for line in raw.replace("\r\n", "\n").splitlines():
        if re.match(r"^\s*\[[A-Za-z][\w-]*:[^\]]*\]\s*$", line):
            continue
        line = re.sub(r"\[\d{1,3}:\d{2}(?:[.:]\d+)?\]", "", line)
        line = re.sub(r"<\d{1,3}:\d{2}(?:[.:]\d+)?>", "", line).strip()
        if line:
            lines.append(line)
    return "\n".join(lines)


def save_lyrics(metadata, fetch=False):
    audio = Path(metadata["path"]).resolve()
    raw_path = audio.with_suffix(".lrc")
    if raw_path.is_symlink() or audio.with_suffix(".lyrics.txt").is_symlink():
        raise ValueError("歌词路径无效。")
    raw = raw_path.read_text(encoding="utf-8-sig") if raw_path.is_file() else ""
    source = metadata.get("lyrics_source") or metadata.get("source", "")
    if raw.strip() in EMPTY:
        details = metadata.get("source_metadata") or {}
        raw = details.get("lyric") or ""
    if not isinstance(raw, str):
        raw = ""
    state = "missing"
    error = ""
    if raw.strip() in EMPTY and fetch:
        import requests

        title, artist = metadata.get("title", ""), metadata.get("artist", "")
        if title and artist:
            try:
                response = requests.get(
                    "https://lrclib.net/api/get",
                    params={"track_name": title, "artist_name": artist},
                    headers={"User-Agent": "LocalMusicWorkspace/1.0"},
                    timeout=(5, 12),
                )
                if response.status_code == 404:
                    error = "该来源暂未找到匹配歌词。"
                else:
                    response.raise_for_status()
                    data = response.json()
                    # Use exact title + artist endpoint; never silently take the first fuzzy search hit.
                    source = "https://lrclib.net/api/get/" + str(data["id"])
                    if data.get("instrumental"):
                        state = "instrumental"
                    raw = data.get("syncedLyrics") or data.get("plainLyrics") or ""
            except Exception:
                error = "歌词来源暂时不可用，可稍后重试或上传自己的 LRC / TXT。"
        else:
            error = "缺少歌名或歌手，请上传 LRC / TXT。"
    text = plain_lyrics(raw) if raw.strip() not in EMPTY else ""
    if text:
        state = "available"
        if re.search(
            r"(?im)^(?:\[?instrumental\]?|纯音乐.*|.*没有填词的纯音乐.*|.*纯音乐[，,].*欣赏.*)$",
            text,
        ):
            state = "instrumental"
        raw_path.write_text(raw.strip() + "\n", encoding="utf-8")
        text_path = audio.with_suffix(".lyrics.txt")
        text_path.write_text(text + "\n", encoding="utf-8")
        metadata.update(lyrics_path=str(raw_path), lyrics_text_path=str(text_path))
    else:
        # Retain a previously confirmed instrumental result across refreshes.
        if metadata.get("lyrics_status") == "instrumental":
            state = "instrumental"
    metadata.update(lyrics_status=state, lyrics_source=source)
    return dict(status=state, error=error)
