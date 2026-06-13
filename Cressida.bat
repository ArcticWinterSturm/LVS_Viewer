@echo off
cd /d "%~dp0"

:: Cressida Viewer — stays open on errors so you can read them.
:: AGPL v3 · ArcticWinter

setlocal

set "PY=venv\Scripts\python.exe"
if not exist "%PY%" (
    echo.
    echo   Cressida is not installed yet.
    echo   Double-click Cressida-Install.bat first.
    echo.
    pause
    exit /b 1
)

:: HF cache into install folder — NEVER phone home
set "HF_HOME=%~dp0.hf-cache"
set "HF_HUB_OFFLINE=1"
set "TRANSFORMERS_OFFLINE=1"

"%PY%" "cressida.py" %*
if %errorlevel% neq 0 (
    echo.
    echo   Cressida exited with error code %errorlevel%
    echo.
    pause
)
