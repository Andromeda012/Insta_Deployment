@echo off
chcp 65001 >nul
title Global Kapak Katalog Fabrikasi - RTX 5070 Ti Kurulumu
echo ========================================================================
echo   GLOBAL KAPAK KATALOG FABRIKASI - YEREL RTX 5070 TI KURULUM SIHIRBAZI
echo ========================================================================
echo.
echo Bu sihirbaz is istasyonuna asagidaki bilesenleri kurar:
echo  1. Yerel Python sanal ortami (.venv) + requirements.txt + Playwright Chromium
echo  2. Blender 4.x/5.x kontrolu (yoksa otomatik Blender indirimi)
echo  3. C:\ComfyUI altindaki Flux.1 Dev (FP8) + ControlNet Union Pro modelleri
echo.
pause

powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install_catalog_factory.ps1"
if errorlevel 1 goto setup_err

echo.
echo ========================================================================
echo   KURULUM TAMAMLANDI!
echo   Artik input_series/ icine 3D model klasoru atip 2_URET_KATALOG_PDF.bat
echo   dosyasini cift tiklayarak katalog uretimini baslatabilirsiniz.
echo ========================================================================
pause
exit /b 0

:setup_err
echo.
echo [HATA] Kurulum sirasinda bir sorun olustu. Yukaridaki hata mesajini inceleyin.
pause
exit /b 1
