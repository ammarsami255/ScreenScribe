@echo off
setlocal
title ScreenScribe - App (port 8008)
cd /d "%~dp0"

echo Starting ScreenScribe at http://localhost:8008
echo Make sure serve_qwen.bat is running on port 8005.
echo.

uv run main.py
if errorlevel 1 (
    echo.
    echo [ERROR] ScreenScribe exited with error code %errorlevel%.
    pause
    exit /b %errorlevel%
)
