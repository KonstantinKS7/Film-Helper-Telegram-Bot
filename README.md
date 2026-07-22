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
- `ADMIN_ID` - Telegram user ID администратора, которому доступны `/users`,
  `/stats`, `/user_stats` и `/activity`
- `DATABASE_PATH` - путь к SQLite-файлу; относительный путь разрешается от корня проекта
- `TMDB_PROXY_URL` - необязательный HTTP/SOCKS-прокси для запросов к TMDB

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

## Миграции при деплое

Миграции запускаются двумя разными способами.

### `user_movies` — отдельный скрипт до запуска бота

При обновлении базы со старыми таблицами `watched_movies`,
`planned_movies` и `disliked_movies` остановите бот, сделайте резервную
копию SQLite-файла и выполните:

```powershell
.\.venv\Scripts\python.exe scripts\migrate_user_movies.py --database-path "C:\path\to\production.sqlite3"
```

Путь должен указывать на тот же файл, который задан в `DATABASE_PATH`.
Если параметр не передан, скрипт использует `DATABASE_PATH` из окружения,
а затем `filmhelper.db` как значение по умолчанию. Миграция идемпотентна и
сохраняет старые таблицы с суффиксом `_backup`.

### Новые таблицы и `shown_recommendations` — автоматически при старте

Отдельной команды нет. После миграции `user_movies` запустите новую версию:

```powershell
.\.venv\Scripts\python.exe -m app.main
```

Перед polling бот вызывает `create_db()`. Эта startup-миграция автоматически:

- создаёт таблицу `activity_log` и её индексы, если их ещё нет;
- переименовывает `shown_at` в `last_shown_at`;
- удаляет дубликаты `(user_id, tmdb_id)`, оставляя самый свежий показ;
- создаёт UNIQUE index для `(user_id, tmdb_id)`;
- добавляет совместимые новые колонки в `users` и `movies_cache`.

Если хочется использовать `.ps1`, а PowerShell блокирует скрипты, запусти один раз:

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

## Что уже реализовано

- единая таблица статусов `user_movies` для планов, просмотренных и дизлайков;
- гибридный content-based рекомендатель с динамическим retrieval, fallback,
  двухступенчатым скорингом и кэшем метаданных;
- recommendation session с готовым пулом, TTL и защищённым курсором;
- карусель рекомендаций, которая редактирует одно сообщение без повторных
  TMDB-запросов при листании;
- одно-сообщенческие списки просмотренных, планов и дизлайков;
- общий рендерер карточек и компактные `CallbackData`-клавиатуры;
- онбординг, жанровый профиль, чёрный список жанров и фильтр по годам.
- журнал ключевых действий и админская статистика с общей лентой активности.

Подробная схема: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).
