@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" goto missing
if not exist ".runtime\weights\riichi-4p-2612.safetensors" goto missing
.venv\Scripts\python.exe -B serve.py
if errorlevel 1 pause
exit /b
:missing
echo Run setup.cmd first.
pause
