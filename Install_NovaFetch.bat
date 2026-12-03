@echo off
title Install NovaFetch — Windows App Setup
cd /d "%~dp0novafetch-desktop"
echo Installing NovaFetch into Start Menu, Desktop, and Windows Installed Apps...
python main.py --install --silent
if %ERRORLEVEL% NEQ 0 (
    echo.
    echo [ERROR] Python 3.10+ is required to install from source.
    pause
    exit /b 1
)
echo.
echo [OK] NovaFetch installed! Launching NovaFetch...
start "" pythonw main.py
