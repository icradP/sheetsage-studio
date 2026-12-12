@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONDONTWRITEBYTECODE=1
set "HF_HOME=%CD%\.cache\hf"
set "TORCH_HOME=%CD%\.cache\torch"
echo SheetSage Studio - http://127.0.0.1:4176/
".venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 4176
if errorlevel 1 pause
