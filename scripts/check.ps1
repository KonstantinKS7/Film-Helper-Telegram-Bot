$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $ProjectRoot ".venv\Scripts\python.exe"

if (-not (Test-Path $Python)) {
    Write-Error "Не найден .venv. Сначала создай окружение: python -m venv .venv"
}

& $Python -m pip check
& $Python -m py_compile `
    app\config.py `
    app\constants.py `
    app\recommender_settings.py `
    app\main.py `
    app\db\models.py `
    app\db\crud.py `
    app\db\session.py `
    app\keyboards\menu.py `
    app\keyboards\inline.py `
    app\handlers\onboarding.py `
    app\handlers\admin.py `
    app\handlers\add_movie.py `
    app\handlers\my_lists.py `
    app\handlers\recommend.py `
    app\handlers\help.py `
    app\handlers\menu.py `
    app\services\tmdb_client.py `
    app\services\recommender.py `
    app\services\recommendation_sessions.py `
    app\middlewares\user_identity.py `
    app\ui\movie_cards.py `
    scripts\migrate_user_movies.py

& $Python -m unittest discover -s tests -v

Write-Host "Проверка завершена успешно."
