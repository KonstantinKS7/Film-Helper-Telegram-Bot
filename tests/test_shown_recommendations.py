import unittest

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db import crud
from app.db.models import Base, ShownRecommendation, User
from app.db.session import _migrate_shown_recommendations


class ShownRecommendationTests(unittest.IsolatedAsyncioTestCase):
    async def test_actual_show_is_upserted(self) -> None:
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with sessions() as session:
            session.add(User(user_id=1))
            await session.flush()

            await crud.mark_recommendation_shown(session, 1, 42)
            await crud.mark_recommendation_shown(session, 1, 42)
            await session.commit()

            count = await session.scalar(
                select(func.count()).select_from(ShownRecommendation)
            )
            shown = await session.scalar(select(ShownRecommendation))

        await engine.dispose()
        self.assertEqual(count, 1)
        self.assertIsNotNone(shown.last_shown_at)

    async def test_migration_keeps_freshest_duplicate_and_adds_unique_index(
        self,
    ) -> None:
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    """
                    CREATE TABLE shown_recommendations (
                        id INTEGER PRIMARY KEY,
                        user_id INTEGER NOT NULL,
                        tmdb_id INTEGER NOT NULL,
                        shown_at DATETIME NOT NULL
                    )
                    """
                )
            )
            await connection.execute(
                text(
                    """
                    INSERT INTO shown_recommendations
                        (id, user_id, tmdb_id, shown_at)
                    VALUES
                        (1, 1, 42, '2026-01-01 00:00:00'),
                        (2, 1, 42, '2026-02-01 00:00:00'),
                        (3, 1, 77, '2026-01-15 00:00:00')
                    """
                )
            )

            await _migrate_shown_recommendations(connection)

            rows = (
                await connection.execute(
                    text(
                        """
                        SELECT id, tmdb_id, last_shown_at
                        FROM shown_recommendations
                        ORDER BY tmdb_id
                        """
                    )
                )
            ).all()
            indexes = (
                await connection.execute(
                    text("PRAGMA index_list(shown_recommendations)")
                )
            ).all()

        await engine.dispose()
        self.assertEqual(
            rows,
            [
                (2, 42, "2026-02-01 00:00:00"),
                (3, 77, "2026-01-15 00:00:00"),
            ],
        )
        self.assertIn(
            "uq_shown_recommendations_user_tmdb",
            {row[1] for row in indexes},
        )


if __name__ == "__main__":
    unittest.main()
