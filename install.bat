@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Telegram Member Manager - Installer

echo.
echo ======================================================
echo   Telegram Member Manager  /  نصب آسان
echo ======================================================
echo.

where python >nul 2>nul
if errorlevel 1 (
    echo [!] Python پیدا نشد.
    echo     لطفاً از https://www.python.org/downloads/ نسخه 3.11 یا بالاتر را نصب کنید
    echo     و حتماً گزینه "Add Python to PATH" را تیک بزنید، سپس دوباره این فایل را اجرا کنید.
    pause
    exit /b 1
)

python -c "import sys; sys.exit(0 if sys.version_info >= (3,11) else 1)" >nul 2>nul
if errorlevel 1 (
    echo [!] نسخه Python شما قدیمی است؛ نسخه 3.11 یا بالاتر لازم است:
    echo     https://www.python.org/downloads/
    pause
    exit /b 1
)
echo [1/4] Python OK

if not exist ".venv\Scripts\python.exe" (
    echo [2/4] ساخت محیط مجازی ...
    python -m venv .venv
    if errorlevel 1 (
        echo [!] ساخت محیط مجازی ناموفق بود.
        pause
        exit /b 1
    )
) else (
    echo [2/4] محیط مجازی از قبل وجود دارد
)

echo [3/4] Installing dependencies (first run may take a few minutes) ...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
    echo [!] نصب کتابخانه‌ها ناموفق بود. اتصال اینترنت را چک کنید و دوباره اجرا نمایید.
    pause
    exit /b 1
)

if not exist ".env" (
    copy /Y ".env.example" ".env" >nul
    echo      فایل .env ساخته شد
)

echo [4/4] شروع راهنمای نصب قدم‌به‌قدم ...
echo.
set "WIZ_LANG="
set /p "WIZ_LANG=زبان راهنما را انتخاب کنید / Choose language (1=فارسی, 2=English): "
if "%WIZ_LANG%"=="1" (
    ".venv\Scripts\python.exe" -m app.cli setup --lang fa
) else (
    ".venv\Scripts\python.exe" -m app.cli setup --lang en
)
if errorlevel 1 (
    echo.
    echo [!] راهنما با خطا مواجه شد. می‌توانید بعداً دوباره اجرا کنید:
    echo     ".venv\Scripts\python.exe" -m app.cli setup
    pause
    exit /b 1
)

echo.
set "START_NOW="
set /p "START_NOW=ربات را حالا روشن کنید؟ / Start the bot now? (y/n): "
if /I "%START_NOW%"=="y" (
    call run.bat
) else (
    echo.
    echo تمام شد! برای اجرای ربات بعداً run.bat را بزنید.
    echo داخل تلگرام ربات خود /start و سپس /setup را بفرستید.
    pause
)
