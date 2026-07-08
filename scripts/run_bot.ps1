$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $ProjectRoot ".venv\Scripts\python.exe"

if (-not (Test-Path $Python)) {
    Write-Error "Не найден .venv. Сначала создай окружение и установи зависимости."
}

Set-Location $ProjectRoot
& $Python -m app.main
