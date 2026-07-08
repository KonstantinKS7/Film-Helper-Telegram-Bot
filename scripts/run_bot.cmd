@echo off
setlocal

cd /d "%~dp0.."
set "PYTHON=%CD%\.venv\Scripts\python.exe"

if not exist "%PYTHON%" (
    echo .venv was not found. Create it and install dependencies first.
    exit /b 1
)

"%PYTHON%" -m app.main
