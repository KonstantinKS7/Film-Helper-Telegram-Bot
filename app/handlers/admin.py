from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from app.config import get_settings
from app.db import crud
from app.db.models import User
from app.db.session import async_session


router = Router(name="admin")

TELEGRAM_MESSAGE_LIMIT = 4096


@router.message(Command("users"))
async def cmd_users(message: Message) -> None:
    settings = get_settings()
    if (
        message.from_user is None
        or settings.admin_id is None
        or message.from_user.id != settings.admin_id
    ):
        return

    async with async_session() as session:
        users = await crud.get_all_users(session)

    if not users:
        await message.answer("Пользователей пока нет.")
        return

    lines = [format_user_line(user) for user in users]
    for chunk in chunk_lines(lines):
        await message.answer(chunk)


def format_user_line(user: User) -> str:
    username = f"@{user.username}" if user.username else "(без username)"
    first_name = user.first_name or "(без имени)"
    return f"{username} — {first_name}"


def chunk_lines(
    lines: list[str],
    limit: int = TELEGRAM_MESSAGE_LIMIT,
) -> list[str]:
    chunks: list[str] = []
    current_lines: list[str] = []
    current_length = 0
    for line in lines:
        added_length = len(line) + (1 if current_lines else 0)
        if current_lines and current_length + added_length > limit:
            chunks.append("\n".join(current_lines))
            current_lines = [line]
            current_length = len(line)
        else:
            current_lines.append(line)
            current_length += added_length
    if current_lines:
        chunks.append("\n".join(current_lines))
    return chunks
