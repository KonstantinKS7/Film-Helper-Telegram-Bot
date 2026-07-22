# Архитектура FilmHelper

Документ описывает актуальное состояние Telegram-бота после перехода на
сессионную карусель и одно-сообщенческие списки.

## 1. Компоненты

| Модуль | Ответственность |
|---|---|
| `app/services/tmdb_client.py` | HTTP-доступ к TMDB, нормализация фильмов, таймауты, adult=false и опциональный proxy. |
| `app/services/recommender.py` | Сбор, фильтрация, двухступенчатый скоринг и ранжирование пула. |
| `app/services/recommendation_sessions.py` | Snapshot фильтров, TTL, повторное использование и сериализация готового пула. |
| `app/db/models.py`, `app/db/crud.py` | Модель данных, статусы, кэши, показы и атомарное перемещение курсора. |
| `app/handlers/recommend.py` | Годовой фильтр и callback-поток карусели. |
| `app/handlers/my_lists.py` | Пагинация списков, карточки и действия с автовозвратом. |
| `app/ui/movie_cards.py` | Общий caption/media-рендерер карточки для карусели и списков. |
| `app/keyboards/inline.py` | Все inline-клавиатуры и `CallbackData`-фабрики. |

## 2. Модель данных

### `users`

Профиль Telegram, сохранённый диапазон `year_filter_from` / `year_filter_to`
и состояние полного опроса: `full_survey_completed`,
`survey_prompt_disabled`, `last_survey_prompt_at`.

### `user_genre_preferences`

Составной ключ `(user_id, genre)`, оценка жанра `1..5`. Значение `3`
нейтрально; `1..2` дают отрицательный, `4..5` положительный вклад в genre
score.

### `excluded_genres`

Явный чёрный список TMDB genre ID. Кандидат с любым жанром из этого списка
исключается до скоринга.

### `user_movies`

Единый источник пользовательского статуса:

- PK/UNIQUE: `(user_id, tmdb_id)`;
- `status`: `planned`, `watched` или `disliked`;
- `rating`: обязательное целое `0..10` только для `watched`;
- переход `watched -> planned` запрещён;
- изменение просмотренного фильма помечает taste profile как dirty.

### `movies_cache`

Данные для UI: название, год, жанры, keywords, описание, poster URL и
TMDB rating. Статусы, созданные из карусели, сразу сохраняют карточку в
кэш. Для legacy-записи без кэша список делает один `get_movie_details` и
сохраняет ответ.

### `movie_metadata`

Сигналы полного скоринга: режиссёры, top cast и keywords. Кэш не зависит
от пользовательского статуса.

### `user_taste_profiles`

Агрегированные веса режиссёров, актёров и keywords, средняя оценка и
`is_dirty`. Профиль перестраивается только после изменения просмотренных
фильмов.

### `shown_recommendations`

Одна строка на `(user_id, tmdb_id)` и `last_shown_at`. Запись выполняется
после фактического `send/edit` карточки. Повторный показ обновляет время
через SQLite upsert.

Startup-миграция:

1. переименовывает старый `shown_at` в `last_shown_at`;
2. удаляет дубликаты, сохраняя самый свежий (`last_shown_at DESC, id DESC`);
3. создаёт UNIQUE index `(user_id, tmdb_id)`.

### `recommendation_sessions`

Одна активная сессия на пользователя:

- `user_id` — PK;
- `session_token` — короткая версия сессии для callback-ов;
- `pool` — JSON отранжированных карточек;
- `cursor` — текущая позиция, значение `len(pool)` означает конец;
- `filters_snapshot` — годы, разовый `manual_genre_id`, жанровые оценки и
  excluded genre ID;
- `created_at` — начало TTL.

Элемент `pool` содержит `tmdb_id`, `score`, `source`, название, год, жанры,
TMDB rating, poster URL и описание. Поэтому стрелки не обращаются к TMDB.

