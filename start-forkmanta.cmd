@echo off
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start-forkmanta.ps1" %*
endlocal
