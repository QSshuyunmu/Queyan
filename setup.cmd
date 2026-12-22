@echo off
cd /d "%~dp0"
py -3.11 -m venv .venv || goto fail
.venv\Scripts\python.exe -m pip install --only-binary=:all: -r requirements.txt || goto fail
.venv\Scripts\python.exe install_runtime.py || goto fail
echo Ready. Open play.cmd to start.
pause
exit /b 0
:fail
echo Install failed. See the error above.
pause
exit /b 1
