@echo off
rem CineRig Animation Studio: double-click launcher for Windows.
rem Installs the Python packages on first run, then starts run.py (which opens the browser).
setlocal
title CineRig Animation Studio
cd /d "%~dp0"

set "PY=python"
where python >nul 2>nul
if errorlevel 1 (
    where py >nul 2>nul
    if errorlevel 1 (
        echo Python was not found on this computer.
        echo Install Python 3.11 or newer from https://www.python.org/downloads/
        echo and tick "Add python.exe to PATH" in the installer. Then run this file again.
        pause
        exit /b 1
    )
    set "PY=py -3"
)

%PY% -c "import fastapi, uvicorn, pydantic" >nul 2>nul
if errorlevel 1 (
    echo First run: installing the Python packages CineRig Animation Studio needs...
    %PY% -m pip install -r "%~dp0requirements.txt"
    if errorlevel 1 (
        echo.
        echo The packages could not be installed. Check your internet connection and run this file again.
        pause
        exit /b 1
    )
)

%PY% "%~dp0run.py" %*
if errorlevel 1 pause
