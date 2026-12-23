@echo off
chcp 65001 >nul
title Nova Furniture — Canli Sosyal Medya Yayinci (Instagram 3'lu Grid ^& Facebook)
cd /d "%~dp0publisher"
echo ============================================================================
echo   NOVA FURNITURE — CANLI SOSYAL MEDYA YAYIN MOTORU BASLATILIYOR...
echo   Mod: CANLI YAYIN AKTIF (DRY_RUN=false, ENABLE_LIVE_PUBLISHING=true)
echo ============================================================================
node --env-file=.env index.js
pause
