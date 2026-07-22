from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
import json
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.constants import GENRE_NAME_BY_ID
from app.db import crud
from app.db.models import RecommendationSession
from app.recommender_settings import SESSION_POOL_SIZE, SESSION_TTL_MINUTES
from app.services.recommender import get_recommendations
from app.services.tmdb_client import TmdbClient


RecommendationLoader = Callable[..., Awaitable[list[dict[str, Any]]]]


async def get_or_build_recommendation_session(
    session: AsyncSession,
    user_id: int,
    year_from: int | None,
    year_to: int | None,
    manual_genre_id: int | None = None,
    *,
    force_rebuild: bool = False,
    tmdb_client: TmdbClient | None = None,
    recommendation_loader: RecommendationLoader = get_recommendations,
) -> RecommendationSession:
    snapshot = await build_filters_snapshot(
        session,
        user_id,
        year_from=year_from,
        year_to=year_to,
        manual_genre_id=manual_genre_id,
    )
    if not force_rebuild:
        existing = await get_active_recommendation_session(
            session,
            user_id,
            filters_snapshot=snapshot,
        )
        if existing is not None:
            return existing

    recommendations = await recommendation_loader(
        session,
        user_id,
        top_n=SESSION_POOL_SIZE,
        year_from=year_from,
        year_to=year_to,
        manual_genre_id=manual_genre_id,
        tmdb_client=tmdb_client,
    )
    pool = [movie_to_session_card(movie) for movie in recommendations]
    return await crud.create_recommendation_session(
        session,
        user_id,
        pool,
        snapshot,
    )


async def get_active_recommendation_session(
    session: AsyncSession,
    user_id: int,
    *,
    filters_snapshot: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> RecommendationSession | None:
    recommendation_session = await crud.get_recommendation_session(session, user_id)
    if recommendation_session is None:
        return None

    current_time = now or datetime.now(timezone.utc)
    created_at = _as_utc(recommendation_session.created_at)
    expired = current_time - created_at >= timedelta(minutes=SESSION_TTL_MINUTES)
    filters_changed = (
        filters_snapshot is not None
        and parse_filters_snapshot(recommendation_session) != filters_snapshot
    )
    if expired or filters_changed:
        await crud.invalidate_recommendation_session(session, user_id)
        return None
    return recommendation_session


async def build_filters_snapshot(
    session: AsyncSession,
    user_id: int,
    *,
    year_from: int | None,
    year_to: int | None,
    manual_genre_id: int | None = None,
) -> dict[str, Any]:
    preferences = await crud.get_user_genre_preferences(session, user_id)
    excluded_genre_ids = await crud.get_excluded_genre_ids(session, user_id)
    return {
        "year_from": year_from,
        "year_to": year_to,
        "manual_genre_id": manual_genre_id,
        "genre_preferences": dict(sorted(preferences.items())),
        "excluded_genre_ids": sorted(excluded_genre_ids),
    }


def movie_to_session_card(movie: dict[str, Any]) -> dict[str, Any]:
    genre_ids = [int(value) for value in movie.get("genre_ids") or []]
    genres = [str(value) for value in movie.get("genres") or []]
    if not genres:
        genres = [
            GENRE_NAME_BY_ID[genre_id]
            for genre_id in genre_ids
            if genre_id in GENRE_NAME_BY_ID
        ]
    source = "similar" if movie.get("_source_hits") else "discover"
    return {
        "tmdb_id": int(movie["tmdb_id"]),
        "score": float(movie.get("score") or 0),
        "source": source,
        "title": movie.get("title") or "Без названия",
        "year": movie.get("year"),
        "genres": genres,
        "genre_ids": genre_ids,
        "rating": float(movie.get("vote_average") or movie.get("rating") or 0),
        "tmdb_rating": float(
            movie.get("vote_average") or movie.get("rating") or 0
        ),
        "poster_url": movie.get("poster_url"),
        "overview": movie.get("overview") or "",
    }


def session_pool(recommendation_session: RecommendationSession) -> list[dict[str, Any]]:
    try:
        payload = json.loads(recommendation_session.pool)
    except (TypeError, json.JSONDecodeError):
        return []
    return payload if isinstance(payload, list) else []


def parse_filters_snapshot(
    recommendation_session: RecommendationSession,
) -> dict[str, Any]:
    try:
        payload = json.loads(recommendation_session.filters_snapshot)
    except (TypeError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)
