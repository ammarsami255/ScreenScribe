@echo off
setlocal
title ScreenScribe - Serve Qwen3.5-9b (port 8005)

set "MODEL_PATH=D:\Models\lmstudio-community\Qwen3.5-9B-GGUF\Qwen3.5-9B-Q4_K_M.gguf"
set "MMPROJ_PATH=D:\Models\lmstudio-community\Qwen3.5-9B-GGUF\mmproj-Qwen3.5-9B-BF16.gguf"
set "MODEL_ID=Qwen3.5-9b"
set "HOST=127.0.0.1"
set "PORT=8005"
set "CTX_LEN=8192"

set "BACKENDS_ROOT=%USERPROFILE%\.lmstudio\extensions\backends"
set "VENDOR_DIR=%BACKENDS_ROOT%\vendor\win-llama-cuda12-vendor-v2"
set "BACKEND_DIR="

for /f "delims=" %%D in ('dir /b /ad /on "%BACKENDS_ROOT%\llama.cpp-win-x86_64-nvidia-cuda12-avx2-*" 2^>nul') do (
    if exist "%BACKENDS_ROOT%\%%D\llama-server.exe" (
        set "BACKEND_DIR=%BACKENDS_ROOT%\%%D"
    )
)

if not defined BACKEND_DIR (
    echo [ERROR] Could not find LM Studio CUDA12 llama-server.exe under:
    echo   %BACKENDS_ROOT%
    pause
    exit /b 1
)

if not exist "%MODEL_PATH%" (
    echo [ERROR] Model file not found:
    echo   %MODEL_PATH%
    pause
    exit /b 1
)

set "PATH=%BACKEND_DIR%;%VENDOR_DIR%;%PATH%"

set "MMPROJ_ARGS="
if exist "%MMPROJ_PATH%" (
    set "MMPROJ_ARGS=--mmproj "%MMPROJ_PATH%" --image-min-tokens 1024"
)

echo ==================================================
echo  Serving %MODEL_ID% via llama-server (CUDA 12)
echo  Backend  : %BACKEND_DIR%
echo  Model    : %MODEL_PATH%
echo  Base URL : http://%HOST%:%PORT%/v1
echo  Context  : %CTX_LEN%
echo  Stop     : Press Ctrl+C or close this window
echo ==================================================
echo.

"%BACKEND_DIR%\llama-server.exe" ^
    -m "%MODEL_PATH%" ^
    %MMPROJ_ARGS% ^
    --alias "%MODEL_ID%" ^
    --host "%HOST%" ^
    --port %PORT% ^
    -c %CTX_LEN% ^
    -fa auto ^
    --parallel 1 ^
    --jinja ^
    --no-webui

if errorlevel 1 (
    echo.
    echo [ERROR] llama-server exited with error code %errorlevel%.
    pause
    exit /b %errorlevel%
)
