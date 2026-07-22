from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging
from typing import Any

from sqlalchemy import case, distinct, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ActivityLog, User, UserMovie
from app.db.session import async_session


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TopUserActivity:
    user_id: int
    username: str | None
    actions: int


@dataclass(frozen=True)
class OverallActivityStats:
    total_users: int
    active_24h: int
    active_7d: int
    active_30d: int
    new_users_7d: int
    actions_7d: dict[str, int]
    top_users_7d: list[TopUserActivity]


@dataclass(frozen=True)
class ActivityEntry:
    created_at: datetime
    user_id: int
    username: str | None
    action: str
    payload: dict[str, Any] | None


@dataclass(frozen=True)
class UserActivityStats:
    user: User
    last_activity_at: datetime | None
    total_actions: int
    watched_movies: int
    average_rating: float | None
    planned_movies: int
    disliked_movies: int
    recent_actions: list[ActivityEntry]


async def log_activity(
    user_id: int,
    action: str,
    payload: dict[str, Any] | None = None,
    *,
    session: AsyncSession | None = None,
) -> None:
    """Persist one activity event without ever failing the user flow.

    A supplied session should have its main business transaction committed before
    this call. Activity is committed separately, so a logging failure can be
    rolled back without undoing the user's action.
    """
    try:
        if session is None:
            async with async_session() as owned_session:
                owned_session.add(
                    ActivityLog(user_id=user_id, action=action, payload=payload)
                )
                await owned_session.commit()
        else:
            session.add(ActivityLog(user_id=user_id, action=action, payload=payload))
            await session.commit()
    except Exception:
        if session is not None:
            try:
                await session.rollback()
            except Exception:
                logger.warning(
                    "Failed to roll back activity logging transaction",
                    exc_info=True,
                )
        logger.warning(
            "Failed to log activity user_id=%s action=%s",
            user_id,
            action,
            exc_info=True,
        )


async def has_activity(
    session: AsyncSession,
    user_id: int,
    action: str,
) -> bool:
    result = await session.execute(
        select(ActivityLog.id)
        .where(ActivityLog.user_id == user_id, ActivityLog.action == action)
        .limit(1)
    )
    return result.scalar_one_or_none() is not None


async def get_overall_stats(
    session: AsyncSession,
    *,
    now: datetime | None = None,
) -> OverallActivityStats:
    now = now or datetime.now(timezone.utc)
    since_24h = now - timedelta(hours=24)
    since_7d = now - timedelta(days=7)
    since_30d = now - timedelta(days=30)

    total_users = await session.scalar(select(func.count(User.user_id))) or 0
    new_users_7d = await session.scalar(
        select(func.count(User.user_id)).where(User.created_at >= since_7d)
    ) or 0

    async def active_since(cutoff: datetime) -> int:
        value = await session.scalar(
            select(func.count(distinct(ActivityLog.user_id))).where(
                ActivityLog.created_at >= cutoff
            )
        )
        return int(value or 0)

    action_rows = (
        await session.execute(
            select(ActivityLog.action, func.count(ActivityLog.id))
            .where(ActivityLog.created_at >= since_7d)
            .group_by(ActivityLog.action)
        )
    ).all()
    actions_7d = {str(action): int(count) for action, count in action_rows}

    action_count = func.count(ActivityLog.id)
    top_rows = (
        await session.execute(
            select(
                User.user_id,
                User.username,
                User.telegram_username,
                action_count.label("actions"),
            )
            .join(ActivityLog, ActivityLog.user_id == User.user_id)
            .where(ActivityLog.created_at >= since_7d)
            .group_by(User.user_id, User.username, User.telegram_username)
            .order_by(action_count.desc(), User.user_id.asc())
            .limit(5)
        )
    ).all()

    return OverallActivityStats(
        total_users=int(total_users),
        active_24h=await active_since(since_24h),
        active_7d=await active_since(since_7d),
        active_30d=await active_since(since_30d),
        new_users_7d=int(new_users_7d),
        actions_7d=actions_7d,
        top_users_7d=[
            TopUserActivity(
                user_id=int(user_id),
                username=username or telegram_username,
                actions=int(actions),
            )
            for user_id, username, telegram_username, actions in top_rows
        ],
    )


async def find_user(
    session: AsyncSession,
    identifier: str,
) -> User | None:
    normalized = identifier.strip()
    if normalized.startswith("@"):
        normalized = normalized[1:]
    if not normalized:
        return None
    if normalized.isdecimal():
        return await session.get(User, int(normalized))

    result = await session.execute(
        select(User)
        .where(
            or_(
                func.lower(User.username) == normalized.lower(),
                func.lower(User.telegram_username) == normalized.lower(),
            )
        )
        .order_by(User.user_id.asc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def get_user_stats(
    session: AsyncSession,
    user: User,
) -> UserActivityStats:
    total_actions, last_activity_at = (
        await session.execute(
            select(
                func.count(ActivityLog.id),
                func.max(ActivityLog.created_at),
            ).where(ActivityLog.user_id == user.user_id)
        )
    ).one()

    watched_count, average_rating, planned_count, disliked_count = (
        await session.execute(
            select(
                func.sum(case((UserMovie.status == "watched", 1), else_=0)),
                func.avg(
                    case(
                        (UserMovie.status == "watched", UserMovie.rating),
                        else_=None,
                    )
                ),
                func.sum(case((UserMovie.status == "planned", 1), else_=0)),
                func.sum(case((UserMovie.status == "disliked", 1), else_=0)),
            ).where(UserMovie.user_id == user.user_id)
        )
    ).one()

    recent_actions = await get_recent_activity(
        session,
        limit=10,
        user_id=user.user_id,
    )
    return UserActivityStats(
        user=user,
        last_activity_at=last_activity_at,
        total_actions=int(total_actions or 0),
        watched_movies=int(watched_count or 0),
        average_rating=(
            float(average_rating) if average_rating is not None else None
        ),
        planned_movies=int(planned_count or 0),
        disliked_movies=int(disliked_count or 0),
        recent_actions=recent_actions,
    )


async def get_recent_activity(
    session: AsyncSession,
    *,
    limit: int,
    user_id: int | None = None,
) -> list[ActivityEntry]:
    query = (
        select(
            ActivityLog.created_at,
            ActivityLog.user_id,
            User.username,
            User.telegram_username,
            ActivityLog.action,
            ActivityLog.payload,
        )
        .join(User, User.user_id == ActivityLog.user_id)
        .order_by(ActivityLog.created_at.desc(), ActivityLog.id.desc())
        .limit(limit)
    )
    if user_id is not None:
        query = query.where(ActivityLog.user_id == user_id)

    rows = (await session.execute(query)).all()
    return [
        ActivityEntry(
            created_at=created_at,
            user_id=int(row_user_id),
            username=username or telegram_username,
            action=str(action),
            payload=payload,
        )
        for (
            created_at,
            row_user_id,
            username,
            telegram_username,
            action,
            payload,
        ) in rows
    ]
