@echo off
setlocal EnableExtensions
chcp 65001 >nul 2>&1
cd /d "%~dp0" || goto :fail

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] 运行环境尚未初始化，请先运行 setup.cmd，再用 play.cmd 启动网页版。
    echo [ERROR] Runtime not initialized. Run setup.cmd first, then start the web version with play.cmd.
    pause
    exit /b 1
)

".venv\Scripts\python.exe" -B "mobile.py"
if errorlevel 1 (
    echo.
    echo [ERROR] 手机连接工具异常退出。/ Phone link exited with an error.
    pause
    exit /b 1
)
exit /b 0

:fail
echo [ERROR] 无法切换到程序目录。/ Failed to switch to the application directory.
pause
exit /b 1
