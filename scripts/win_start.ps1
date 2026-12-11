<#
.SYNOPSIS
  Windows 本地启动脚本（读取 .env 并启动 FastAPI 工作台）
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\win_start.ps1
#>
param(
  [string]$BindHost = "",
  [int]$Port = 0
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$VenvPy = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPy)) {
  Write-Host "未检测到 .venv，先执行 win_setup.ps1 ..." -ForegroundColor Yellow
  & (Join-Path $PSScriptRoot "win_setup.ps1")
}

# 读取 .env 中的基础配置
$EnvFile = Join-Path $Root ".env"
if (Test-Path $EnvFile) {
  Get-Content $EnvFile | ForEach-Object {
    $line = $_.Trim()
    if ($line -and -not $line.StartsWith("#") -and $line.Contains("=")) {
      $kv = $line.Split("=", 2)
      $k = $kv[0].Trim()
      $v = $kv[1].Trim().Trim('"').Trim("'")
      if (-not (Test-Path "Env:$k")) {
        Set-Item -Path "Env:$k" -Value $v
      }
    }
  }
}

if (-not $BindHost) { $BindHost = if ($env:BIND_HOST) { $env:BIND_HOST } else { "127.0.0.1" } }
if ($Port -le 0) { $Port = if ($env:PORT) { [int]$env:PORT } else { 4176 } }

if (-not $env:HF_HOME) { $env:HF_HOME = Join-Path $Root ".cache\hf" }
if (-not $env:TORCH_HOME) { $env:TORCH_HOME = Join-Path $Root ".cache\torch" }
$env:PYTHONUTF8 = "1"
$env:PYTHONDONTWRITEBYTECODE = "1"

Write-Host "启动 SheetSage2 + YuE2 编排工作台 -> http://${BindHost}:${Port}" -ForegroundColor Green
& $VenvPy -m uvicorn app.main:app --host $BindHost --port $Port
