@echo off
setlocal
cd /d "%~dp0"
if not defined AI_SOUNDS_RUNTIME set "AI_SOUNDS_RUNTIME=D:\AI-Sounds-Runtime"
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
if not exist "%AI_SOUNDS_RUNTIME%\env\speech\Scripts\python.exe" (
    echo AI Sounds runtime missing. See docs\10-run.md
    pause
    exit /b 1
)
"%AI_SOUNDS_RUNTIME%\env\speech\Scripts\python.exe" -m aisounds.launch --phase 1
if errorlevel 1 (
    pause
    exit /b 1
)
exit /b 0
