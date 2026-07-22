import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db import crud
from app.db.models import Base, User
from app.handlers.recommend import callback_recommendation_carousel
from app.keyboards.inline import RecommendationCallback


class RecommendationCarouselActionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

        self.pool = [
            {"tmdb_id": 10, "title": "Фильм 1"},
            {"tmdb_id": 20, "title": "Фильм 2"},
            {"tmdb_id": 30, "title": "Фильм 3"},
        ]
        async with self.sessions() as session:
            session.add(User(user_id=1))
            await session.flush()
            recommendation_session = await crud.create_recommendation_session(
                session,
                1,
                self.pool,
                {},
            )
            recommendation_session.cursor = 1
            self.token = recommendation_session.session_token
            await session.commit()

        self.message = SimpleNamespace(edit_reply_markup=AsyncMock())

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def test_action_back_undo_and_live_external_status(self) -> None:
        edited_card = AsyncMock()
        with (
            patch("app.handlers.recommend.async_session", self.sessions),
            patch("app.handlers.recommend.edit_movie_card", edited_card),
            patch(
                "app.handlers.recommend._record_actual_show",
                new=AsyncMock(),
            ),
            patch(
                "app.handlers.recommend.activity.log_activity",
                new=AsyncMock(),
            ),
        ):
            planned = self._callback("p", 1)
            await callback_recommendation_carousel(
                planned,
                self._callback_data("p", 1),
            )

            planned.answer.assert_awaited_once_with("📌 Фильм 2 — в планах")
            self.assertEqual(edited_card.await_args.args[1]["tmdb_id"], 30)
            self.assertEqual(
                self._counter(edited_card.await_args.kwargs["reply_markup"]),
                "3/3",
            )
            async with self.sessions() as session:
                movie = await crud.get_user_movie(session, 1, 20)
                self.assertIsNotNone(movie)
                self.assertEqual(movie.status, "planned")

            back = self._callback("b", 2)
            await callback_recommendation_carousel(
                back,
                self._callback_data("b", 2),
            )

            self.assertEqual(edited_card.await_args.args[1]["tmdb_id"], 20)
            status_texts = self._button_texts(
                edited_card.await_args.kwargs["reply_markup"]
            )
            self.assertIn("2/3", status_texts)
            self.assertIn("📌 В планах", status_texts)
            self.assertIn("↩️ Отменить", status_texts)

            undo = self._callback("u", 1)
            await callback_recommendation_carousel(
                undo,
                self._callback_data("u", 1),
            )

            ordinary_texts = self._button_texts(
                edited_card.await_args.kwargs["reply_markup"]
            )
            self.assertIn("2/3", ordinary_texts)
            self.assertIn("📌 В планы", ordinary_texts)
            self.assertIn("✅ Смотрел", ordinary_texts)
            self.assertNotIn("↩️ Отменить", ordinary_texts)
            async with self.sessions() as session:
                self.assertIsNone(await crud.get_user_movie(session, 1, 20))

            async with self.sessions() as session:
                await crud.set_status(
                    session,
                    1,
                    20,
                    status="watched",
                    rating=7,
                )
                await session.commit()

            forward = self._callback("n", 1)
            await callback_recommendation_carousel(
                forward,
                self._callback_data("n", 1),
            )
            back_again = self._callback("b", 2)
            await callback_recommendation_carousel(
                back_again,
                self._callback_data("b", 2),
            )

            live_status_texts = self._button_texts(
                edited_card.await_args.kwargs["reply_markup"]
            )
            self.assertIn("2/3", live_status_texts)
            self.assertIn("✅ Просмотрен, оценка 7/10", live_status_texts)

    def _callback(self, action: str, cursor: int):
        del action, cursor
        return SimpleNamespace(
            message=self.message,
            from_user=SimpleNamespace(id=1, username=None),
            answer=AsyncMock(),
        )

    def _callback_data(
        self,
        action: str,
        cursor: int,
        value: int = -1,
    ) -> RecommendationCallback:
        return RecommendationCallback(
            action=action,
            token=self.token,
            cursor=cursor,
            value=value,
        )

    @staticmethod
    def _button_texts(keyboard) -> list[str]:
        return [
            button.text
            for row in keyboard.inline_keyboard
            for button in row
        ]

    @classmethod
    def _counter(cls, keyboard) -> str:
        return next(text for text in cls._button_texts(keyboard) if "/" in text)


if __name__ == "__main__":
    unittest.main()
