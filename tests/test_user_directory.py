from datetime import datetime, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from aiogram.types import CallbackQuery, Chat, Message
from aiogram.types import User as TelegramUser
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.models import Base, User
from app.db.session import _migrate_user_columns
from app.handlers.admin import cmd_users
from app.middlewares.user_identity import UserIdentityMiddleware


class UserIdentityMigrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_soft_migration_adds_nullable_identity_columns(self) -> None:
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    """
                    CREATE TABLE users (
                        user_id INTEGER PRIMARY KEY,
                        telegram_username VARCHAR(255),
                        created_at DATETIME
                    )
                    """
                )
            )
            await connection.execute(
                text(
                    """
                    INSERT INTO users (user_id, telegram_username, created_at)
                    VALUES (1, 'legacy_name', CURRENT_TIMESTAMP)
                    """
                )
            )

            await _migrate_user_columns(connection)

            columns = {
                row[1]
                for row in (
                    await connection.execute(text("PRAGMA table_info(users)"))
                ).all()
            }
            existing = (
                await connection.execute(
                    text(
                        """
                        SELECT telegram_username, username, first_name
                        FROM users
                        WHERE user_id = 1
                        """
                    )
                )
            ).one()

        await engine.dispose()
        self.assertIn("username", columns)
        self.assertIn("first_name", columns)
        self.assertEqual(existing, ("legacy_name", None, None))


class UserIdentityMiddlewareTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.middleware = UserIdentityMiddleware(self.sessions)
        self.handler = AsyncMock(return_value="handled")

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def test_message_and_callback_keep_latest_identity(self) -> None:
        message = _message(
            TelegramUser(
                id=10,
                is_bot=False,
                first_name="Иван",
                username="old_name",
            )
        )
        result = await self.middleware(self.handler, message, {})

        callback_user = TelegramUser(
            id=10,
            is_bot=False,
            first_name="Ирина",
            username=None,
        )
        callback = CallbackQuery(
            id="callback-1",
            from_user=callback_user,
            chat_instance="chat-instance",
            message=message,
            data="action",
        )
        await self.middleware(self.handler, callback, {})

        async with self.sessions() as session:
            user = await session.get(User, 10)

        self.assertEqual(result, "handled")
        self.assertIsNone(user.username)
        self.assertEqual(user.first_name, "Ирина")
        self.assertEqual(self.handler.await_count, 2)


class AdminUsersCommandTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def test_non_admin_is_silently_ignored(self) -> None:
        message = SimpleNamespace(
            from_user=SimpleNamespace(id=2),
            answer=AsyncMock(),
        )
        with patch(
            "app.handlers.admin.get_settings",
            return_value=SimpleNamespace(admin_id=1),
        ):
            await cmd_users(message)

        message.answer.assert_not_awaited()

    async def test_admin_receives_all_users_in_required_format(self) -> None:
        async with self.sessions() as session:
            session.add_all(
                [
                    User(user_id=2, username=None, first_name="Анна"),
                    User(user_id=1, username="ivan", first_name="Иван"),
                ]
            )
            await session.commit()

        message = SimpleNamespace(
            from_user=SimpleNamespace(id=99),
            answer=AsyncMock(),
        )
        with (
            patch(
                "app.handlers.admin.get_settings",
                return_value=SimpleNamespace(admin_id=99),
            ),
            patch("app.handlers.admin.async_session", self.sessions),
        ):
            await cmd_users(message)

        output = message.answer.await_args.args[0]
        self.assertIn("@ivan — Иван", output)
        self.assertIn("(без username) — Анна", output)


def _message(telegram_user: TelegramUser) -> Message:
    return Message(
        message_id=1,
        date=datetime.now(timezone.utc),
        chat=Chat(id=telegram_user.id, type="private"),
        from_user=telegram_user,
        text="Тест",
    )


if __name__ == "__main__":
    unittest.main()
