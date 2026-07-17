# FilmHelper Telegram Bot

Telegram-бот для рекомендаций фильмов на Python, aiogram 3.x, SQLite и TMDB API.

## Быстрый старт

1. Создайте виртуальное окружение и установите зависимости:

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

Если команда `python` не запускается или выводит только `Python`, используй уже созданное проектное окружение напрямую:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

2. Создайте `.env` на основе `.env.example`:

```bash
copy .env.example .env
```

3. Заполните переменные:

- `BOT_TOKEN` - токен Telegram-бота
- `TMDB_API_KEY` - API-ключ TMDB
- `DATABASE_PATH` - путь к SQLite-файлу; относительный путь разрешается от корня проекта

4. Запустите бота:

```bash
python -m app.main
```

На Windows можно запускать без активации окружения:

```powershell
.\scripts\run_bot.cmd
```

Проверка совместимости:

```powershell
.\scripts\check.cmd
```

Команда проверяет зависимости, компилирует исходники и запускает автотесты.
Тесты отдельно:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Миграция старых таблиц статусов в `user_movies`:

```powershell
.\.venv\Scripts\python.exe scripts\migrate_user_movies.py --database-path prod_copy.sqlite3
```

Миграция идемпотентна и сохраняет старые таблицы с суффиксом `_backup`.

Если хочется использовать `.ps1`, а PowerShell блокирует скрипты, запусти один раз:

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

## Что уже реализовано

- Структура проекта
- SQLAlchemy-модели для пользователей, жанровых предпочтений, просмотренных фильмов и кеша фильмов
- Инициализация SQLite
- Онбординг `/start` и повторный опрос `/retake_survey`
- FSM-опрос по 12 жанрам с inline-оценками 1-5

## План

- `/add` для добавления просмотренных фильмов через TMDB Search API
- `/recommend` с content-based рекомендациями
- `/my_movies` и `/my_taste`