TTL равен `SESSION_TTL_MINUTES = 60`, максимальный размер —
`SESSION_POOL_SIZE = 60`. Годовой фильтр, жанровые оценки и чёрный список
жанров инвалидируют сессию. Изменение статуса фильма сессию не пересобирает
и не меняет `pool`: ручная навигация сохраняет все позиции и стабильный
счётчик. Сразу после действия курсор автоматически ищет только следующий
необработанный фильм.

## 3. Pipeline рекомендаций

### 3.1. Входы и исключения

`get_recommendations` загружает:

- все `user_movies` как жёстко исключённые TMDB ID;
- историю показов;
- явный чёрный список жанров;
- жанровые оценки;
- до `MAX_SIMILARITY_SEEDS = 8` просмотренных с оценкой `>= 7`.

Порядок фильтра кандидата: пользовательский статус, история показов,
excluded genres, затем диапазон лет (для similarity — локально; для
Discover годы также передаются на сервер).

### 3.2. Retrieval

Cold start используется, пока liked seed-фильмов меньше пяти:

1. берутся до трёх жанров с оценкой не ниже `3`;
2. TMDB Discover фильтрует `vote_average >= 6.5`, `vote_count >= 100`,
   `adult=false` и годы;
3. страницы загружаются до целевого пула `30`: сначала до 5 страниц, затем
   до 10;
4. при маленьком результате запрос расширяется другими разрешёнными
   жанрами.

Similarity-ветка при пяти и более liked-фильмах:

1. запросы по максимум восьми seed выполняются параллельно, concurrency 4;
2. каждый временный сбой повторяется один раз;
3. кандидаты дедуплицируются, сохраняются число source hits и лучший rank;
4. применяется локальный фильтр года;
5. маленький similarity-пул дозаполняется Discover;
6. итоговый pool ограничен 60 кандидатами.

Если строгая история показов даёт меньше нужного результата, fallback
ослабляет её до `SHOWN_COOLDOWN_DAYS = 30`.

При явном разовом жанре similarity retrieval не используется: Discover
получает ровно один `with_genres`, а полный персональный score не меняется.
Если этот жанр есть в `excluded_genres`, только он временно исключается из
чёрного списка; профиль и сохранённые исключения не переписываются.

### 3.3. Taste profile

Для каждого просмотренного фильма берётся центрированная оценка:

```text
centered_rating = user_rating - mean_user_rating
```

Она суммируется в веса режиссёров, актёров и keywords фильма. Кэшированный
профиль используется, пока `is_dirty = false`.

### 3.4. Score

Для кандидата считаются компоненты:

```text
genre = average((genre_rating - 3) / 2)

director_affinity = average(profile_director_weight / max_abs_director_weight)
actor_affinity    = average(profile_actor_weight / max_abs_actor_weight)
person = clamp(director_affinity + 0.5 * actor_affinity)

keyword = average(profile_keyword_weight / max_abs_keyword_weight)

bayesian_rating = (
    vote_count * vote_average + 500 * 6.5
) / (vote_count + 500)
quality = bayesian_rating / 10

popularity = log1p(candidate_popularity) / log1p(max_pool_popularity)

score = (
    0.30 * genre
  + 0.20 * person
  + 0.15 * keyword
  + 0.25 * quality
  + 0.10 * popularity
)
```

Все affinity-компоненты зажимаются в `[-1, 1]`, quality — в `[0, 1]`.
Неоценённый жанр получает нейтральную оценку `3`.

Скоринг двухступенчатый:

1. все кандидаты получают дешёвый score с нулевыми person/keyword;
2. после сортировки только первые `TOP_METADATA_CANDIDATES = 20`
   обогащаются metadata (concurrency 6) и пересчитываются полностью;
3. полный top-20 сортируется повторно и ставится перед дешёвым tail.

## 4. Recommendation session и карусель

Первое открытие `/recommend` показывает выбор разового жанра и пресетов года.
После подтверждения pipeline сохраняет готовый pool. «Новая подборка» ставит
`force_rebuild` и наследует разовый жанр из snapshot; новый вход из меню всегда
начинается с варианта «Любой».

