@echo off
chcp 65001 >nul
cd /d "%~dp0"
setlocal
title Telegram Member Manager - Installer

rem ── Language chooser (29 languages, no Python required yet) ────────
echo.
echo   1) en  English
echo   2) fa  Persian (Farsi)
echo   3) ar  Arabic
echo   4) tr  Turkish
echo   5) de  German (Germany / Switzerland / Belgium)
echo   6) fr  French (France / Belgium / Switzerland)
echo   7) es  Spanish
echo   8) it  Italian
echo   9) pt  Portuguese
echo  10) nl  Dutch (Netherlands / Belgium)
echo  11) pl  Polish
echo  12) uk  Ukrainian
echo  13) hi  Hindi
echo  14) ur  Urdu
echo  15) bn  Bengali
echo  16) id  Indonesian
echo  17) ms  Malay
echo  18) th  Thai
echo  19) vi  Vietnamese
echo  20) zh  Chinese
echo  21) ja  Japanese
echo  22) ko  Korean
echo  23) sw  Swahili
echo  24) he  Hebrew (Israel)
echo  25) el  Greek
echo  26) hy  Armenian
echo  27) fi  Finnish
echo  28) da  Danish
echo  29) no  Norwegian
echo.
set "MM_CHOICE="
set /p "MM_CHOICE=Choose language (number or code) / زبان را انتخاب کنید (شماره یا کد): "
call :RESOLVE_LANG "%MM_CHOICE%"
if not defined MM_CODE goto BAD_LANG

call :MSG inst_header
echo.

if not exist ".venv\Scripts\python.exe" goto BOOTSTRAP
call :MSG inst_ready
goto DEPS

:BOOTSTRAP
rem ─────────────────────────────────────────────────────────────
rem No system Python needed: download official Astral `uv` (pinned,
rem SHA-256 verified), then let uv install a managed Python 3.12.
rem ─────────────────────────────────────────────────────────────
set "UV_BIN=%~dp0.tools\uv.exe"
if exist "%UV_BIN%" goto HAVE_UV

call :MSG inst_preparing
if /I "%PROCESSOR_ARCHITECTURE%"=="ARM64" (
    set "UV_ARCH=aarch64"
    set "UV_SHA=8499027486706f43a068b484e8ff22cc2eafe84d9207da46de848832544ff404"
) else (
    set "UV_ARCH=x86_64"
    set "UV_SHA=4599e5fcab7f4eb1c1524c2ead0a95f825971b5d32015cdc22477193b4b7e27f"
)
set "UV_URL=https://github.com/astral-sh/uv/releases/download/0.14.0/uv-%UV_ARCH%-pc-windows-msvc.zip"
set "UV_ZIP=%TEMP%\mm_uv_%UV_ARCH%.zip"
set "UV_EXTRACT=%~dp0.tools"

powershell -NoProfile -Command "$ErrorActionPreference='Stop'; [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -UseBasicParsing -Uri '%UV_URL%' -OutFile '%UV_ZIP%'; $h=(Get-FileHash -Algorithm SHA256 -LiteralPath '%UV_ZIP%').Hash.ToLower(); if ($h -ne '%UV_SHA%') { throw 'SHA256 verification failed' }; New-Item -ItemType Directory -Force -Path '%UV_EXTRACT%' | Out-Null; Expand-Archive -Force -LiteralPath '%UV_ZIP%' -DestinationPath '%UV_EXTRACT%'; Remove-Item -LiteralPath '%UV_ZIP%' -Force"
if errorlevel 1 goto DOWNLOAD_FAIL
if not exist "%UV_BIN%" goto DOWNLOAD_FAIL

:HAVE_UV
call :MSG inst_venv
"%UV_BIN%" python install 3.12
if errorlevel 1 goto BOOTSTRAP_FAIL
"%UV_BIN%" venv .venv --python 3.12
if errorlevel 1 goto BOOTSTRAP_FAIL
goto DEPS

:DOWNLOAD_FAIL
echo.
call :MSG inst_download_fail
pause
exit /b 1

