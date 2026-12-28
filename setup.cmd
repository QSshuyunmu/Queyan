@echo off
setlocal EnableExtensions
chcp 65001 >nul 2>&1
cd /d "%~dp0" || goto :fail

set "PY_CMD="
py -3.11 -c "import sys; raise SystemExit(0 if sys.version_info[:2]==(3,11) and sys.maxsize>2**32 else 1)" >nul 2>&1
if not errorlevel 1 set "PY_CMD=py -3.11"

if not defined PY_CMD (
    python -c "import sys; raise SystemExit(0 if sys.version_info[:2]==(3,11) and sys.maxsize>2**32 else 1)" >nul 2>&1
    if not errorlevel 1 set "PY_CMD=python"
)

if not defined PY_CMD (
    echo [ERROR] 未找到 64 位 Python 3.11。请安装 Windows x64 版 Python 3.11 后重试。
    echo [ERROR] 64-bit Python 3.11 was not found. Install Python 3.11 ^(x64^) from https://www.python.org/ and retry.
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo Creating Python 3.11 virtual environment...
    %PY_CMD% -m venv ".venv" || goto :fail
)

echo Installing Python dependencies...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check --only-binary=:all: -r "requirements.txt" || goto :fail

echo Installing Mikiri v2612 runtime...
".venv\Scripts\python.exe" -B "install_runtime.py" || goto :fail

echo.
echo 四模型复盘：Miai A/B/C + PxR 7M v1.2 ^(by Shintaro Minami^).
echo Four reviewers: Miai A/B/C + PxR 7M v1.2 by Shintaro Minami.
echo PxR 权重仅限非商业用途，许可与下载说明见 PXR.md。
echo PxR weights are for non-commercial use only. See PXR.md for license and downloads.
choice /C YN /N /M "接受 CC BY-NC 4.0 并在本地安装 PxR？ / Accept CC BY-NC 4.0 and install PxR locally? [Y/N] "
if errorlevel 2 goto :skip
if errorlevel 1 goto :install
goto :skip

:install
%PY_CMD% -B "setup_pxr.py" --accept-cc-by-nc || goto :pxrfail
echo.
echo 四模型已就绪，运行 play.cmd 启动雀研。
echo Four reviewers ready. Open play.cmd to start.
goto :done

:pxrfail
echo.
echo [WARN] PxR 安装失败，Miai A/B/C 仍可正常使用。可稍后重新运行 setup.cmd 重试。
echo [WARN] PxR setup failed. Miai is available. Retry setup.cmd to enable four reviewers.
pause
exit /b 1

:skip
echo.
echo Miai 已就绪（现有 PxR 设置未改动），运行 play.cmd 启动雀研。
echo Miai ready. Existing PxR settings unchanged. Open play.cmd to start.

:done
pause
exit /b 0

:fail
echo.
echo [ERROR] 安装失败，请查看上方报错信息。
echo [ERROR] Install failed. See the error message above.
pause
exit /b 1
