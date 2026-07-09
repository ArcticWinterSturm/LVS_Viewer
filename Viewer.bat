@echo off
setlocal
cd /d "%~dp0"

rem LVS Viewer (Locusta 2.0.0) launcher. Intentionally no admin elevation.
rem Optional first argument: working folder containing ingest.db/edit.db.

set "PY="
if exist "%~dp0.venv\Scripts\python.exe" set "PY=%~dp0.venv\Scripts\python.exe"
if not defined PY if exist "%~dp0venv\Scripts\python.exe" set "PY=%~dp0venv\Scripts\python.exe"
if not defined PY set "PY=python"

echo.
echo   LVS Viewer  -  Locusta 2.0.0
echo   Folder: %CD%
echo   Python: %PY%
echo.

"%PY%" "%~dp0viewer_gui.py" %*
set "ERR=%ERRORLEVEL%"

echo.
if not "%ERR%"=="0" (
    echo   LVS Viewer exited with error code %ERR%.
) else (
    echo   LVS Viewer closed normally.
)
echo.
echo   This launcher intentionally stays open so errors/log lines are visible.
pause
exit /b %ERR%
