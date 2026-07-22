from collections.abc import AsyncGenerator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import get_settings
from app.db.models import Base


settings = get_settings()

engine = create_async_engine(settings.database_url, echo=False)
async_session = async_sessionmaker(engine, expire_on_commit=False)


async def create_db() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        if engine.url.get_backend_name().startswith("sqlite"):
            await _migrate_user_columns(conn)
            movie_cache_result = await conn.execute(text("PRAGMA table_info(movies_cache)"))
            movie_cache_columns = {
                row[1] for row in movie_cache_result.fetchall()
            }
            if "tmdb_rating" not in movie_cache_columns:
                await conn.execute(
                    text("ALTER TABLE movies_cache ADD COLUMN tmdb_rating FLOAT")
                )
            await _migrate_shown_recommendations(conn)


async def _migrate_user_columns(conn) -> None:
    result = await conn.execute(text("PRAGMA table_info(users)"))
    existing_columns = {row[1] for row in result.fetchall()}
    columns = {
        "year_filter_from": "INTEGER",
        "year_filter_to": "INTEGER",
        "username": "VARCHAR(255)",
        "first_name": "VARCHAR(255)",
        "full_survey_completed": "BOOLEAN NOT NULL DEFAULT 0",
        "survey_prompt_disabled": "BOOLEAN NOT NULL DEFAULT 0",
        "last_survey_prompt_at": "DATETIME",
    }
    full_survey_column_added = False
    for column_name, column_type in columns.items():
        if column_name not in existing_columns:
            await conn.execute(
                text(
                    f"ALTER TABLE users ADD COLUMN "
                    f"{column_name} {column_type}"
                )
            )
            if column_name == "full_survey_completed":
                full_survey_column_added = True

    if full_survey_column_added:
        # До появления быстрого онбординга любой сохранённый жанровый профиль
        # мог быть создан только полным опросом.
        preferences_table = await conn.execute(
            text(
                "SELECT 1 FROM sqlite_master "
                "WHERE type = 'table' AND name = 'user_genre_preferences'"
            )
        )
        if preferences_table.scalar_one_or_none() is not None:
            await conn.execute(
                text(
                    """
                    UPDATE users
                    SET full_survey_completed = 1
                    WHERE EXISTS (
                        SELECT 1
                        FROM user_genre_preferences
                        WHERE user_genre_preferences.user_id = users.user_id
                    )
                    """
                )
            )


async def _migrate_shown_recommendations(conn) -> None:
    result = await conn.execute(text("PRAGMA table_info(shown_recommendations)"))
    columns = {row[1] for row in result.fetchall()}
    if not columns:
        return
    if "shown_at" in columns and "last_shown_at" not in columns:
        await conn.execute(
            text(
                "ALTER TABLE shown_recommendations "
                "RENAME COLUMN shown_at TO last_shown_at"
            )
        )
    await conn.execute(
        text(
            """
            DELETE FROM shown_recommendations
            WHERE id IN (
                SELECT id
                FROM (
                    SELECT
                        id,
                        ROW_NUMBER() OVER (
                            PARTITION BY user_id, tmdb_id
                            ORDER BY last_shown_at DESC, id DESC
                        ) AS duplicate_rank
                    FROM shown_recommendations
                )
                WHERE duplicate_rank > 1
            )
            """
        )
    )
    await conn.execute(
        text(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS
                uq_shown_recommendations_user_tmdb
            ON shown_recommendations (user_id, tmdb_id)
            """
        )
    )


async def get_session() -> AsyncGenerator[AsyncSession, None]:
    async with async_session() as session:
        yield session
