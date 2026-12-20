@echo off
chcp 65001 >nul
cd /d "%~dp0"
title mTorrent
set PYTHONIOENCODING=utf-8
where py >nul 2>&1
if %errorlevel%==0 (
  py -3 app.py
  goto :done
)
if exist "%LocalAppData%\Programs\Python\Launcher\py.exe" (
  "%LocalAppData%\Programs\Python\Launcher\py.exe" -3 app.py
  goto :done
)
if exist "%LocalAppData%\Programs\Python\Python314\python.exe" (
  "%LocalAppData%\Programs\Python\Python314\python.exe" app.py
  goto :done
)
python app.py
:done
if errorlevel 1 (
  echo.
  echo Не удалось запустить mTorrent.
  pause
)
