#!/usr/bin/env python3
"""
独立 YuE2 风格翻唱 / 钢琴重绘桥接脚本。

用途：
  在 Windows RTX 5070 Ti 机器上，使用你已经部署好的独立 YuE2 Python 虚拟环境运行本脚本，
  与 SheetSage2 主服务环境完全隔离，避免 torch / transformers / flash-attn 版本冲突。

如果你本机的 YuE2 使用了自定义入口函数或参数签名，只需直接修改下方 run_yue2_cover() 即可。
"""
from __future__ import annotations

import argparse
from pathlib import Path
import sys
import traceback


def run_yue2_cover(
    model_path: str,
    abc_text: str,
    lyrics_text: str,
    style_prompt: str,
    cot_mode: str,
    seed: int,
    output_path: Path,
    repo_dir: str = "",
) -> None:
    if repo_dir:
        repo_p = Path(repo_dir).resolve()
        if str(repo_p) not in sys.path:
            sys.path.insert(0, str(repo_p))

    import torch

    device = "cuda" if torch.cuda.is_available() else "cpu"
    print(f"[YuE2 Bridge] device={device}, model={model_path}, cot={cot_mode}, seed={seed}", flush=True)

    # 优先适配标准 m-a-p/YuE2 Python Pipeline 接口；
    # 若你的本地部署使用的是其他入口（例如 infer.py / ComfyUI / 自定义类），可在此替换。
    try:
        from yue2 import YuE2Pipeline  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "当前 Python 环境未能 import yue2.YuE2Pipeline。"
            "请确认 YUE2_PYTHON 指向你本地已验证的 YuE2 虚拟环境，"
            "或在 scripts/yue2_cover_bridge.py 中替换为你的本地推理调用。"
        ) from exc

    pipe = YuE2Pipeline.from_pretrained(model_path, device=device)
    kwargs = {
        "style": style_prompt,
        "lyrics": lyrics_text,
        "abc": abc_text,
        "cot": cot_mode,
        "seed": seed,
    }
    song = pipe(**kwargs)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    song.save(str(output_path))
    print(f"[YuE2 Bridge] 生成完成 -> {output_path}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="SheetSage2 -> YuE2 本地推理桥接脚本")
    parser.add_argument("--model", default="m-a-p/YuE2-3B", help="YuE2 模型 ID 或本地目录")
    parser.add_argument("--repo-dir", default="", help="可选：本地 YuE2 代码仓库目录")
    parser.add_argument("--abc", required=True, help="输入的 ABC 乐谱文件路径")
    parser.add_argument("--lyrics", default="", help="输入的歌词文本文件路径（可为空）")
    parser.add_argument("--style", required=True, help="目标风格提示词（如 Solo acoustic grand piano...）")
    parser.add_argument("--cot", default="melody", choices=["melody", "full"], help="YuE2 符号规划模式")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--output", required=True, help="输出音频文件路径（.flac 或 .wav）")
    args = parser.parse_args()

    abc_text = Path(args.abc).read_text(encoding="utf-8")
    lyrics_text = ""
    if args.lyrics and Path(args.lyrics).exists():
        lyrics_text = Path(args.lyrics).read_text(encoding="utf-8")

    try:
        run_yue2_cover(
            model_path=args.model,
            abc_text=abc_text,
            lyrics_text=lyrics_text,
            style_prompt=args.style,
            cot_mode=args.cot,
            seed=args.seed,
            output_path=Path(args.output),
            repo_dir=args.repo_dir,
        )
        return 0
    except Exception:
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
