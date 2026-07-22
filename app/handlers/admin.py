from datetime import datetime, timezone
import json

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from app.config import get_settings
from app.db import crud
from app.db.models import User
from app.db.session import async_session
from app.services import activity


router = Router(name="admin")

TELEGRAM_MESSAGE_LIMIT = 4096


@router.message(Command("users"))
async def cmd_users(message: Message) -> None:
    if not _is_admin(message):
        return

    async with async_session() as session:
        users = await crud.get_all_users(session)

    if not users:
        await message.answer("Пользователей пока нет.")
        return

    lines = [format_user_line(user) for user in users]
    for chunk in chunk_lines(lines):
        await message.answer(chunk)


@router.message(Command("stats"))
async def cmd_stats(message: Message) -> None:
    if not _is_admin(message):
        return

    async with async_session() as session:
        stats = await activity.get_overall_stats(session)

    actions = stats.actions_7d
    lines = [
        "📊 Статистика FilmHelper",
        "",
        "Пользователи",
        f"Всего: {stats.total_users}",
        f"Активных за 24 ч: {stats.active_24h}",
        f"Активных за 7 дней: {stats.active_7d}",
        f"Активных за 30 дней: {stats.active_30d}",
        f"Новых за 7 дней: {stats.new_users_7d}",
        "",
        "Действия за 7 дней",
        "Подборок запрошено: "
        f"{actions.get('recommendations_requested', 0)}",
        f"Фильмов оценено: {actions.get('marked_watched', 0)}",
        f"Добавлено в планы: {actions.get('marked_planned', 0)}",
        f"Дизлайков: {actions.get('marked_disliked', 0)}",
        "",
        "Топ-5 активных за 7 дней",
    ]
    if stats.top_users_7d:
        lines.extend(
            f"{index}. {_display_user(item.username, item.user_id)} — "
            f"{item.actions} действий"
            for index, item in enumerate(stats.top_users_7d, start=1)
        )
    else:
        lines.append("Пока нет активности.")

    await message.answer("\n".join(lines))


@router.message(Command("user_stats"))
async def cmd_user_stats(message: Message) -> None:
    if not _is_admin(message):
        return

    command_parts = (message.text or "").split(maxsplit=1)
    if len(command_parts) < 2 or not command_parts[1].strip():
        await message.answer("Использование: /user_stats <user_id или @username>")
        return

    async with async_session() as session:
        user = await activity.find_user(session, command_parts[1])
        if user is None:
            await message.answer("Пользователь не найден.")
            return
        stats = await activity.get_user_stats(session, user)

    average_rating = (
        f"{stats.average_rating:.2f}/10"
        if stats.average_rating is not None
        else "нет оценок"
    )
    lines = [
        f"👤 {_display_user(stats.user.username or stats.user.telegram_username, stats.user.user_id)}",
        f"ID: {stats.user.user_id}",
        f"Первый визит: {_format_datetime(stats.user.created_at)}",
        f"Последняя активность: {_format_datetime(stats.last_activity_at)}",
        f"Всего действий: {stats.total_actions}",
        f"Фильмов оценено: {stats.watched_movies} (средняя {average_rating})",
        f"В планах: {stats.planned_movies}",
        f"Дизлайков: {stats.disliked_movies}",
        "",
        "Последние 10 действий",
    ]
    if stats.recent_actions:
        lines.extend(_format_user_activity_line(item) for item in stats.recent_actions)
    else:
        lines.append("Событий пока нет.")

    for chunk in chunk_lines(lines):
        await message.answer(chunk)


@router.message(Command("activity"))
async def cmd_activity(message: Message) -> None:
    if not _is_admin(message):
        return

    async with async_session() as session:
        entries = await activity.get_recent_activity(session, limit=30)

    if not entries:
        await message.answer("Событий пока нет.")
        return

    lines = ["⚡ Последние 30 событий", ""]
    lines.extend(_format_activity_line(item) for item in entries)
    for chunk in chunk_lines(lines):
        await message.answer(chunk)


def format_user_line(user: User) -> str:
    actual_username = user.username or user.telegram_username
    username = f"@{actual_username}" if actual_username else "(без username)"
    first_name = user.first_name or "(без имени)"
    return f"{username} — {first_name}"


def _is_admin(message: Message) -> bool:
    settings = get_settings()
    return (
        message.from_user is not None
        and settings.admin_id is not None
        and message.from_user.id == settings.admin_id
    )


def _display_user(username: str | None, user_id: int) -> str:
    return f"@{username}" if username else f"ID {user_id}"


def _format_datetime(value: datetime | None) -> str:
    if value is None:
        return "нет данных"
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%d.%m.%Y %H:%M UTC")


def _format_user_activity_line(item: activity.ActivityEntry) -> str:
    payload = _format_payload(item.payload)
    suffix = f" — {payload}" if payload else ""
    return f"{_format_datetime(item.created_at)} — {item.action}{suffix}"


def _format_activity_line(item: activity.ActivityEntry) -> str:
    payload = _format_payload(item.payload)
    suffix = f" — {payload}" if payload else ""
    return (
        f"{_format_datetime(item.created_at)} | "
        f"{_display_user(item.username, item.user_id)} | {item.action}{suffix}"
    )


def _format_payload(payload: dict | None) -> str:
    if not payload:
        return ""

    parts: list[str] = []
    if "tmdb_id" in payload:
        parts.append(f"TMDB {payload['tmdb_id']}")
    if "rating" in payload:
        parts.append(f"оценка {payload['rating']}/10")
    if "source" in payload:
        parts.append(f"источник {payload['source']}")
    if "query" in payload:
        parts.append(f"запрос «{_shorten(str(payload['query']), 60)}»")
    if parts:
        return ", ".join(parts)

    serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return _shorten(serialized, 140)


def _shorten(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    return value[: limit - 1].rstrip() + "…"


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
