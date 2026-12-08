@echo off
chcp 65001 >nul
title Global Mobilya - Modul 9 Yerel RTX 5070 Ti Motoru
set COMFY_DIR=C:\ComfyUI\ComfyUI_windows_portable
set PY_EXE=%COMFY_DIR%\python_embeded\python.exe

if not exist "%PY_EXE%" (
  echo [UYARI] %PY_EXE% bulunamadi. Once 1_KURULUM_RTX5070TI.bat calistirin.
  pause
  exit /b 1
)

echo [1/2] ComfyUI (RTX 5070 Ti) arka planda kontrol ediliyor...
powershell -NoProfile -Command "try { Invoke-RestMethod http://127.0.0.1:8188/system_stats -TimeoutSec 2 | Out-Null; exit 0 } catch { exit 1 }"
if errorlevel 1 (
  echo [1/2] ComfyUI baslatiliyor (ilk acilista 10-15 saniye surebilir)...
  start "ComfyUI RTX 5070 Ti" /D "%COMFY_DIR%" cmd /c "run_nvidia_gpu.bat --listen 127.0.0.1 --port 8188"
) else (
  echo [1/2] ComfyUI zaten 8188 portunda acik.
)

echo [2/2] Modul 9 Yerel Koprusu (http://127.0.0.1:8199) baslatiliyor...
set BRIDGE_SCRIPT=%~dp0bridge.py
if not exist "%BRIDGE_SCRIPT%" set BRIDGE_SCRIPT=C:\ComfyUI\modul9_yerel\bridge.py

start "" cmd /c "timeout /t 3 /nobreak >nul && start http://127.0.0.1:8199/"
"%PY_EXE%" "%BRIDGE_SCRIPT%"
pause
