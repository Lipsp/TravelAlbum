@echo off
setlocal
cd /d "%~dp0"
if not exist .venv\Scripts\pythonw.exe goto missing
if not exist tools\cloudflared.exe goto missing
start "" ".venv\Scripts\pythonw.exe" "%~dp0background.py"
exit /b 0
:missing
echo Missing Python environment or tools\cloudflared.exe. See README.md.
pause
exit /b 1
