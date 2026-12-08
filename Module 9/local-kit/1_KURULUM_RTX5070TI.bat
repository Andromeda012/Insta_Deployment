@echo off
chcp 65001 >nul
title Global Mobilya - RTX 5070 Ti Yerel Kurulum Sihirbazi
echo ========================================================================
echo   GLOBAL MOBILYA - MODUL 9 YEREL RTX 5070 TI KURULUM SIHIRBAZI
echo ========================================================================
echo.
echo Bu sihirbaz sadece bu bilgisayara (C:\ComfyUI altina) kurulum yapar:
echo  - ComfyUI Portable (NVIDIA / CUDA 12.8 Blackwell uyumlu)
echo  - ComfyUI-GGUF eklentisi (+ Python gguf/sentencepiece paketleri)
echo  - Qwen-Image-Edit-2509 (Q4_K_M ~12.4 GB), Qwen2.5-VL (~8.9 GB),
echo    Qwen VAE (~242 MB), Multi-Angle LoRA (~225 MB), Lightning 8-step (~810 MB)
echo.
echo Gereken bos alan: ~30-35 GB (C: surucusu)
echo.
pause

powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-rtx5070ti.ps1"
if errorlevel 1 goto setup_err

echo.
echo ========================================================================
echo   KURULUM TAMAMLANDI!
echo   Simdi 2_BASLAT_MODUL9_YEREL.bat dosyasina cift tiklayabilirsiniz.
echo ========================================================================
pause
exit /b 0

:setup_err
echo.
echo [HATA] Kurulum sirasinda bir sorun olustu. Yukaridaki hata mesajini inceleyin.
pause
exit /b 1
