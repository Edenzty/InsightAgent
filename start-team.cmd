@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if not exist ".venv\Scripts\python.exe" (
  echo Follow README.md to create the project environment.
  pause
  exit /b 1
)
set "PYTHONUTF8=1"
set "HF_HUB_OFFLINE=1"
set "LANGSMITH_TRACING=false"
".venv\Scripts\python.exe" -m insight_agent team demo
if errorlevel 1 pause
