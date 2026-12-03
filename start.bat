@echo off
setlocal enabledelayedexpansion
chcp 65001 >nul
cd /d "%~dp0"
title Rwina bot

rem ---- Python zoeken ----
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
    where python >nul 2>nul && set "PY=python"
)
if not defined PY goto nopython
%PY% --version >nul 2>nul || goto nopython

rem ---- Eerste keer: installeren ----
if not exist "venv\Scripts\python.exe" (
    echo.
    echo  Eerste keer opstarten: alles wordt geinstalleerd. Dit duurt 1 a 2 minuten...
    echo.
    %PY% -m venv venv || goto installfail
    "venv\Scripts\python.exe" -m pip install --upgrade pip >nul
    "venv\Scripts\python.exe" -m pip install -r requirements.txt || goto installfail
)

rem ---- Eerste keer: token vragen ----
if not exist ".env" (
    echo.
    echo  ================================================================
    echo   Plak je BOT TOKEN hieronder ^(rechtermuisknop = plakken^)
    echo   en druk op Enter. Hij wordt alleen op deze pc opgeslagen.
    echo  ================================================================
    set /p "TOKEN=  Token: "
    echo.
    set /p "OWNER=  Jouw Discord user ID: "
    > ".env" echo DISCORD_TOKEN=!TOKEN!
    >> ".env" echo OWNER_IDS=!OWNER!
    >> ".env" echo DASHBOARD_ENABLED=false
    >> ".env" echo DEFAULT_PREFIX=,
    echo.
    echo  Opgeslagen in .env
)

echo.
echo  Bot wordt gestart... Laat dit venster open. Sluiten = bot offline.
echo.
"venv\Scripts\python.exe" bot.py
echo.
echo  De bot is gestopt.
pause
exit /b

:nopython
echo.
echo  [FOUT] Python is niet geinstalleerd.
echo  1. Ga naar https://www.python.org/downloads/
echo  2. Download en installeer Python.
echo  3. BELANGRIJK: vink onderaan "Add python.exe to PATH" aan.
echo  4. Dubbelklik daarna opnieuw op start.bat
echo.
pause
exit /b

:installfail
echo.
echo  [FOUT] Installeren is mislukt. Maak een screenshot van dit venster.
echo  Verwijder daarna de map "venv" en probeer opnieuw.
echo.
pause
exit /b
