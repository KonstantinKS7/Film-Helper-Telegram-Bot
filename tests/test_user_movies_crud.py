import unittest
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.db.crud import (
    get_highly_rated_movies,
    remove_user_movie,
    set_status,
)
from app.db.models import Base, User, UserMovie, UserTasteProfile


class UserMovieCrudTests(unittest.IsolatedAsyncioTestCase):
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

    async def test_status_upsert_keeps_one_row(self) -> None:
        planned = await set_status(
            self.session,
            user_id=1,
            tmdb_id=100,
            status="planned",
        )
        await self.session.flush()
        self.assertEqual(planned.status, "planned")
        self.assertIsNone(planned.rating)

        watched = await set_status(
            self.session,
            user_id=1,
            tmdb_id=100,
            status="watched",
            rating=8,
        )
        await self.session.flush()
        self.assertEqual(watched.status, "watched")
        self.assertEqual(watched.rating, 8)

        row_count = await self.session.scalar(
            select(func.count()).select_from(UserMovie)
        )
        self.assertEqual(row_count, 1)
        profile = await self.session.get(UserTasteProfile, 1)
        self.assertIsNotNone(profile)
        self.assertTrue(profile.is_dirty)

    async def test_rating_validation(self) -> None:
        invalid_cases = (
            ("watched", None),
            ("watched", -1),
            ("watched", 11),
            ("watched", 7.5),
            ("planned", 7),
            ("disliked", 0),
        )
        for status, rating in invalid_cases:
            with self.subTest(status=status, rating=rating):
                with self.assertRaises(ValueError):
                    await set_status(
                        self.session,
                        user_id=1,
                        tmdb_id=200,
                        status=status,
                        rating=rating,
                    )

    async def test_watched_to_planned_is_forbidden(self) -> None:
        await set_status(
            self.session,
            user_id=1,
            tmdb_id=300,
            status="watched",
            rating=9,
        )
        await self.session.flush()

        with self.assertRaises(ValueError):
            await set_status(
                self.session,
                user_id=1,
                tmdb_id=300,
                status="planned",
            )

        movie = await self.session.get(
            UserMovie,
            {"user_id": 1, "tmdb_id": 300},
        )
        self.assertEqual(movie.status, "watched")
        self.assertEqual(movie.rating, 9)

    async def test_restore_deletes_only_expected_status(self) -> None:
        await set_status(
            self.session,
            user_id=1,
            tmdb_id=400,
            status="disliked",
        )
        await self.session.flush()

        await remove_user_movie(
            self.session,
            user_id=1,
            tmdb_id=400,
            expected_status="planned",
        )
        self.assertIsNotNone(
            await self.session.get(
                UserMovie,
                {"user_id": 1, "tmdb_id": 400},
            )
        )

        await remove_user_movie(
            self.session,
            user_id=1,
            tmdb_id=400,
            expected_status="disliked",
        )
        await self.session.flush()
        self.assertIsNone(
            await self.session.get(
                UserMovie,
                {"user_id": 1, "tmdb_id": 400},
            )
        )

    async def test_highly_rated_movies_use_rating_then_added_at_and_limit(
        self,
    ) -> None:
        for tmdb_id, rating in (
            (1, 9),
            (2, 10),
            (3, 10),
            (4, 10),
            (5, 8),
        ):
            movie = await set_status(
                self.session,
                user_id=1,
                tmdb_id=tmdb_id,
                status="watched",
                rating=rating,
            )
            movie.added_at = datetime(
                2026,
                1,
                tmdb_id,
                tzinfo=timezone.utc,
            )
        await self.session.flush()

        movies = await get_highly_rated_movies(
            self.session,
            user_id=1,
            limit=3,
        )

        self.assertEqual(
            [movie.tmdb_id for movie in movies],
            [4, 3, 2],
        )


if __name__ == "__main__":
    unittest.main()
