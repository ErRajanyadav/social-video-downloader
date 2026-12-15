@echo off
setlocal
cd /d %~dp0
title Social Video Downloader

echo ============================================
echo   Social Video Downloader - starting...
echo ============================================
echo.

REM --- Find Python (py launcher first, then python) ---
set "PY="
where py >nul 2>nul && set "PY=py"
if not defined PY (
  where python >nul 2>nul && set "PY=python"
)
if not defined PY (
  echo [ERROR] Python is not installed or not in PATH.
  echo Install Python from https://www.python.org/downloads/
  echo During install, tick "Add Python to PATH", then run this file again.
  echo.
  pause
  exit /b 1
)
echo Using Python launcher: %PY%
%PY% --version
echo.

REM --- Create venv if missing or broken ---
if not exist "venv\Scripts\python.exe" (
  echo Creating virtual environment, please wait...
  %PY% -m venv venv
  if errorlevel 1 (
    echo [ERROR] Could not create venv. Try reinstalling Python with "Add Python to PATH" ticked.
    pause
    exit /b 1
  )
)

REM --- Always make sure requirements are installed ---
REM (fixes ModuleNotFoundError: flask when venv existed but install was incomplete)
venv\Scripts\python.exe -c "import flask, yt_dlp" >nul 2>nul
if errorlevel 1 (
  echo Installing required packages ^(Flask, yt-dlp^), first time needs internet, 1-2 minutes...
  venv\Scripts\python.exe -m pip install --upgrade pip
  venv\Scripts\python.exe -m pip install -r requirements.txt
  if errorlevel 1 (
    echo.
    echo [ERROR] Package install failed. Check internet connection and run this file again.
    echo You can also try manually:  %PY% -m pip install -r requirements.txt
    pause
    exit /b 1
  )
) else (
  echo Packages already installed.
)

echo.
echo Starting website... open this in your browser:
echo   http://127.0.0.1:5000
echo.
echo To stop: close this window or press Ctrl+C.
echo.
venv\Scripts\python.exe app.py

echo.
echo Website stopped.
pause
