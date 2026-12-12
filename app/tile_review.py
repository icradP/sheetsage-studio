"""Local YuE2 next-pitch scoring. Keep torch out of the web service process."""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CACHE = Path(os.getenv("CACHE_DIR", ROOT / ".cache")) / "tile-review"
LOCK = threading.Lock()


class ReviewError(Exception):
    pass


def make_windows(notes, path, bars, bpm, options, *, overlap=4):
    """Supply up to eight preceding bars and score all requested onsets in a block."""
    letters = dict(zip((60,62,64,65,67,69,71,72), "CDEFGABc"))
    rows = [[] for _ in bars]
    b = 0
    for i, n in enumerate(notes):
        while b+1 < len(bars) and n.beat >= bars[b].end_beat - 1e-6:
            b += 1
        rows[b].append((i, n))
    windows = []
    for start in range(0, len(bars), 8):
        end = min(len(bars), start+8)
        if not any(i in options for row in rows[start:end] for i,_ in row):
            continue
        first = max(0, start-overlap)
        pieces, slots = [], []
        for k in range(first,end):
            bar = bars[k]
            ticks = round((bar.end_beat-bar.start_beat)*8)
            cursor = 0
            for i,n in rows[k]:
                offset = round((n.beat-bar.start_beat)*8)
                if offset > cursor:
                    pieces.append("z"+str(offset-cursor))
                if k >= start and i in options:
                    slots.append((len(pieces),i))
                length = max(1,min(ticks-offset, round(n.duration*8)))
                pieces.append(letters[path[i]] + str(length))
                cursor = offset + length
            if ticks>cursor:
                pieces.append("z"+str(ticks-cursor))
            pieces.append("|")
        meter = max(1,round((bars[start].end_beat-bars[start].start_beat)*8))
        denominator = math.gcd(meter, 8)
        windows.append(dict(pieces=pieces,slots=slots, meter=f"{meter//denominator}/{32//denominator}",
                            measures=end-first))
    return dict(version=1,bpm=round(bpm),windows=windows)


def candidate_job(notes, candidates, bars, bpm):
    """Teacher-force complete alternatives with the original passage as prefix."""
    from .parsers import _midi_to_abc_token
    count = len(notes)
    windows = []
    for j, path in enumerate(candidates):
        for window in make_windows(notes, path, bars, bpm, range(count), overlap=0)["windows"]:
            slots = window["slots"]
            # Bound attention memory even for dense unmetered MIDI passages.
            for start in range(0, len(slots), 128):
                group = slots[start:start+128]
                left = group[0][0] if start else 0
                right = slots[start+128][0] if start+128<len(slots) else len(window["pieces"])
                pieces = window["pieces"][left:right]
                source = pieces.copy()
                for pos,i in group:
                    source[pos-left] = _midi_to_abc_token(notes[i].midi,1) + source[pos-left][1:]
                windows.append(dict(window,source="".join(source),pieces=pieces,
                                    slots=[(pos-left,j*count+i) for pos,i in group]))
    return dict(version=2,bpm=round(bpm),windows=windows)


