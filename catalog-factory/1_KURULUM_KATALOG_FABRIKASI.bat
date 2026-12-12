@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Global Kapak Katalog Fabrikasi - RTX 5070 Ti Kurulumu
echo ========================================================================
echo   GLOBAL KAPAK KATALOG FABRIKASI - YEREL RTX 5070 TI KURULUM SIHIRBAZI
echo ========================================================================
echo.
echo Calisma Klasoru: "%~dp0"
echo.

if not exist "%~dp0install_catalog_factory.ps1" (
  echo [BILGI] install_catalog_factory.ps1 eksik, ERP sunucusundan indiriliyor...
  curl.exe -fsSL "https://erp.globalkapakmobilya.com/catalog-factory/install_catalog_factory.ps1" -o "%~dp0install_catalog_factory.ps1"
)
if not exist "%~dp0requirements.txt" (
  curl.exe -fsSL "https://erp.globalkapakmobilya.com/catalog-factory/requirements.txt" -o "%~dp0requirements.txt"
)

if not exist "%~dp0install_catalog_factory.ps1" (
  echo [HATA] install_catalog_factory.ps1 bulunamadi! Lutfen Module 9 icinden "Kapak Katalog Kiti Indir (.zip)" ile tam paketi indirin.
  pause
  exit /b 1
)

powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install_catalog_factory.ps1"
if errorlevel 1 goto setup_err

echo.
echo ========================================================================
echo   KURULUM TAMAMLANDI!
echo   Simdi 2_BASLAT_KATALOG_KOPRUSU.bat veya 2_URET_KATALOG_PDF.bat dosyasini
echo   cift tiklayarak katalog uretimini baslatabilirsiniz.
echo ========================================================================
pause
exit /b 0

:setup_err
echo.
echo [HATA] Kurulum sirasinda bir sorun olustu. Yukaridaki hata mesajini inceleyin.
pause
exit /b 1
