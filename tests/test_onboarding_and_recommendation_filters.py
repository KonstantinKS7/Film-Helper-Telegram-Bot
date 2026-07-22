from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.constants import GENRE_ID_BY_NAME
from app.db import crud
from app.db.models import Base, User
from app.db.session import _migrate_user_columns
from app.handlers.onboarding import handle_quick_genres_done
from app.handlers.recommend import _rebuild_carousel
from app.keyboards.inline import (
    RecommendationFilterCallback,
    RecommendationRequestCallback,
    quick_genre_keyboard,
    recommendation_filter_keyboard,
    recommendation_request_keyboard,
    survey_prompt_keyboard,
    year_preset_range,
)
from app.services.recommendation_sessions import (
    get_or_build_recommendation_session,
    parse_filters_snapshot,
)
from app.services.recommender import get_recommendations
from app.services.tmdb_client import DiscoverPage


class QuickOnboardingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def test_two_genres_become_fives_and_first_carousel_starts(self) -> None:
        selected = {
            GENRE_ID_BY_NAME["комедия"],
            GENRE_ID_BY_NAME["драма"],
        }
        state = SimpleNamespace(
            get_data=AsyncMock(return_value={"selected_genre_ids": list(selected)}),
            clear=AsyncMock(),
        )
        message = SimpleNamespace(
            edit_text=AsyncMock(),
            answer=AsyncMock(),
        )
        callback = SimpleNamespace(
            message=message,
            from_user=SimpleNamespace(id=1, username="viewer"),
            answer=AsyncMock(),
        )
        carousel = AsyncMock()

        with (
            patch("app.handlers.onboarding.async_session", self.sessions),
            patch("app.handlers.onboarding.activity.log_activity", new=AsyncMock()),
            patch(
                "app.handlers.recommend.send_recommendation_carousel",
                new=carousel,
            ),
        ):
            await handle_quick_genres_done(callback, state)

        async with self.sessions() as session:
            preferences = await crud.get_user_genre_preferences(session, 1)
            user = await session.get(User, 1)

        self.assertEqual(set(preferences), set(GENRE_ID_BY_NAME))
        for genre_name, genre_id in GENRE_ID_BY_NAME.items():
            self.assertEqual(preferences[genre_name], 5 if genre_id in selected else 3)
        self.assertFalse(user.full_survey_completed)
        state.clear.assert_awaited_once()
        carousel.assert_awaited_once()
        self.assertFalse(carousel.await_args.kwargs["show_survey_prompt"])


class SurveyPromptTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def test_prompt_obeys_cooldown_and_permanent_disable(self) -> None:
        now = datetime(2026, 7, 22, 12, tzinfo=timezone.utc)
        async with self.sessions() as session:
            session.add(User(user_id=1))
            await session.flush()
            self.assertTrue(await crud.should_show_survey_prompt(session, 1, 24, now=now))

            await crud.record_survey_prompt(session, 1, prompted_at=now)
            await session.flush()
            self.assertFalse(
                await crud.should_show_survey_prompt(
                    session,
                    1,
                    24,
                    now=now + timedelta(minutes=1),
                )
            )
            self.assertTrue(
                await crud.should_show_survey_prompt(
                    session,
                    1,
                    24,
                    now=now + timedelta(hours=24),
                )
            )

            await crud.disable_survey_prompt(session, 1)
            await session.flush()
            self.assertFalse(
                await crud.should_show_survey_prompt(
                    session,
                    1,
                    24,
                    now=now + timedelta(days=2),
                )
            )


class UserSurveyMigrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_flags_are_added_and_legacy_profiles_count_as_complete(self) -> None:
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        try:
            async with engine.begin() as connection:
                await connection.execute(
                    text("CREATE TABLE users (user_id INTEGER PRIMARY KEY)")
                )
                await connection.execute(
                    text(
                        "CREATE TABLE user_genre_preferences ("
                        "user_id INTEGER NOT NULL, genre VARCHAR(64), score INTEGER)"
                    )
                )
                await connection.execute(text("INSERT INTO users VALUES (1), (2)"))
                await connection.execute(
                    text("INSERT INTO user_genre_preferences VALUES (1, 'драма', 5)")
                )
                await _migrate_user_columns(connection)
                await _migrate_user_columns(connection)
                columns = {
                    row[1]
                    for row in (
                        await connection.execute(text("PRAGMA table_info(users)"))
                    ).fetchall()
                }
                rows = (
                    await connection.execute(
                        text(
                            "SELECT user_id, full_survey_completed, "
                            "survey_prompt_disabled, last_survey_prompt_at "
                            "FROM users ORDER BY user_id"
                        )
                    )
                ).fetchall()
        finally:
            await engine.dispose()

        self.assertTrue(
            {
                "full_survey_completed",
                "survey_prompt_disabled",
                "last_survey_prompt_at",
            }.issubset(columns)
        )
        self.assertEqual(rows, [(1, 1, 0, None), (2, 0, 0, None)])


class RecommendationFilterUiTests(unittest.TestCase):
    def test_year_presets_are_dynamic_and_selected_one_is_marked(self) -> None:
        self.assertEqual(year_preset_range("new", current_year=2026), (2024, 2026))
        self.assertEqual(year_preset_range("ten", current_year=2026), (2017, 2026))
        self.assertEqual(year_preset_range("00s", current_year=2026), (2000, 2009))
        self.assertEqual(year_preset_range("old", current_year=2026), (1900, 1999))
        self.assertEqual(year_preset_range("any", current_year=2026), (None, None))

        keyboard = recommendation_filter_keyboard(
            2000,
            2009,
            current_year=2026,
            selected_genre_id=35,
        )
        buttons = [button for row in keyboard.inline_keyboard for button in row]
        self.assertIn("✓ 🕰 2000-е", [button.text for button in buttons])
        preset = next(button for button in buttons if button.text == "✓ 🕰 2000-е")
        preset_data = RecommendationFilterCallback.unpack(preset.callback_data)
        self.assertEqual(preset_data.genre, 35)
        back = next(button for button in buttons if button.text == "🎭 К выбору жанра")
        self.assertEqual(
            RecommendationRequestCallback.unpack(back.callback_data).value,
            35,
        )

    def test_new_recommendation_screen_starts_with_any_genre(self) -> None:
        keyboard = recommendation_request_keyboard(None, "без фильтра по годам")
        buttons = [button for row in keyboard.inline_keyboard for button in row]
        self.assertIn(
            "✓ ✨ Любой (по моему вкусу)",
            [button.text for button in buttons],
        )
        go = next(button for button in buttons if button.text == "🎬 Подобрать")
        self.assertEqual(RecommendationRequestCallback.unpack(go.callback_data).value, 0)

    def test_new_callback_payloads_fit_telegram_limit(self) -> None:
        keyboards = (
            quick_genre_keyboard({35, 18}),
            survey_prompt_keyboard(),
            recommendation_request_keyboard(10749, "2000-2009"),
            recommendation_filter_keyboard(
                2000,
                2009,
                selected_genre_id=10749,
            ),
        )
        payloads = [
            button.callback_data
            for keyboard in keyboards
            for row in keyboard.inline_keyboard
            for button in row
        ]
        self.assertTrue(
            all(
                payload is not None and len(payload.encode("utf-8")) <= 64
                for payload in payloads
            )
        )


class ManualGenreSessionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def test_snapshot_keeps_manual_genre_and_any_builds_a_new_session(self) -> None:
        loader = AsyncMock(return_value=[])
        async with self.sessions() as session:
            session.add(User(user_id=1))
            await session.flush()
            comedy = await get_or_build_recommendation_session(
                session,
                1,
                2000,
                2009,
                35,
                recommendation_loader=loader,
            )
            comedy_token = comedy.session_token
            self.assertEqual(parse_filters_snapshot(comedy)["manual_genre_id"], 35)

            any_genre = await get_or_build_recommendation_session(
                session,
                1,
                2000,
                2009,
                None,
                recommendation_loader=loader,
            )

        self.assertEqual(loader.await_count, 2)
        self.assertNotEqual(any_genre.session_token, comedy_token)
        self.assertIsNone(parse_filters_snapshot(any_genre)["manual_genre_id"])
        self.assertEqual(loader.await_args_list[0].kwargs["manual_genre_id"], 35)

    async def test_refresh_reuses_manual_genre_from_previous_snapshot(self) -> None:
        async with self.sessions() as session:
            session.add(User(user_id=1, year_filter_from=2000, year_filter_to=2009))
            await session.commit()

        previous = SimpleNamespace(
            filters_snapshot=json.dumps({"manual_genre_id": 35}),
            session_token="oldtoken",
            cursor=0,
        )
        rebuilt = SimpleNamespace(
            filters_snapshot="{}",
            pool=json.dumps([{"tmdb_id": 1}]),
            session_token="newtoken",
            cursor=0,
        )
        builder = AsyncMock(return_value=rebuilt)
        message = SimpleNamespace()
        with (
            patch("app.handlers.recommend.async_session", self.sessions),
            patch("app.handlers.recommend.edit_movie_card", new=AsyncMock()),
            patch("app.handlers.recommend.activity.log_activity", new=AsyncMock()),
            patch(
                "app.handlers.recommend.get_or_build_recommendation_session",
                new=builder,
            ),
            patch("app.handlers.recommend._edit_carousel_position", new=AsyncMock()),
        ):
            await _rebuild_carousel(message, 1, None, previous)

        self.assertEqual(builder.await_args.args[4], 35)
        self.assertTrue(builder.await_args.kwargs["force_rebuild"])


class MixedGenreClient:
    def __init__(self) -> None:
        self.calls: list[tuple[tuple[int, ...], int | None, int | None]] = []

    async def discover_by_genres(
        self,
        genre_ids: list[int],
        year_from: int | None = None,
        year_to: int | None = None,
        page: int = 1,
    ) -> DiscoverPage:
        self.calls.append((tuple(genre_ids), year_from, year_to))
        movies = [
            {
                "tmdb_id": page * 100 + index,
                "year": 2005,
                "genre_ids": [35] if index % 2 == 0 else [18],
                "vote_average": 7.5,
                "vote_count": 1000,
                "popularity": 10,
            }
            for index in range(10)
        ]
        return DiscoverPage(movies=movies, page=page, total_pages=1)


class ManualGenrePoolTests(unittest.IsolatedAsyncioTestCase):
    async def test_manual_excluded_genre_is_respected_as_explicit_choice(self) -> None:
        client = MixedGenreClient()
        with (
            patch(
                "app.services.recommender.crud.get_excluded_tmdb_ids",
                new=AsyncMock(return_value=set()),
            ),
            patch(
                "app.services.recommender.crud.get_shown_tmdb_ids",
                new=AsyncMock(return_value=set()),
            ),
            patch(
                "app.services.recommender.crud.get_excluded_genre_ids",
                new=AsyncMock(return_value={35}),
            ),
            patch(
                "app.services.recommender.crud.get_user_genre_preferences",
                new=AsyncMock(return_value={"драма": 5}),
            ),
            patch(
                "app.services.recommender.crud.get_highly_rated_movies",
                new=AsyncMock(return_value=[]),
            ),
            patch(
                "app.services.recommender._get_or_build_taste_profile",
                new=AsyncMock(return_value=SimpleNamespace()),
            ),
            patch(
                "app.services.recommender._score_and_rank_candidates",
                new=AsyncMock(
                    side_effect=lambda **kwargs: kwargs["candidates"]
                ),
            ),
        ):
            recommendations = await get_recommendations(
                SimpleNamespace(),
                1,
                top_n=20,
                year_from=2000,
                year_to=2009,
                manual_genre_id=35,
                tmdb_client=client,
            )

        self.assertTrue(recommendations)
        self.assertTrue(all(35 in movie["genre_ids"] for movie in recommendations))
        self.assertEqual(client.calls, [((35,), 2000, 2009)])


if __name__ == "__main__":
    unittest.main()