Каждый callback проверяет:

1. TTL и наличие активной сессии;
2. совпадение `session_token`;
3. совпадение ожидаемого `cursor`.

Перемещение курсора выполняется условным SQL UPDATE по
`(user_id, token, expected_cursor)`. Проигравший конкурентный callback
получает короткий `answerCallbackQuery`, не создавая исключения в логе.

Статус или оценка записываются в одной транзакции с атомарным переходом на
следующий необработанный фильм, но карточка остаётся в `pool`. Стрелки двигают
курсор по соседним позициям, включая обработанные. Перед каждым рендером статус
заново читается из `user_movies`: вместо действий показываются строка статуса и
кнопка отмены, которая удаляет запись `user_movies`.

Значение курсора `len(pool)` достигается только после перехода вправо с
последней позиции или автоперехода без следующего необработанного фильма.
Нейтральная карточка «Подборка закончилась» позволяет вернуться к последнему
фильму или собрать новую подборку.

## 5. Одно-сообщенческий UI

`movie_cards.py` всегда использует media message. Для фильма без poster и
для текстового списка генерируется локальная нейтральная PNG-обложка. Поэтому
переходы list ↔ card выполняются через `edit_message_media`, не засоряя чат.

Caption содержит название, год, TMDB rating, жанры и обрезанное описание;
рендерер оставляет safety margin внутри Telegram limit 1024.

Списки:

- `LIST_PAGE_SIZE = 8`;
- экран: восемь нумерованных строк и цифровые кнопки;
- просмотренные дополнительно показывают пользовательскую оценку;
- карточка использует общий renderer и контекстную клавиатуру;
- после мутации список перерисовывается на прежней странице;
- если страница исчезла, `clamp_page` выбирает предыдущую.

## 6. CallbackData

Все inline-кнопки собираются в `app/keyboards/inline.py`. Форматы компактны
и покрыты тестом на Telegram limit 64 bytes:

| Prefix | Формат | Назначение |
|---|---|---|
| `rc` | `rc:action:token:cursor:value` | Карусель: back/next, plan, watched, rating, dislike, rebuild. |
| `ml` | `ml:kind:action:page:movie:value` | Списки: page/open/back/rate/delete/restore. |
| `rf` | `rf:action:genre` | Выбор годового фильтра с сохранением разового жанра экрана. |
| `rq` | `rq:action:value` | Выбор разового жанра и запуск подборки. |
| `pf` | `pf:action:value` | Опрос жанров и excluded genres. |
| `am` | `am:action:value` | Поиск, выбор и оценка добавляемого фильма. |

Коды `ml.kind`: `w` watched, `p` planned, `d` disliked. Основные action:

- `rc`: `b/n` навигация, `p` планы, `w` запрос оценки, `v` оценка,
  `d` dislike, `r` rebuild, `i` информационная кнопка;
- `ml`: `g` page, `o` open, `b` back, `m/e` запрос оценки, `v` сохранить
  оценку, `x` удалить, `u` вернуть в рекомендации.

## 7. Конфигурация и проверки

Пороги retrieval, scoring, TTL и UI находятся в
`app/recommender_settings.py`. Сетевые параметры, путь БД и
`TMDB_PROXY_URL` читаются из `.env` через `app/config.py`; там же задан
`SURVEY_PROMPT_COOLDOWN_HOURS`.

Полная локальная проверка:

```powershell
.\scripts\check.cmd
```

Скрипт выполняет `pip check`, компилирует все runtime-модули и запускает
`unittest`.

## 8. За границами текущей реализации

- нет Alembic: небольшие совместимые изменения SQLite выполняются при
  старте, перенос legacy status-таблиц остаётся отдельным скриптом;
- нет live integration-тестов Telegram/TMDB с реальными токенами;
- нет collaborative filtering и обучения весов по общей пользовательской
  матрице;
- нет распределённой блокировки между несколькими bot workers; актуальность
  callback-а защищается token/cursor CAS на уровне БД.
