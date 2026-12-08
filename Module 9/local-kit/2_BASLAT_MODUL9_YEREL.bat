@echo off
chcp 65001 >nul
title Global Mobilya - Modul 9 Yerel RTX 5070 Ti Motoru
set "COMFY_DIR=C:\ComfyUI\ComfyUI_windows_portable"
set "PY_EXE=%COMFY_DIR%\python_embeded\python.exe"

if not exist "%PY_EXE%" goto missing_comfy

echo [1/2] ComfyUI (RTX 5070 Ti) arka planda kontrol ediliyor...
curl.exe -s -m 2 http://127.0.0.1:8188/system_stats >nul 2>&1
if errorlevel 1 goto start_comfy
echo [1/2] ComfyUI zaten 8188 portunda acik.
goto start_bridge

:start_comfy
echo [1/2] ComfyUI baslatiliyor (ilk acilista 10-15 saniye surebilir)...
start "ComfyUI RTX 5070 Ti" /D "%COMFY_DIR%" cmd /k python_embeded\python.exe -s ComfyUI\main.py --windows-standalone-build --listen 127.0.0.1 --port 8188

:start_bridge
echo [2/2] Modul 9 Yerel Koprusu (http://127.0.0.1:8199) baslatiliyor...
set "BRIDGE_SCRIPT=%~dp0bridge.py"
if not exist "%BRIDGE_SCRIPT%" set "BRIDGE_SCRIPT=C:\ComfyUI\modul9_yerel\bridge.py"
if not exist "%BRIDGE_SCRIPT%" goto missing_bridge

start "" cmd /c "timeout /t 3 /nobreak >nul && start http://127.0.0.1:8199/"
"%PY_EXE%" "%BRIDGE_SCRIPT%"
echo.
echo [BILGI] Kopru durduruldu veya kapandi (Kod: %errorlevel%).
pause
exit /b 0

:missing_comfy
echo [UYARI] %PY_EXE% bulunamadi. Once 1_KURULUM_RTX5070TI.bat calistirin.
pause
exit /b 1

:missing_bridge
echo [UYARI] bridge.py bulunamadi (%BRIDGE_SCRIPT%).
pause
exit /b 1
