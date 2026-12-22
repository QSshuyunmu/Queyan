@echo off
cd /d "%~dp0"
.venv\Scripts\python.exe -B mobile.py
if errorlevel 1 pause
