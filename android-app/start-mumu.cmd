@echo off
setlocal
set "PS=pwsh.exe"
where pwsh.exe >nul 2>nul || set "PS=%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\native\powershell\pwsh.exe"
if not exist "%PS%" if not "%PS%"=="pwsh.exe" set "PS=powershell.exe"
"%PS%" -NoProfile -File "%~dp0start-mumu.ps1"
if errorlevel 1 pause
