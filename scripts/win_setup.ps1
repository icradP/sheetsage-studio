<#
.SYNOPSIS
  Windows + RTX 5070 Ti (Blackwell CUDA 12.8) 一键环境初始化脚本
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\win_setup.ps1
  powershell -ExecutionPolicy Bypass -File .\scripts\win_setup.ps1 -WithSheetSage2 -DownloadModel
#>
param(
  [switch]$WithSheetSage2,
  [switch]$DownloadModel,
  [string]$PythonExe = "python"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$CacheRoot = Join-Path $Root ".cache"
New-Item -ItemType Directory -Force -Path "$CacheRoot\hf", "$CacheRoot\torch", "$CacheRoot\pip", "$CacheRoot\uv" | Out-Null

$env:HF_HOME = "$CacheRoot\hf"
$env:TORCH_HOME = "$CacheRoot\torch"
$env:PIP_CACHE_DIR = "$CacheRoot\pip"
$env:UV_CACHE_DIR = "$CacheRoot\uv"

if (-not (Test-Path "$Root\.env") -and (Test-Path "$Root\.env.example")) {
  Copy-Item "$Root\.env.example" "$Root\.env"
  Write-Host "[Init] 已根据 .env.example 生成 .env，请按本机 YuE2 路径补充配置。" -ForegroundColor Yellow
}

$VenvPy = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPy)) {
  if (Get-Command uv -ErrorAction SilentlyContinue) {
    uv venv .venv --python 3.12
  } else {
    & $PythonExe -m venv .venv
  }
}

Write-Host "[1/3] 安装核心 Web 服务与符号编配依赖..." -ForegroundColor Cyan
if (Get-Command uv -ErrorAction SilentlyContinue) {
  uv pip install --python $VenvPy -r requirements.txt
} else {
  & $VenvPy -m pip install -r requirements.txt
}

if ($WithSheetSage2 -or $DownloadModel) {
  Write-Host "[2/3] 为 RTX 5070 Ti (Blackwell sm_120) 安装 PyTorch CUDA 12.8 与 SheetSage2 依赖..." -ForegroundColor Cyan
  if (Get-Command uv -ErrorAction SilentlyContinue) {
    uv pip install --python $VenvPy torch==2.8.0 torchaudio==2.8.0 --index-url https://download.pytorch.org/whl/cu128
    uv pip install --python $VenvPy transformers==4.45.2 huggingface-hub>=0.26.0,<1.0.0 safetensors>=0.4.5 scipy>=1.13.0 accelerate>=0.33.0
  } else {
    & $VenvPy -m pip install torch==2.8.0 torchaudio==2.8.0 --index-url https://download.pytorch.org/whl/cu128
    & $VenvPy -m pip install "transformers==4.45.2" "huggingface-hub>=0.26.0,<1.0.0" "safetensors>=0.4.5" "scipy>=1.13.0" "accelerate>=0.33.0"
  }
}

if ($DownloadModel) {
  Write-Host "[3/3] 预下载 m-a-p/SheetSage2 模型权重至 $env:HF_HOME ..." -ForegroundColor Cyan
  & $VenvPy -c "import torch; from transformers import AutoModel; print('CUDA:', torch.cuda.is_available(), torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'CPU'); AutoModel.from_pretrained('m-a-p/SheetSage2', trust_remote_code=True); print('SheetSage2 ready.')"
}

Write-Host "完成！运行 .\scripts\win_start.ps1 启动本地工作台（http://127.0.0.1:4176）。" -ForegroundColor Green
