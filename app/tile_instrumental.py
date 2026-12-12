"""Local YuE2 worker. Run with YuE2's Python, never the web server's Torch."""
from __future__ import annotations

import gc
import inspect
import json
import math
from pathlib import Path
import re
import sys
import traceback


def normalize_sections(abc: str) -> str:
    """Translate SheetSage2 silence markers on the YuE2 input copy only.

    Even a section labelled silence can contain pickup notes. Keep its bars,
    rests, and both voices intact.
    """
    labels = list(re.finditer(r"(?m)^% ([^\r\n]+)", abc))
    changes = []
    for index, label in enumerate(labels):
        if label[1].strip().lower() != "silence":
            continue
        if len(labels) == 1:
            name = "instrumental"
        elif index == 0:
            name = "intro"
        elif index == len(labels) - 1:
            name = "outro"
        else:
            name = "interlude"
        changes.append((label, name))
    for label, name in reversed(changes):
        abc = abc[:label.start(1)] + name + abc[label.end(1):]
    return abc


def prepare(root: Path, abc: str, style: str, seed: int) -> tuple[dict, dict]:
    """Use the authors' checked voice transfer on the *original* SheetSage2 ABC."""
    sys.path.insert(0, str(root / "skills/yue2-music/instrumental/scripts"))
    from instrumental import lyric_tags, validate_request
    from instrumentalize import convert_score

    score, checks = convert_score(normalize_sections(abc), overlap="vocal", keep_chords=False)
    request = dict(id="tiles", abc=score, style=style, seed=seed,
                   cot="melody", lyrics=lyric_tags(score))
    validate_request(request)
    return request, checks


def render(folder: Path) -> None:
    cfg = json.loads((folder / "request.json").read_text(encoding="utf-8"))
    root = Path(cfg["root"])
    try:
        request, checks = prepare(root, (folder / "source.abc").read_text(encoding="utf-8"),
                                  cfg["style"], cfg["seed"])
    except (ValueError, KeyError, TypeError):
        traceback.print_exc()
        raise SystemExit(3)
    (folder / "instrumental.abc").write_text(request["abc"], encoding="utf-8")
    (folder / "transfer.json").write_text(json.dumps(checks, ensure_ascii=False), encoding="utf-8")

    sys.path.insert(0, str(root / "src"))
    import numpy as np
    import soundfile as sf
    import torch
    from yue2 import YuE2Pipeline

    # Use the local 16 GiB build's fused attention if available. Upstream
    # builds without the extra switches still accept the regular options.
    params = inspect.signature(YuE2Pipeline.__init__).parameters
    options = {"offload_ar": True, "vae_core_frames": 256,
               "nar_query_chunk_size": 1024, "nar_attention": "cudnn"}
    with YuE2Pipeline.from_pretrained(
        cfg["model"], vae=cfg["vae"], local_files_only=True,
        device="cuda", backend="torch", memory_budget_gib=16,
        **{k: v for k, v in options.items() if k in params},
    ) as pipe:
        plan = pipe.plan(**request)
        # Leave room for the instrumental ending. Do not silently use a
        # truncated render for the second transcription.
        limit = min(9000, math.ceil((checks["nominal_seconds"] * 1.25 + 10) * 25))
        semantic = pipe.generate_semantic(plan, sampling={"min_tokens": 100, "max_tokens": limit})
        if semantic.truncated:
            raise SystemExit(4)
        try:
            latents = pipe.synthesize(semantic)
        except RuntimeError as exc:
            if getattr(pipe, "nar_attention", "") != "cudnn" or not (
                isinstance(exc, torch.OutOfMemoryError) or
                any(word in str(exc).lower() for word in ("cudnn", "no available kernel", "no viable backend"))
            ):
                raise
            latents = None
        if latents is None:
            gc.collect()
            torch.cuda.empty_cache()
            pipe.nar_attention, pipe.nar_query_chunk_size = "sdpa", 256
            latents = pipe.synthesize(semantic)
        audio = pipe.decode(latents)
        if not np.isfinite(audio).all() or not np.any(audio):
            raise ValueError("YuE2 未输出有效音频。")
        sf.write(folder / "source.flac", audio, 48000, subtype="PCM_24")


if __name__ == "__main__":
    import torch
    try:
        render(Path(sys.argv[1]))
    except torch.OutOfMemoryError:
        traceback.print_exc()
        raise SystemExit(5)
