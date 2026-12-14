@echo off
chcp 65001 >nul
cd /d "%~dp0"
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
echo [2/2] Modul 9 Yerel Koprusu (http://127.0.0.1:8199) hazirlaniyor...
set "BRIDGE_SCRIPT=%~dp0bridge.py"
if not exist "%BRIDGE_SCRIPT%" set "BRIDGE_SCRIPT=C:\ComfyUI\modul9_yerel\bridge.py"
for %%F in ("%BRIDGE_SCRIPT%") do set "BRIDGE_DIR=%%~dpF"

set "CB=t=%RANDOM%%RANDOM%"
curl.exe -fsSL -m 8 -H "Cache-Control: no-cache" "https://erp.globalkapakmobilya.com/Module%%209/local-kit/bridge.py?%CB%" -o "%TEMP%\m9_bridge_new.py" >nul 2>&1
if exist "%TEMP%\m9_bridge_new.py" (
  findstr /C:"Module9LocalHandler" "%TEMP%\m9_bridge_new.py" >nul 2>&1
  if not errorlevel 1 (
    copy /Y "%TEMP%\m9_bridge_new.py" "%BRIDGE_SCRIPT%" >nul
    echo       Guncel bridge.py senkronize edildi.
  )
  del /Q "%TEMP%\m9_bridge_new.py" >nul 2>&1
)

curl.exe -fsSL -m 8 -H "Cache-Control: no-cache" "https://erp.globalkapakmobilya.com/Module%%209/index.html?%CB%" -o "%TEMP%\m9_index_new.html" >nul 2>&1
if exist "%TEMP%\m9_index_new.html" (
  findstr /C:"defaultSourceAngle" "%TEMP%\m9_index_new.html" >nul 2>&1
  if not errorlevel 1 (
    copy /Y "%TEMP%\m9_index_new.html" "%BRIDGE_DIR%index.html" >nul
  )
  del /Q "%TEMP%\m9_index_new.html" >nul 2>&1
)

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
