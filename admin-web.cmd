@echo off
cd /d "%~dp0"
echo http://127.0.0.1:8787/   Key: %LOCALAPPDATA%\LocalClipScribeWeb\admin-key.txt
backend\.venv\Scripts\python.exe -E -s backend\admin_web.py
if errorlevel 1 pause
