@echo off
chcp 65001 >nul
cd /d "%~dp0"
title mTorrent
set PYTHONIOENCODING=utf-8
where py >nul 2>&1
if %errorlevel%==0 (
  py -3 app.py
) else (
  python app.py
)
if errorlevel 1 (
  echo.
  echo Не удалось запустить mTorrent.
  pause
)
