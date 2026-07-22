import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.models import Base, UserMovie
from app.handlers.add_movie import (
    AddMovieStates,
    handle_movie_selection,
    handle_rating_callback,
    router,
)
from app.keyboards.inline import AddMovieCallback


class AddMovieFlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

        self.storage = MemoryStorage()
        self.state = FSMContext(
            storage=self.storage,
            key=StorageKey(bot_id=1, chat_id=100, user_id=1),
        )
        self.bot = _FakeBot()
        self.tmdb = _FakeTmdbClient()

    async def asyncTearDown(self) -> None:
        await self.storage.close()
        await self.engine.dispose()

    async def test_two_results_can_be_rated_without_repeating_search(self) -> None:
        with (
            patch("app.handlers.add_movie.async_session", self.sessions),
            patch("app.handlers.add_movie.TmdbClient", return_value=self.tmdb),
        ):
            await self._select_and_rate(tmdb_id=101, card_message_id=11, rating=8)

            self.assertIsNone(await self.state.get_state())

            await self._select_and_rate(tmdb_id=202, card_message_id=12, rating=9)

        async with self.sessions() as session:
            rows = (
                await session.execute(
                    select(UserMovie).order_by(UserMovie.tmdb_id)
                )
            ).scalars().all()

        self.assertEqual(
            [(movie.tmdb_id, movie.rating) for movie in rows],
            [(101, 8), (202, 9)],
        )
        self.assertEqual(
            [call["message_id"] for call in self.bot.edited_messages],
            [11, 12],
        )
        self.assertEqual(
            [call["text"] for call in self.bot.edited_messages],
            [
                "✅ Фильм 101 (2001) — оценка 8/10, добавлен в просмотренные",
                "✅ Фильм 202 (2002) — оценка 9/10, добавлен в просмотренные",
            ],
        )
        self.assertTrue(
            all(call["reply_markup"] is None for call in self.bot.edited_messages)
        )

    async def test_photo_card_is_replaced_with_text_confirmation(self) -> None:
        card = _FakeMessage(self.bot, message_id=21, has_photo=True)

        with (
            patch("app.handlers.add_movie.async_session", self.sessions),
            patch("app.handlers.add_movie.TmdbClient", return_value=self.tmdb),
        ):
            selection = _FakeCallback(card)
            await handle_movie_selection(
                selection,
                AddMovieCallback(action="s", value=101),
                self.state,
            )
            prompt = card.answers[-1]
            await handle_rating_callback(
                _FakeCallback(prompt),
                AddMovieCallback(action="r", value=7),
                self.state,
            )

        self.assertIn({"chat_id": 100, "message_id": 21}, self.bot.deleted_messages)
        self.assertEqual(
            self.bot.sent_messages,
            [
                {
                    "chat_id": 100,
                    "text": (
                        "✅ Фильм 101 (2001) — оценка 7/10, "
                        "добавлен в просмотренные"
                    ),
                }
            ],
        )

    async def _select_and_rate(
        self,
        *,
        tmdb_id: int,
        card_message_id: int,
        rating: int,
    ) -> None:
        card = _FakeMessage(self.bot, message_id=card_message_id)
        selection = _FakeCallback(card)
        await handle_movie_selection(
            selection,
            AddMovieCallback(action="s", value=tmdb_id),
            self.state,
        )

        self.assertEqual(
            await self.state.get_state(),
            AddMovieStates.waiting_for_rating.state,
        )
        prompt = card.answers[-1]
        await handle_rating_callback(
            _FakeCallback(prompt),
            AddMovieCallback(action="r", value=rating),
            self.state,
        )


class AddMovieRoutingTests(unittest.TestCase):
    def test_movie_selection_callback_has_no_fsm_state_filter(self) -> None:
        handler = next(
            item
            for item in router.callback_query.handlers
            if item.callback is handle_movie_selection
        )

        self.assertEqual(len(handler.filters), 1)


class _FakeBot:
    def __init__(self) -> None:
        self.edited_messages: list[dict] = []
        self.deleted_messages: list[dict] = []
        self.sent_messages: list[dict] = []

    async def edit_message_text(self, **kwargs) -> None:
        self.edited_messages.append(kwargs)

    async def delete_message(self, **kwargs) -> None:
        self.deleted_messages.append(kwargs)

    async def send_message(self, **kwargs) -> None:
        self.sent_messages.append(kwargs)


class _FakeMessage:
    next_message_id = 1000

    def __init__(
        self,
        bot: _FakeBot,
        *,
        message_id: int,
        has_photo: bool = False,
    ) -> None:
        self.bot = bot
        self.chat = SimpleNamespace(id=100)
        self.message_id = message_id
        self.photo = [object()] if has_photo else []
        self.answers: list[_FakeMessage] = []

    async def answer(self, *args, **kwargs):
        type(self).next_message_id += 1
        answer = _FakeMessage(
            self.bot,
            message_id=type(self).next_message_id,
        )
        self.answers.append(answer)
        return answer


class _FakeCallback:
    def __init__(self, message: _FakeMessage) -> None:
        self.message = message
        self.from_user = SimpleNamespace(id=1, username="tester")
        self.answer = AsyncMock()


class _FakeTmdbClient:
    async def get_movie_details(self, tmdb_id: int):
        return {
            "tmdb_id": tmdb_id,
            "title": f"Фильм {tmdb_id}",
            "year": 2000 + tmdb_id % 100,
            "genres": [],
            "keywords": [],
            "overview": "",
            "poster_url": None,
            "vote_average": 7.5,
        }


if __name__ == "__main__":
    unittest.main()
