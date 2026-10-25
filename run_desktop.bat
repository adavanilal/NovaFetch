@echo off
title NovaFetch Desktop — Download Manager
cd /d "%~dp0novafetch-desktop"
start "" pythonw main.py
if %ERRORLEVEL% NEQ 0 (
    python main.py
    pause
)
