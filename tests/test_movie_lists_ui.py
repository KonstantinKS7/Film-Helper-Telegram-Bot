import unittest
from unittest.mock import patch

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.db import crud
from app.db.models import Base, MovieCache, User
from app.handlers.my_lists import (
    clamp_page,
    fetch_movie_list,
    hydrate_missing_movies,
    render_movie_list,
)
from app.keyboards.inline import movie_list_card_keyboard


class MovieListRenderingTests(unittest.TestCase):
    def test_page_uses_eight_numbered_rows_and_watched_rating(self) -> None:
        movies = [
            {
                "tmdb_id": index,
                "title": f"Фильм {index}",
                "year": 2000 + index,
                "user_rating": index % 11,
            }
            for index in range(1, 10)
        ]

        caption, keyboard, page = render_movie_list(movies, 0, "watched")

        self.assertEqual(page, 0)
        self.assertIn("1. Фильм 1 (2001) — 1/10", caption)
        self.assertIn("8. Фильм 8 (2008) — 8/10", caption)
        self.assertNotIn("9. Фильм 9", caption)
        self.assertIn("Страница 1/2", caption)
        number_buttons = [
            button
            for row in keyboard.inline_keyboard[:-1]
            for button in row
        ]
        self.assertEqual([button.text for button in number_buttons], list("12345678"))

    def test_page_is_clamped_after_last_page_becomes_empty(self) -> None:
        self.assertEqual(clamp_page(1, 8), 0)
        self.assertEqual(clamp_page(3, 17), 2)

    def test_context_keyboards_match_list_type_and_callback_limit(self) -> None:
        expected_labels = {
            "planned": {"✅ Посмотрел", "🗑 Убрать", "◀ К списку"},
            "watched": {
                "✏️ Изменить оценку",
                "🗑 Удалить",
                "◀ К списку",
            },
            "disliked": {
                "↩️ Вернуть в рекомендации",
                "◀ К списку",
            },
        }

        for list_type, expected in expected_labels.items():
            with self.subTest(list_type=list_type):
                keyboard = movie_list_card_keyboard(list_type, 123, 999999999)
                buttons = [
                    button
                    for row in keyboard.inline_keyboard
                    for button in row
                ]
                self.assertEqual({button.text for button in buttons}, expected)
                self.assertTrue(
                    all(
                        len(button.callback_data.encode("utf-8")) <= 64
                        for button in buttons
                    )
                )


class MovieListHydrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.session: AsyncSession = self.sessions()
        self.session.add(User(user_id=1))
        await self.session.flush()
        await crud.set_status(self.session, 1, 42, status="planned")
        await self.session.flush()

    async def asyncTearDown(self) -> None:
        await self.session.close()
        await self.engine.dispose()

    async def test_missing_cache_uses_one_tmdb_request_and_is_saved(self) -> None:
        movies = await fetch_movie_list(self.session, 1, "planned")
        fake_client = _FakeTmdbClient()

        with patch("app.handlers.my_lists.TmdbClient", return_value=fake_client):
            await hydrate_missing_movies(self.session, movies)
        await self.session.flush()

        cached = await self.session.get(MovieCache, 42)
        self.assertEqual(fake_client.calls, [42])
        self.assertEqual(cached.title, "Заполненный фильм")
        self.assertEqual(cached.tmdb_rating, 7.8)


class _FakeTmdbClient:
    def __init__(self) -> None:
        self.calls: list[int] = []

    async def get_movie_details(self, tmdb_id: int):
        self.calls.append(tmdb_id)
        return {
            "tmdb_id": tmdb_id,
            "title": "Заполненный фильм",
            "year": 2024,
            "genres": ["драма"],
            "keywords": [],
            "overview": "Описание",
            "poster_url": "https://image/42.jpg",
            "vote_average": 7.8,
        }


if __name__ == "__main__":
    unittest.main()
