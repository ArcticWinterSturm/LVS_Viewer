@echo off
title LVS Viewer Installer
cd /d "%~dp0"
python "LVS_viewer_install.py" %*
echo.
echo LVS Viewer installer finished. Press any key to close this window.
pause >nul
