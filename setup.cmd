@echo off
cd /d "%~dp0"
py -3.11 -m venv .venv || goto fail
.venv\Scripts\python.exe -m pip install --only-binary=:all: -r requirements.txt || goto fail
.venv\Scripts\python.exe install_runtime.py || goto fail
echo Four reviewers: Miai A/B/C + PxR 7M v1.2 by Shintaro Minami.
echo PxR weights are for non-commercial use only. See PXR.md for license and downloads.
choice /C YN /N /M "Accept CC BY-NC 4.0 and install PxR locally? [Y/N] "
if errorlevel 2 goto skip
if errorlevel 1 goto install
goto skip
:install
py -3.11 -B setup_pxr.py --accept-cc-by-nc || goto pxrfail
echo Four reviewers ready. Open play.cmd to start.
goto done
:pxrfail
echo PxR setup failed. Miai is available. Retry setup.cmd to enable four reviewers.
pause
exit /b 1
:skip
echo Miai ready. Existing PxR settings unchanged. Open play.cmd to start.
:done
pause
exit /b 0
:fail
echo Install failed. See the error above.
pause
exit /b 1
