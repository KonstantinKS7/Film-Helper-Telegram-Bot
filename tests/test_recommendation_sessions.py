from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import AsyncMock

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.db import crud
from app.db.models import Base, RecommendationSession, User
from app.recommender_settings import SESSION_TTL_MINUTES
from app.services.recommendation_sessions import (
    build_filters_snapshot,
    get_active_recommendation_session,
    get_or_build_recommendation_session,
    session_pool,
)


class RecommendationSessionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.session: AsyncSession = self.sessions()
        self.session.add(User(user_id=1))
        await self.session.flush()

    async def asyncTearDown(self) -> None:
        await self.session.close()
        await self.engine.dispose()

    async def test_pool_is_built_once_and_contains_render_data(self) -> None:
        loader = AsyncMock(
            return_value=[
                {
                    "tmdb_id": 42,
                    "title": "Тест",
                    "year": 2026,
                    "genre_ids": [35],
                    "vote_average": 8.4,
                    "poster_url": "https://image/42.jpg",
                    "overview": "Описание",
                    "score": 0.75,
                }
            ]
        )

        first = await get_or_build_recommendation_session(
            self.session,
            1,
            None,
            None,
            recommendation_loader=loader,
        )
        second = await get_or_build_recommendation_session(
            self.session,
            1,
            None,
            None,
            recommendation_loader=loader,
        )

        self.assertEqual(loader.await_count, 1)
        self.assertEqual(first.session_token, second.session_token)
        self.assertEqual(
            session_pool(first),
            [
                {
                    "tmdb_id": 42,
                    "score": 0.75,
                    "source": "discover",
                    "title": "Тест",
                    "year": 2026,
                    "genres": ["комедия"],
                    "genre_ids": [35],
                    "rating": 8.4,
                    "tmdb_rating": 8.4,
                    "poster_url": "https://image/42.jpg",
                    "overview": "Описание",
                }
            ],
        )

    async def test_expired_session_is_rejected(self) -> None:
        snapshot = await build_filters_snapshot(
            self.session,
            1,
            year_from=None,
            year_to=None,
        )
        recommendation_session = await crud.create_recommendation_session(
            self.session,
            1,
            [],
            snapshot,
        )
        recommendation_session.created_at = datetime.now(timezone.utc) - timedelta(
            minutes=SESSION_TTL_MINUTES + 1
        )
        await self.session.flush()

        active = await get_active_recommendation_session(
            self.session,
            1,
            filters_snapshot=snapshot,
        )

        self.assertIsNone(active)
        await self.session.flush()
        self.assertIsNone(await self.session.get(RecommendationSession, 1))

    async def test_filter_changes_invalidate_but_status_changes_do_not(self) -> None:
        snapshot = await build_filters_snapshot(
            self.session,
            1,
            year_from=None,
            year_to=None,
        )
        current = await crud.create_recommendation_session(
            self.session,
            1,
            [],
            snapshot,
        )
        token = current.session_token

        await crud.set_status(self.session, 1, 10, status="planned")
        await self.session.flush()
        self.assertEqual(
            (await crud.get_recommendation_session(self.session, 1)).session_token,
            token,
        )

        await crud.set_user_year_filter(self.session, 1, 2000, 2020)
        await self.session.flush()
        self.assertIsNone(await crud.get_recommendation_session(self.session, 1))

    async def test_cursor_update_requires_current_token_and_cursor(self) -> None:
        current = await crud.create_recommendation_session(
            self.session,
            1,
            [{"tmdb_id": 1}, {"tmdb_id": 2}],
            {},
        )

        moved = await crud.compare_and_set_recommendation_cursor(
            self.session,
            1,
            current.session_token,
            expected_cursor=0,
            new_cursor=1,
        )
        stale_move = await crud.compare_and_set_recommendation_cursor(
            self.session,
            1,
            current.session_token,
            expected_cursor=0,
            new_cursor=2,
        )

        self.assertTrue(moved)
        self.assertFalse(stale_move)


if __name__ == "__main__":
    unittest.main()
