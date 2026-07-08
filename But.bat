@echo off
setlocal

cd /d "%~dp0"
set "PYTHON=%CD%\.venv\Scripts\python.exe"

if not exist "%PYTHON%" (
    echo .venv was not found. Run scripts\check.cmd or create the virtual environment first.
    pause
    exit /b 1
)

"%PYTHON%" -m app.main
if errorlevel 1 (
    echo.
    echo Bot stopped with an error.
    pause
)