def cached_review(notes, path, bars, bpm, shift, options, *, run=False, busy=False, candidates=None, local=False):
    if local:
        job = candidate_job(notes,[path],bars,bpm)
        wanted=set(options)
        for w in job['windows']:
            w["slots"]=[slot for slot in w["slots"] if slot[1] in wanted]
        job["windows"]=[w for w in job["windows"] if w["slots"]]
        job["version"]=3
    elif candidates is None:
        job = make_windows(notes, path, bars, bpm, options)
    else:
        job = candidate_job(notes, candidates, bars, bpm)
        options = range(len(notes)*len(candidates))
    data = json.dumps(job, separators=(',',':')).encode()
    target = CACHE / (hashlib.sha256(data).hexdigest()+".json")

    def read(file):
        scores = {int(i): row for i,row in json.loads(file.read_bytes()).items()}
        if set(scores) != set(options) or any(len(row)!=8 or not all(map(math.isfinite,row))
                                             for row in scores.values()):
            raise ValueError("Invalid YuE2 output")
        return scores

    if target.is_file():
        try:
            return read(target)
        except (ValueError, OSError, TypeError):
            pass
    if not run:
        raise ReviewError("未找到本次乐谱的复核结果，请在编配页重新应用 YuE2 复核。")
    repo = Path(os.getenv("TILE_YUE2_ROOT", ROOT.parent / "yue2"))
    python = repo / (".venv/Scripts/python.exe" if os.name=="nt" else ".venv/bin/python")
    if not python.is_file() or not Path(os.getenv("YUE2_TILES_MODEL") or repo/"models/mot").is_dir():
        raise ReviewError("未找到本地 YuE2 环境或模型，可先使用通用程序移调。")
    if busy or not LOCK.acquire(blocking=False):
        raise ReviewError("YuE2 正忙，请稍后再试或使用通用程序移调。")
    try:
        CACHE.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=CACHE) as tmp:
            request, output = Path(tmp)/"in.json", Path(tmp)/"out.json"
            request.write_bytes(data)
            proc = subprocess.run([str(python), "-B", str(Path(__file__).resolve()),str(request),str(output)],
                                  cwd=repo, timeout=300, capture_output=True,
                                  env={**os.environ,"PYTHONUTF8":"1","HF_HUB_OFFLINE":"1"},
                                  creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            if proc.returncode:
                logging.error("YuE2: %s",proc.stderr.decode(errors="replace")[-1500:])
                raise ReviewError("本地 YuE2 复核失败，请检查模型和可用显存，或使用通用程序移调。")
            result = read(output)
            output.replace(target)
            return result
    except (OSError, ValueError, TypeError, subprocess.TimeoutExpired) as exc:
        raise ReviewError("YuE2 未能完成复核，可缩小小节范围重试。") from exc
    finally:
        LOCK.release()


def score(job):
    import torch
    from yue2 import YuE2Pipeline
    from yue2.protocol import SongRequest, token_prefixes
    bpm = job['bpm']
    results = {}
    with torch.inference_mode(), YuE2Pipeline.from_pretrained(
            os.getenv("YUE2_TILES_MODEL") or str(Path.cwd()/"models/mot"),
            vae=os.getenv("YUE2_TILES_VAE") or str(Path.cwd()/"models/vae"),
            local_files_only=True, backend="torch", device="cuda", memory_budget_gib=16) as pipe:
        tok, model = pipe.tokenizer, pipe._load_model()
        pitches = [tok.encode(c) for c in "CDEFGABc"]
        if any(len(x)!=1 for x in pitches):
            raise ValueError("Unsupported pitch tokens")
        keys = torch.tensor([x[0] for x in pitches], device=model.device)
        down = job["version"] in (2,3)
        req = SongRequest(style=(f"Instrumental piano, repeat the same melody in a lower key, "
                                 f"preserve rhythm and melodic contour, C4 to C5, {bpm} BPM" if down else
                                 f"instrumental, clear piano melody, one octave C4 to C5, {bpm} BPM"),
                          lyrics="[Chorus]\n\n[Chorus]\n" if down else "[Chorus]\n", cot="melody")
        if job["version"] == 3:
            req=SongRequest(style=f"Instrumental piano reprise, preserve the original intervals, recurring motifs and rhythm, adapt only difficult phrases to C4 to C5, {bpm} BPM",
                            lyrics="[Chorus]\n\n[Chorus]\n",cot="melody")
        for window in job['windows']:
            header = (f'X:1\nT:\nM:{window["meter"]}\nL:1/32\nQ:1/4={bpm}\n'
                      'V: Vocal clef=treble name="Vocal Melody" snm="Vocal"\n'
                      'V: Ins clef=treble name="Ins Melody" snm="Inst."\n'
                      f'K:C\n% chorus\nV: Vocal\nZ{window["measures"]}|\nV: Ins\n')
            if down:
                header += (window["source"] + '\n% chorus\nV: Vocal\n'
                           f'Z{window["measures"]}|\nV: Ins\n')
            ids = token_prefixes(req,tok) + tok.encode(header)
            slots = dict(window["slots"])
            positions = []
            for j, piece in enumerate(window['pieces']):
                if j in slots:
                    positions.append(len(ids)-1)
                ids.extend(tok.encode(piece))
            state = model(torch.tensor([ids],device=model.device),use_cache=False,
                          logits_to_keep=torch.tensor(positions,device=model.device))
            rows = state.logits[0].index_select(1,keys).float().cpu().tolist()
            results.update(zip(slots.values(),rows))
    return results


if __name__ == "__main__":
    result = score(json.loads(Path(sys.argv[1]).read_bytes()))
    Path(sys.argv[2]).write_text(json.dumps(result,allow_nan=False),encoding="utf-8")
