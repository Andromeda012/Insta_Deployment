@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Global Mobilya - Modul 9 & Kapak Katalog Fabrikasi (Yerel RTX 5070 Ti)
set "FACTORY_DIR=%~dp0"
set "CATALOG_FACTORY_DIR=%~dp0"
set "COMFY_DIR=C:\ComfyUI\ComfyUI_windows_portable"
set "COMFY_PY=%COMFY_DIR%\python_embeded\python.exe"
set "VENV_PY=%FACTORY_DIR%.venv\Scripts\python.exe"
set "BRIDGE_DIR=%FACTORY_DIR%_bridge\"
set "BRIDGE_SCRIPT=%BRIDGE_DIR%bridge.py"

if not exist "%BRIDGE_DIR%" mkdir "%BRIDGE_DIR%" >nul 2>&1

if exist "%VENV_PY%" (
  set "PY_BIN=%VENV_PY%"
) else if exist "%COMFY_PY%" (
  set "PY_BIN=%COMFY_PY%"
) else (
  set "PY_BIN=python"
)

for /f "delims=" %%B in ('dir /b /s "C:\ComfyUI\blender\blender.exe" 2^>nul') do set "BLENDER_EXE=%%B"

echo [1/3] AI Sahne Giydirme (Gemini API - Google AI) hazirlaniyor...
echo       Not: Varsayilan giydirme Gemini API ile calisir (ComfyUI port 8188 opsiyoneldir).

echo [2/3] Son surum Modul 9 Yerel Koprusu (bridge.py) ERP'den esitleniyor...
curl.exe -fsSL -m 8 "https://erp.globalkapakmobilya.com/Module%%209/local-kit/bridge.py" -o "%TEMP%\m9_bridge_sync.py" >nul 2>&1
if exist "%TEMP%\m9_bridge_sync.py" (
  findstr /C:"Module9LocalHandler" "%TEMP%\m9_bridge_sync.py" >nul 2>&1
  if not errorlevel 1 (
    copy /Y "%TEMP%\m9_bridge_sync.py" "%BRIDGE_SCRIPT%" >nul
    echo       Guncel bridge.py indirildi.
  )
  del /Q "%TEMP%\m9_bridge_sync.py" >nul 2>&1
)

if not exist "%BRIDGE_SCRIPT%" (
  if exist "%FACTORY_DIR%..\Module 9\local-kit\bridge.py" (
    copy /Y "%FACTORY_DIR%..\Module 9\local-kit\bridge.py" "%BRIDGE_SCRIPT%" >nul
  )
)

if not exist "%BRIDGE_SCRIPT%" (
  echo [HATA] bridge.py indirilemedi ve yerelde bulunamadi: "%BRIDGE_SCRIPT%"
  pause
  exit /b 1
)

echo [3/3] Modul 9 Katalog Arayuzu (http://127.0.0.1:8199/#catalogFactoryCard) aciliyor...
start "" cmd /c "timeout /t 3 /nobreak >nul && start http://127.0.0.1:8199/#catalogFactoryCard"
"%PY_BIN%" "%BRIDGE_SCRIPT%"
echo.
echo [BILGI] Yerel kopru kapandi (Kod: %errorlevel%).
pause
exit /b 0
