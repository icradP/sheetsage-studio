#!/bin/sh
set -eu

TASK_ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$TASK_ROOT"

case "$TASK_ROOT" in
  /Volumes/ssd01/*) ;;
  *)
    echo '本地脚本需位于已挂载的 /Volumes/ssd01 下，避免在系统盘写入大型缓存与模型权重。' >&2
    exit 1
    ;;
esac
if [ ! -d /Volumes/ssd01 ] || [ ! -w "$TASK_ROOT" ]; then
  echo '本地脚本需要已挂载的 /Volumes/ssd01 且当前项目目录可写。' >&2
  exit 1
fi

# 修复可能失效的全局 SSL_CERT_FILE 环境变量
if [ -n "${SSL_CERT_FILE:-}" ] && [ ! -r "${SSL_CERT_FILE}" ]; then
  if [ -r /etc/ssl/cert.pem ]; then
    export SSL_CERT_FILE=/etc/ssl/cert.pem
  else
    unset SSL_CERT_FILE
  fi
fi

CACHE_ROOT="$TASK_ROOT/.cache"
mkdir -p "$CACHE_ROOT/tmp" "$CACHE_ROOT/uv" "$CACHE_ROOT/pip" "$CACHE_ROOT/huggingface" "$CACHE_ROOT/torch" "$CACHE_ROOT/xdg"

export TMPDIR="$CACHE_ROOT/tmp"
export UV_CACHE_DIR="$CACHE_ROOT/uv"
export UV_PYTHON_INSTALL_DIR="$CACHE_ROOT/uv-python"
export PIP_CACHE_DIR="$CACHE_ROOT/pip"
export XDG_CACHE_HOME="$CACHE_ROOT/xdg"
export HF_HOME="$CACHE_ROOT/huggingface"
export TORCH_HOME="$CACHE_ROOT/torch"
export PYTHONDONTWRITEBYTECODE=1

choose_base_python() {
  if [ -x /Volumes/ssd01/Code/play_think_project/ai-observer/.runtime/python/bin/python3.12 ]; then
    echo "/Volumes/ssd01/Code/play_think_project/ai-observer/.runtime/python/bin/python3.12"
    return
  fi
  if [ -x /opt/homebrew/bin/python3.13 ]; then
    echo "/opt/homebrew/bin/python3.13"
    return
  fi
  echo "python3"
}

if [ ! -x .venv/bin/python ] || [ ! -f .venv/.core_ready ]; then
  BASE_PY=$(choose_base_python)
  if command -v uv >/dev/null 2>&1; then
    [ -x .venv/bin/python ] || uv venv .venv --python "$BASE_PY"
    uv pip install --python .venv/bin/python -r requirements.txt
  else
    [ -x .venv/bin/python ] || "$BASE_PY" -m venv .venv
    .venv/bin/python -m pip install --cache-dir "$PIP_CACHE_DIR" -r requirements.txt
  fi
  touch .venv/.core_ready
fi

ACTION="${1:-start}"

if [ "$ACTION" = "setup-ai" ]; then
  echo "正在安装 SheetSage2 官方模型推理依赖至 $TASK_ROOT/.venv ..."
  if command -v uv >/dev/null 2>&1; then
    uv pip install --python .venv/bin/python -r requirements-sheetsage2.txt
  else
    .venv/bin/python -m pip install --cache-dir "$PIP_CACHE_DIR" -r requirements-sheetsage2.txt
  fi
  if [ "${2:-}" = "--download" ]; then
    echo "正在预下载 m-a-p/SheetSage2 模型权重至 $HF_HOME ..."
    .venv/bin/python -c '
import torch
from transformers import AutoModel
device = "mps" if torch.backends.mps.is_available() else ("cuda" if torch.cuda.is_available() else "cpu")
print("检测到推理设备:", device)
AutoModel.from_pretrained("m-a-p/SheetSage2", trust_remote_code=True)
print("SheetSage2 模型权重缓存就绪。")
'
  fi
  exit 0
fi

exec .venv/bin/python scripts/local_service.py "$@"
