@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0proxyforge.ps1" %*
if errorlevel 1 (
    echo ProxyForge command failed. Read the message above before retrying.
    pause
    exit /b 1
)
