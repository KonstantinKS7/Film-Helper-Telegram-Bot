@echo off
setlocal

cd /d "%~dp0.."
set "PYTHON=%CD%\.venv\Scripts\python.exe"

if not exist "%PYTHON%" (
    echo .venv was not found. Create it and install dependencies first.
    exit /b 1
)

"%PYTHON%" -m pip check
if errorlevel 1 exit /b %errorlevel%

"%PYTHON%" -m py_compile app\config.py app\constants.py app\recommender_settings.py app\main.py app\db\models.py app\db\crud.py app\db\session.py app\keyboards\menu.py app\keyboards\inline.py app\handlers\admin.py app\handlers\onboarding.py app\handlers\add_movie.py app\handlers\my_lists.py app\handlers\recommend.py app\handlers\help.py app\handlers\menu.py app\middlewares\user_identity.py app\services\tmdb_client.py app\services\recommender.py app\services\recommendation_sessions.py app\ui\movie_cards.py scripts\migrate_user_movies.py
if errorlevel 1 exit /b %errorlevel%

"%PYTHON%" -m unittest discover -s tests -v
if errorlevel 1 exit /b %errorlevel%

echo Compatibility check completed successfully.
