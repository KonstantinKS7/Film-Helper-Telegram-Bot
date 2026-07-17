from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

from app.db import crud
from app.db.session import async_session


class UserIdentityMiddleware(BaseMiddleware):
    def __init__(self, session_factory=async_session) -> None:
        self.session_factory = session_factory

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        telegram_user = _event_user(event)
        if telegram_user is not None and not telegram_user.is_bot:
            async with self.session_factory() as session:
                await crud.update_user_identity(
                    session,
                    telegram_user.id,
                    telegram_user.username,
                    telegram_user.first_name,
                )
                await session.commit()
        return await handler(event, data)


def _event_user(event: TelegramObject):
    if isinstance(event, (Message, CallbackQuery)):
        return event.from_user
    return None
