@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Follow README.md to create the project environment.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" scripts\run-local.py
if errorlevel 1 pause