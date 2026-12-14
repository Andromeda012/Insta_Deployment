@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Global Kapak Katalog Fabrikasi - Otomatik Uretim
set "FACTORY_DIR=%~dp0"
set "COMFY_DIR=C:\ComfyUI\ComfyUI_windows_portable"
set "VENV_PY=%FACTORY_DIR%.venv\Scripts\python.exe"
set "COMFY_PY=%COMFY_DIR%\python_embeded\python.exe"
set "PORTABLE_PY=C:\ComfyUI\python311\python.exe"

if not exist "%FACTORY_DIR%run_catalog_pipeline.py" (
  echo [HATA] run_catalog_pipeline.py bulunamadi: "%FACTORY_DIR%run_catalog_pipeline.py"
  echo Lutfen Module 9 icinden "Kapak Katalog Kiti Indir (.zip)" ile tam paketi indirin ve ZIP icindeki TUM dosyalari cikartin.
  pause
  exit /b 1
)

if exist "%VENV_PY%" (
  set "PY_BIN=%VENV_PY%"
) else if exist "C:\ComfyUI\catalog-factory\.venv\Scripts\python.exe" (
  set "PY_BIN=C:\ComfyUI\catalog-factory\.venv\Scripts\python.exe"
) else if exist "%PORTABLE_PY%" (
  set "PY_BIN=%PORTABLE_PY%"
) else if exist "%COMFY_PY%" (
  set "PY_BIN=%COMFY_PY%"
) else (
  set "PY_BIN=python"
)

"%PY_BIN%" -c "import pypdf, PIL, requests, playwright" >nul 2>&1
if errorlevel 1 (
  echo [0/3] Eksik Python paketleri - pypdf / playwright / Pillow - otomatik kuruluyor...
  "%PY_BIN%" -m pip install -q pypdf pillow requests playwright websocket-client >nul 2>&1
)

for /f "delims=" %%B in ('dir /b /s "C:\ComfyUI\blender\blender.exe" 2^>nul') do set "BLENDER_EXE=%%B"

echo [1/3] AI Sahne Giydirme (Varsayilan: Gemini API - ComfyUI istege bagli)...

echo [2/3] Katalog uretim boru hatti baslatiliyor (%PY_BIN%)...
"%PY_BIN%" "%FACTORY_DIR%run_catalog_pipeline.py" %*
if errorlevel 1 goto err

echo.
echo [3/3] Tamamlandi! Ciktilar: "%FACTORY_DIR%output_series\Global_Kapak_Katalog_2026.pdf"
pause
exit /b 0

:err
echo.
echo [HATA] Uretim sirasinda bir hata olustu.
pause
exit /b 1