:BOOTSTRAP_FAIL
echo.
call :MSG inst_fail
pause
exit /b 1

:DEPS
call :MSG inst_deps
".venv\Scripts\python.exe" -m pip --version >nul 2>nul
if errorlevel 1 (
    if exist "%UV_BIN%" (
        "%UV_BIN%" pip install --python ".venv\Scripts\python.exe" --require-hashes -r requirements.lock
    ) else (
        ".venv\Scripts\python.exe" -m ensurepip --upgrade >nul 2>nul
        ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check --require-hashes -r requirements.lock
    )
) else (
    ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check --require-hashes -r requirements.lock
)
if errorlevel 1 goto DEPS_FAIL

if not exist ".env" (
    copy /Y ".env.example" ".env" >nul
    icacls ".env" /inheritance:r /grant:r "%USERNAME%:(F)" >nul 2>nul
)

echo.
call :MSG inst_wizard
echo.
".venv\Scripts\python.exe" -m app.cli setup --lang %MM_CODE%
if errorlevel 1 goto WIZARD_FAIL

echo.
call :MSG inst_start_ask
set "START_NOW="
set /p "START_NOW="
if /I "%START_NOW%"=="y" (
    call run.bat
) else (
    echo.
    call :MSG inst_done
    pause
)
exit /b 0

:DEPS_FAIL
echo.
call :MSG inst_fail
pause
exit /b 1

:WIZARD_FAIL
echo.
call :MSG inst_wizard_fail
pause
exit /b 1

:BAD_LANG
echo.
echo Unknown language / زبان ناشناخته است. Choose 1-29 or a language code.
pause
exit /b 1

rem ── Print one localized line from app/locales/<code>.json ──────────
:MSG
powershell -NoProfile -Command "[Console]::OutputEncoding=[Text.Encoding]::UTF8; $j = Get-Content -Raw -Encoding UTF8 'app\locales\%MM_CODE%.json' | ConvertFrom-Json; Write-Output $j.('%~1')"
exit /b 0

rem ── Resolve 1..29 or a two-letter language code ────────────────────
:RESOLVE_LANG
set "MM_CODE="
set "v=%~1"
if "%v%"=="1" set "MM_CODE=en"
if "%v%"=="2" set "MM_CODE=fa"
if "%v%"=="3" set "MM_CODE=ar"
if "%v%"=="4" set "MM_CODE=tr"
if "%v%"=="5" set "MM_CODE=de"
if "%v%"=="6" set "MM_CODE=fr"
if "%v%"=="7" set "MM_CODE=es"
if "%v%"=="8" set "MM_CODE=it"
if "%v%"=="9" set "MM_CODE=pt"
if "%v%"=="10" set "MM_CODE=nl"
if "%v%"=="11" set "MM_CODE=pl"
if "%v%"=="12" set "MM_CODE=uk"
if "%v%"=="13" set "MM_CODE=hi"
if "%v%"=="14" set "MM_CODE=ur"
if "%v%"=="15" set "MM_CODE=bn"
if "%v%"=="16" set "MM_CODE=id"
if "%v%"=="17" set "MM_CODE=ms"
if "%v%"=="18" set "MM_CODE=th"
if "%v%"=="19" set "MM_CODE=vi"
if "%v%"=="20" set "MM_CODE=zh"
if "%v%"=="21" set "MM_CODE=ja"
if "%v%"=="22" set "MM_CODE=ko"
if "%v%"=="23" set "MM_CODE=sw"
if "%v%"=="24" set "MM_CODE=he"
if "%v%"=="25" set "MM_CODE=el"
if "%v%"=="26" set "MM_CODE=hy"
if "%v%"=="27" set "MM_CODE=fi"
if "%v%"=="28" set "MM_CODE=da"
if "%v%"=="29" set "MM_CODE=no"
if not defined MM_CODE set "MM_CODE=%v%"
if not defined MM_CODE exit /b 0
if exist "app\locales\%MM_CODE%.json" exit /b 0
set "MM_CODE="
exit /b 0
