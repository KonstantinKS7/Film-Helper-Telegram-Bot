from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from sqlalchemy import inspect, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.models import ActivityLog, Base, User, UserMovie
from app.handlers.admin import cmd_activity, cmd_stats, cmd_user_stats
from app.services import activity


class ActivityStatsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

        self.now = datetime(2026, 7, 22, 12, 0, tzinfo=timezone.utc)
        async with self.sessions() as session:
            session.add_all(
                [
                    User(
                        user_id=1,
                        username="Alice",
                        created_at=self.now - timedelta(days=2),
                    ),
                    User(
                        user_id=2,
                        username="bob",
                        created_at=self.now - timedelta(days=10),
                    ),
                    User(
                        user_id=3,
                        created_at=self.now - timedelta(days=40),
                    ),
                ]
            )
            session.add_all(
                [
                    ActivityLog(
                        user_id=1,
                        action="start",
                        created_at=self.now - timedelta(hours=3),
                    ),
                    ActivityLog(
                        user_id=1,
                        action="recommendations_requested",
                        created_at=self.now - timedelta(hours=2),
                    ),
                    ActivityLog(
                        user_id=1,
                        action="marked_watched",
                        payload={"tmdb_id": 10, "rating": 8, "source": "search"},
                        created_at=self.now - timedelta(hours=1),
                    ),
                    ActivityLog(
                        user_id=1,
                        action="marked_planned",
                        payload={"tmdb_id": 11, "source": "carousel"},
                        created_at=self.now - timedelta(minutes=30),
                    ),
                    ActivityLog(
                        user_id=2,
                        action="marked_disliked",
                        payload={"tmdb_id": 20, "source": "carousel"},
                        created_at=self.now - timedelta(days=2),
                    ),
                    ActivityLog(
                        user_id=2,
                        action="recommendation_shown",
                        payload={"tmdb_id": 21},
                        created_at=self.now - timedelta(days=3),
                    ),
                    ActivityLog(
                        user_id=3,
                        action="search_performed",
                        payload={"query": "Дюна"},
                        created_at=self.now - timedelta(days=10),
                    ),
                ]
            )
            session.add_all(
                [
                    UserMovie(user_id=1, tmdb_id=10, status="watched", rating=8),
                    UserMovie(user_id=1, tmdb_id=12, status="watched", rating=6),
                    UserMovie(user_id=1, tmdb_id=11, status="planned"),
                    UserMovie(user_id=1, tmdb_id=13, status="disliked"),
                ]
            )
            await session.commit()

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def test_activity_log_has_required_composite_indexes(self) -> None:
        async with self.engine.begin() as connection:
            indexes = await connection.run_sync(
                lambda sync_connection: inspect(sync_connection).get_indexes(
                    "activity_log"
                )
            )

        indexed_columns = {tuple(item["column_names"]) for item in indexes}
        self.assertIn(("user_id", "created_at"), indexed_columns)
        self.assertIn(("action", "created_at"), indexed_columns)

    async def test_overall_stats_use_requested_time_windows(self) -> None:
        async with self.sessions() as session:
            stats = await activity.get_overall_stats(session, now=self.now)

        self.assertEqual(stats.total_users, 3)
        self.assertEqual(stats.active_24h, 1)
        self.assertEqual(stats.active_7d, 2)
        self.assertEqual(stats.active_30d, 3)
        self.assertEqual(stats.new_users_7d, 1)
        self.assertEqual(stats.actions_7d["recommendations_requested"], 1)
        self.assertEqual(stats.actions_7d["marked_watched"], 1)
        self.assertEqual(stats.actions_7d["marked_planned"], 1)
        self.assertEqual(stats.actions_7d["marked_disliked"], 1)
        self.assertEqual(
            [(item.user_id, item.actions) for item in stats.top_users_7d],
            [(1, 4), (2, 2)],
        )

    async def test_log_activity_works_with_the_three_argument_api(self) -> None:
        with patch("app.services.activity.async_session", self.sessions):
            await activity.log_activity(1, "filters_changed", None)

        async with self.sessions() as session:
            saved = await session.scalar(
                select(ActivityLog).where(ActivityLog.action == "filters_changed")
            )
            payload_is_sql_null = await session.scalar(
                text(
                    "SELECT payload IS NULL FROM activity_log "
                    "WHERE action = 'filters_changed'"
                )
            )

        self.assertIsNotNone(saved)
        self.assertIsNone(saved.payload)
        self.assertEqual(payload_is_sql_null, 1)

    async def test_user_stats_resolve_username_and_use_current_movie_state(self) -> None:
        async with self.sessions() as session:
            user = await activity.find_user(session, "@aLiCe")
            self.assertIsNotNone(user)
            stats = await activity.get_user_stats(session, user)

        self.assertEqual(stats.total_actions, 4)
        self.assertEqual(stats.watched_movies, 2)
        self.assertEqual(stats.average_rating, 7.0)
        self.assertEqual(stats.planned_movies, 1)
        self.assertEqual(stats.disliked_movies, 1)
        self.assertEqual(len(stats.recent_actions), 4)
        self.assertEqual(stats.recent_actions[0].action, "marked_planned")

    async def test_admin_commands_render_stats_user_details_and_feed(self) -> None:
        stats_message = _admin_message("/stats")
        user_message = _admin_message("/user_stats @alice")
        activity_message = _admin_message("/activity")

        with (
            patch(
                "app.handlers.admin.get_settings",
                return_value=SimpleNamespace(admin_id=99),
            ),
            patch("app.handlers.admin.async_session", self.sessions),
        ):
            await cmd_stats(stats_message)
            await cmd_user_stats(user_message)
            await cmd_activity(activity_message)

        stats_text = stats_message.answer.await_args.args[0]
        self.assertIn("Статистика FilmHelper", stats_text)
        self.assertIn("Подборок запрошено: 1", stats_text)

        user_text = "\n".join(
            call.args[0] for call in user_message.answer.await_args_list
        )
        self.assertIn("@Alice", user_text)
        self.assertIn("Фильмов оценено: 2 (средняя 7.00/10)", user_text)
        self.assertIn("Последние 10 действий", user_text)

        activity_text = "\n".join(
            call.args[0] for call in activity_message.answer.await_args_list
        )
        self.assertIn("Последние 30 событий", activity_text)
        self.assertIn("@Alice | marked_planned", activity_text)

    async def test_stats_is_silent_for_non_admin(self) -> None:
        message = SimpleNamespace(
            from_user=SimpleNamespace(id=98),
            text="/stats",
            answer=AsyncMock(),
        )
        with patch(
            "app.handlers.admin.get_settings",
            return_value=SimpleNamespace(admin_id=99),
        ):
            await cmd_stats(message)

        message.answer.assert_not_awaited()


class ActivityLoggingFailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_write_error_is_warned_and_swallowed(self) -> None:
        session = _BrokenSession()

        with self.assertLogs("app.services.activity", level="WARNING"):
            await activity.log_activity(
                1,
                "search_performed",
                {"query": "test"},
                session=session,
            )

        self.assertTrue(session.rollback_called)


class _BrokenSession:
    def __init__(self) -> None:
        self.rollback_called = False

    def add(self, instance) -> None:
        raise RuntimeError("database unavailable")

    async def rollback(self) -> None:
        self.rollback_called = True


def _admin_message(text: str):
    return SimpleNamespace(
        from_user=SimpleNamespace(id=99),
        text=text,
        answer=AsyncMock(),
    )


if __name__ == "__main__":
    unittest.main()
