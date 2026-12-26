@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo [!] Virtual environment not found. Run: uv venv .venv ^&^& uv pip install -r requirements.txt
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m app
pause
