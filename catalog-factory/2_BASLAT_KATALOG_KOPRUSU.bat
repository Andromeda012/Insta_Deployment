@echo off
setlocal enabledelayedexpansion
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
) else if exist "C:\ComfyUI\catalog-factory\.venv\Scripts\python.exe" (
  set "PY_BIN=C:\ComfyUI\catalog-factory\.venv\Scripts\python.exe"
) else if exist "C:\ComfyUI\python311\python.exe" (
  set "PY_BIN=C:\ComfyUI\python311\python.exe"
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

echo [0/3] ComfyUI GPU sunucusu (127.0.0.1:8188) kontrol ediliyor...
curl.exe -s -m 2 "http://127.0.0.1:8188/system_stats" >nul 2>nul
if errorlevel 1 (
    if exist "C:\ComfyUI\ComfyUI_windows_portable\ComfyUI\main.py" if exist "C:\ComfyUI\ComfyUI_windows_portable\python_embeded\python.exe" (
        echo       ComfyUI arka planda baslatiliyor ^(RTX 5070 Ti GPU^)...
        start "ComfyUI RTX 5070 Ti" /min /D "C:\ComfyUI\ComfyUI_windows_portable" "C:\ComfyUI\ComfyUI_windows_portable\python_embeded\python.exe" -s ComfyUI\main.py --windows-standalone-build --listen 127.0.0.1 --port 8188
        timeout /t 2 /nobreak >nul
    ) else (
        echo       [Bilgi] C:\ComfyUI\ComfyUI_windows_portable bulunamadi; ComfyUI katmanlari kuruluysa manuel baslatin.
    )
) else (
    echo       [TAMAM] ComfyUI GPU API hazir: http://127.0.0.1:8188
)

echo [1/3] Antigravity CLI (agy) kontrol ediliyor...
set "AGY_FOUND="
where agy >nul 2>&1 && set "AGY_FOUND=agy"
if not defined AGY_FOUND if exist "%USERPROFILE%\.antigravity\bin\agy.exe" set "AGY_FOUND=%USERPROFILE%\.antigravity\bin\agy.exe"
if not defined AGY_FOUND if exist "%USERPROFILE%\.local\bin\agy.exe" set "AGY_FOUND=%USERPROFILE%\.local\bin\agy.exe"
if not defined AGY_FOUND if exist "%LOCALAPPDATA%\Programs\antigravity\agy.exe" set "AGY_FOUND=%LOCALAPPDATA%\Programs\antigravity\agy.exe"
if not defined AGY_FOUND if exist "%LOCALAPPDATA%\Programs\Antigravity\agy.exe" set "AGY_FOUND=%LOCALAPPDATA%\Programs\Antigravity\agy.exe"
if defined AGY_FOUND (
  echo       Antigravity CLI bulundu: "!AGY_FOUND!"
) else (
  echo       UYARI: Antigravity CLI ^(agy^) bulunamadi. 2. sayfa mutfak uretimi icin PowerShell'de:
  echo              irm https://antigravity.google/cli/install.ps1 ^| iex
)

echo [2/3] Son surum Modul 9 Yerel Koprusu (bridge.py) ve katalog betikleri ERP'den esitleniyor...
set "CB=t=%RANDOM%%RANDOM%"
curl.exe -fsSL -m 10 -H "Cache-Control: no-cache" "https://erp.globalkapakmobilya.com/Module%%209/local-kit/bridge.py?%CB%" -o "%TEMP%\m9_bridge_sync.py" >nul 2>&1
if exist "%TEMP%\m9_bridge_sync.py" (
  findstr /C:"Module9LocalHandler" "%TEMP%\m9_bridge_sync.py" >nul 2>&1
  if not errorlevel 1 (
    copy /Y "%TEMP%\m9_bridge_sync.py" "%BRIDGE_SCRIPT%" >nul
    echo       Guncel bridge.py indirildi.
  )
  del /Q "%TEMP%\m9_bridge_sync.py" >nul 2>&1
)

if exist "%FACTORY_DIR%..\.git" (
  echo       Git reposu algilandi; son guncellemeler cekiliyor ^(git pull^)...
  pushd "%FACTORY_DIR%.." >nul
  git pull --ff-only >nul 2>&1
  popd >nul
) else (
  for %%F in (
    "2_URET_KATALOG_PDF.bat"
    "config.py"
    "run_catalog_pipeline.py"
    "utils\series_loader.py"
    "scripts\blender_render.py"
    "scripts\mesh_analyzer.py"
    "scripts\render_metrics.py"
    "scripts\claude_qa.py"
    "scripts\build_catalog.py"
    "scripts\antigravity_generate.py"
    "scripts\comfy_generate.py"
    "scripts\gemini_generate.py"
    "templates\layouts\a_2li_klasik.json"
    "templates\layouts\a_4lu_standart.json"
    "templates\layouts\a_4lu_varyasyon_yan_yana.json"
    "templates\layouts\a_5li_genis.json"
    "templates\layouts\a_6li_varyasyon_grup.json"
    "templates\layouts\b_4lu_model_grid.json"
    "templates\layouts\c_davlumbaz_odak.json"
    "templates\layouts\d_teknik_aksesuar_grid.json"
    "assets\fonts\dancing-script.css"
    "assets\fonts\dancing-script-latin-ext-normal-600.woff2"
    "assets\fonts\dancing-script-latin-normal-600.woff2"
  ) do (
    set "REL_F=%%~F"
    set "URL_F=!REL_F:\=/!"
    curl.exe -fsSL -m 8 -H "Cache-Control: no-cache" "https://erp.globalkapakmobilya.com/catalog-factory/!URL_F!?%CB%" -o "%TEMP%\cf_sync.tmp" >nul 2>&1
    if exist "%TEMP%\cf_sync.tmp" (
      for %%A in ("%TEMP%\cf_sync.tmp") do if %%~zA GTR 200 (
        for %%D in ("%FACTORY_DIR%%%~F") do if not exist "%%~dpD" mkdir "%%~dpD" >nul 2>&1
        copy /Y "%TEMP%\cf_sync.tmp" "%FACTORY_DIR%%%~F" >nul
      )
      del /Q "%TEMP%\cf_sync.tmp" >nul 2>&1
    )
  )
  echo       Katalog motor betikleri ve dizgi sablonlari senkronize edildi.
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
for /f "tokens=5" %%P in ('netstat -ano 2^>nul ^| findstr ":8199 " ^| findstr "LISTENING"') do (
  taskkill /F /PID %%P >nul 2>&1
)
start "" cmd /c "timeout /t 3 /nobreak >nul && start http://127.0.0.1:8199/#catalogFactoryCard"
"%PY_BIN%" "%BRIDGE_SCRIPT%"
echo.
echo [BILGI] Yerel kopru kapandi (Kod: %errorlevel%).
pause
exit /b 0
