@echo off
setlocal EnableExtensions
chcp 65001 >nul 2>&1
cd /d "%~dp0" || goto :fail

if not exist ".venv\Scripts\python.exe" goto :missing
if not exist ".runtime\weights\riichi-4p-2612.safetensors" goto :missing
if not exist ".runtime\bin\libmikiri_c.dll" goto :missing

".venv\Scripts\python.exe" -B "serve.py"
if errorlevel 1 (
    echo.
    echo [ERROR] 雀研启动或运行异常，请检查 %%LOCALAPPDATA%%\Queyan\runtime.log。
    echo [ERROR] Queyan exited with an error. Check %%LOCALAPPDATA%%\Queyan\runtime.log for details.
    pause
    exit /b 1
)
exit /b 0

:missing
echo [ERROR] 运行环境尚未初始化，请先双击运行 setup.cmd。
echo [ERROR] Runtime not initialized. Run setup.cmd first.
pause
exit /b 1

:fail
echo [ERROR] 无法切换到程序目录。/ Failed to switch to the application directory.
pause
exit /b 1
