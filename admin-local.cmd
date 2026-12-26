@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0local-site.ps1" admin
if errorlevel 1 pause
