@echo off
chcp 65001 >nul
title CNT Pick — Tu dong Kiem tra & Day GitHub Release
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" auto_release_github.py %*
) else (
    python auto_release_github.py %*
)
echo.
pause
